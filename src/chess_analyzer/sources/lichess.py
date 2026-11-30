"""Source Lichess, via le client officiel berserk.

Les parties sont demandées au format JSON avec le PGN inclus (`pgnInJson`), ce qui donne
à la fois des métadonnées fiables et le PGN complet, avec les évaluations `[%eval]` des
parties déjà analysées sur Lichess et les pendules `[%clk]`.

Test manuel :

    python -m chess_analyzer.sources.lichess <pseudo> [--since AAAA-MM-JJ] [--max N]

Le jeton facultatif est lu dans la variable d'environnement `LICHESS_TOKEN`.
"""

import argparse
import itertools
import os
import sys
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

import berserk
import requests
from berserk.exceptions import ApiError, ResponseError

from chess_analyzer.models import Game, GameMeta, Result, Site
from chess_analyzer.sources.base import (
    DEFAULT_USER_AGENT,
    RateLimitError,
    SourceError,
    UserNotFoundError,
    check_since,
)

# Variantes conservées : celles que python-chess et Stockfish savent analyser.
SUPPORTED_VARIANTS = frozenset({"standard", "chess960", "fromPosition"})

# Filtre `perfType` envoyé à Lichess : seules les cadences classiques et le Chess960.
# Sans lui, Lichess renvoie aussi les variantes (antichess, atomic…), que l'on jette ;
# comme elles ne font pas avancer la date de reprise, elles seraient retéléchargées à
# chaque synchronisation (Lichess anonyme : 20 parties/s). Les parties « depuis une
# position » sont rangées sous leur cadence par Lichess (lila `PerfKey.byVariant`) :
# elles passent le filtre. `SUPPORTED_VARIANTS` reste vérifié par sécurité.
PERF_TYPES = "ultraBullet,bullet,blitz,rapid,classical,correspondence,chess960"

# Statuts sans intérêt pour l'analyse (aucun coup joué) ou parties non terminées.
SKIPPED_STATUSES = frozenset({"created", "started", "aborted", "noStart"})

# Statuts dont l'issue est inconnue même s'il n'y a pas de vainqueur.
UNKNOWN_RESULT_STATUSES = frozenset({"unknownFinish"})

# Pause conseillée par Lichess après un HTTP 429.
RATE_LIMIT_PAUSE_S = 60.0


class LichessSource:
    """Télécharge les parties d'un joueur Lichess."""

    def __init__(
        self,
        token: str | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
        client: berserk.Client | None = None,
    ) -> None:
        """Crée la source.

        `token` (facultatif) donne un débit plus élevé. `user_agent` identifie l'outil :
        Lichess refuse les User-Agent génériques. `client` permet d'injecter un client
        berserk déjà configuré (autre serveur, par exemple).
        """
        if client is None:
            session = berserk.TokenSession(token) if token else requests.Session()
            session.headers["User-Agent"] = user_agent
            client = berserk.Client(session=session)
        self._client = client

    @property
    def site(self) -> Site:
        """Site servi par cette source."""
        return Site.LICHESS

    def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
        """Produit les parties terminées de `username` commencées à partir de `since`.

        La première requête est faite dès l'appel : un pseudo inconnu lève
        `UserNotFoundError` immédiatement. Les parties abandonnées avant le début
        et les variantes non gérées sont ignorées.
        """
        check_since(since)
        stream = self._client.games.export_by_player(
            username,
            as_pgn=False,
            # - 1 ms : avec `perfType`, Lichess exclut la partie commencée pile à `since`
            # (inclusive sans filtre) ; notre contrat veut `since` inclus.
            since=berserk.utils.to_millis(since) - 1 if since else None,
            pgn_in_json=True,
            opening=True,
            evals=True,
            clocks=True,
            perf_type=PERF_TYPES,  # type: ignore[arg-type]
        )
        raw = _translate_errors(stream, username)
        # On lit le premier élément tout de suite pour déclencher la requête HTTP.
        first = next(raw, None)
        if first is None:
            return iter(())
        return _to_games(itertools.chain([first], raw))


def _translate_errors(stream: Iterator[Any], username: str) -> Iterator[Mapping[str, Any]]:
    """Convertit les exceptions de berserk et requests en exceptions de `sources.base`."""
    try:
        yield from stream
    except ResponseError as exc:
        if exc.status_code == 404:
            raise UserNotFoundError(Site.LICHESS, username) from exc
        if exc.status_code == 429:
            raise RateLimitError(Site.LICHESS, retry_after=RATE_LIMIT_PAUSE_S) from exc
        raise SourceError(f"Erreur Lichess : {exc}") from exc
    except (ApiError, requests.RequestException) as exc:
        raise SourceError(f"Lichess injoignable : {exc}") from exc


def _to_games(raw: Iterator[Mapping[str, Any]]) -> Iterator[Game]:
    for data in raw:
        try:
            game = game_from_json(data)
        except (SourceError, ValueError):
            continue  # partie incomplète : sautée, sans arrêter toute la mise à jour
        if game is not None:
            yield game


def game_from_json(data: Mapping[str, Any]) -> Game | None:
    """Convertit une partie JSON de l'API Lichess en `Game`.

    Renvoie `None` pour une partie à ignorer (variante non gérée, partie
    abandonnée avant le début ou non terminée). Lève `SourceError` si une
    donnée indispensable manque.
    """
    if data.get("variant") not in SUPPORTED_VARIANTS:
        return None
    status = data.get("status")
    if status in SKIPPED_STATUSES:
        return None
    try:
        game_id = data["id"]
        players = data["players"]
        pgn = data["pgn"]
        created_at = data["createdAt"]
    except KeyError as exc:
        raise SourceError(f"Partie Lichess incomplète, champ manquant : {exc}") from exc

    white = players.get("white", {})
    black = players.get("black", {})
    opening = data.get("opening") or {}
    meta = GameMeta(
        game_id=game_id,
        site=Site.LICHESS,
        date=_to_datetime(created_at),
        white=_player_name(white),
        black=_player_name(black),
        white_elo=white.get("rating"),
        black_elo=black.get("rating"),
        time_control=_time_control(data.get("clock")),
        result=_result(data.get("winner"), status),
        eco=opening.get("eco"),
        opening=opening.get("name"),
    )
    return Game(meta=meta, pgn=pgn)


def _to_datetime(value: datetime | int) -> datetime:
    """`createdAt` arrive en millisecondes, ou déjà converti en `datetime` par berserk."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.fromtimestamp(value / 1000, UTC)


def _player_name(player: Mapping[str, Any]) -> str:
    """Pseudo du joueur, ou un libellé pour l'IA de Lichess et les anonymes."""
    user = player.get("user")
    if user and user.get("name"):
        return str(user["name"])
    if "aiLevel" in player:
        return f"Stockfish niveau {player['aiLevel']}"
    return "Anonyme"


def _time_control(clock: Mapping[str, int] | None) -> str:
    """Cadence au format PGN `TimeControl` ; `"-"` pour la correspondance."""
    if not clock:
        return "-"
    return f"{clock['initial']}+{clock['increment']}"


def _result(winner: str | None, status: str | None) -> Result:
    if winner == "white":
        return Result.WHITE_WIN
    if winner == "black":
        return Result.BLACK_WIN
    if status in UNKNOWN_RESULT_STATUSES:
        return Result.UNKNOWN
    # Partie terminée sans vainqueur : nulle (accord, pat, matériel insuffisant…).
    return Result.DRAW


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : affiche une ligne par partie téléchargée."""
    parser = argparse.ArgumentParser(description="Télécharge les parties d'un joueur Lichess.")
    parser.add_argument("username", help="pseudo Lichess")
    parser.add_argument(
        "--since",
        type=lambda s: datetime.fromisoformat(s).replace(tzinfo=UTC),
        help="date de début, format AAAA-MM-JJ (UTC)",
    )
    parser.add_argument("--max", type=int, default=10, help="nombre maximal de parties (10)")
    args = parser.parse_args(argv)

    source = LichessSource(token=os.environ.get("LICHESS_TOKEN"))
    try:
        for game in itertools.islice(source.fetch_games(args.username, args.since), args.max):
            m = game.meta
            print(
                f"{m.date:%Y-%m-%d %H:%M}  {m.game_id}  {m.white} ({m.white_elo}) - "
                f"{m.black} ({m.black_elo})  {m.result}  {m.time_control}  {m.opening or ''}"
            )
    except SourceError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
