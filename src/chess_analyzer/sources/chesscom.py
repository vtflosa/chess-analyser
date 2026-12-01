"""Source Chess.com, via la PubAPI (sans clé) et httpx.

Les parties sont rangées par archives mensuelles, selon leur date de **fin** :

1. `GET /pub/player/{user}/games/archives` : liste des URL des mois ;
2. `GET /pub/player/{user}/games/{AAAA}/{MM}` : parties terminées du mois.

Avec `since`, les mois entièrement antérieurs sont sautés. Le filtre fin se fait ensuite sur la
date de **fin** : une partie par correspondance commencée avant `since` et finie depuis est une
partie nouvelle.

Test manuel :

    python -m chess_analyzer.sources.chesscom <pseudo> [--since AAAA-MM-JJ] [--max N]
"""

import argparse
import re
import sys
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Self

import httpx

from chess_analyzer.models import Game, GameMeta, Result, Site
from chess_analyzer.sources.base import (
    DEFAULT_USER_AGENT,
    RateLimitError,
    SourceError,
    UserNotFoundError,
    check_since,
)

BASE_URL = "https://api.chess.com/pub"

# Règles conservées : celles que python-chess et Stockfish savent analyser.
SUPPORTED_RULES = frozenset({"chess", "chess960"})

# Codes de résultat Chess.com qui signifient une nulle.
DRAW_CODES = frozenset(
    {"agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"}
)

# Gestion des HTTP 429 : pause par défaut (si pas d'en-tête Retry-After) et nombre d'essais.
RATE_LIMIT_PAUSE_S = 10.0
MAX_RETRIES = 3
# Pause demandée plus longue : erreur tout de suite, plutôt qu'une mise à jour bloquée.
MAX_PAUSE_S = 60.0
# Les mois des archives ne sont pas en UTC (vu : une partie finie le 1er octobre à 1 h 29 UTC
# rangée en septembre, sans doute l'heure du Pacifique) : marge vers l'ouest.
ARCHIVE_MARGIN = timedelta(hours=12)

_TAG_RE = re.compile(r'^\[(\w+) "(.*)"\]\s*$', re.MULTILINE)
_ARCHIVE_RE = re.compile(r"/(\d{4})/(\d{2})$")


class ChessComSource:
    """Télécharge les parties d'un joueur Chess.com."""

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Crée la source.

        `user_agent` doit identifier l'outil (exigence de la PubAPI). `sleep` est la
        fonction d'attente utilisée après un HTTP 429 (remplaçable dans les tests).
        """
        self._http = httpx.Client(
            base_url=BASE_URL,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout,
        )
        self._sleep = sleep

    @property
    def site(self) -> Site:
        """Site servi par cette source."""
        return Site.CHESSCOM

    def close(self) -> None:
        """Ferme la connexion HTTP."""
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
        """Produit les parties de `username` commencées ou finies à partir de `since` (inclus).

        La liste des archives est demandée dès l'appel : un pseudo inconnu lève
        `UserNotFoundError` immédiatement. Les mois sont ensuite téléchargés au fil
        de l'itération, du plus ancien au plus récent.
        """
        check_since(since)
        user = username.lower()
        archives = self._get_json(f"/player/{user}/games/archives", username).get("archives")
        if not isinstance(archives, list):
            raise SourceError("Réponse Chess.com invalide : liste des archives absente")
        months = [url for url in archives if _keep_archive(url, since)]
        return self._iter_games(months, username, since)

    def _iter_games(
        self, months: list[str], username: str, since: datetime | None
    ) -> Iterator[Game]:
        for url in months:
            for data in self._get_json(url, username).get("games", []):
                try:
                    game = game_from_json(data)
                except (SourceError, ValueError, KeyError, TypeError, AttributeError):
                    continue  # partie incomplète : sautée, sans arrêter toute la mise à jour
                if game is None or (since is not None and _last_date(game, data) < since):
                    continue
                yield game

    def _get_json(self, url: str, username: str) -> dict[str, Any]:
        """GET avec pause et nouvel essai sur HTTP 429 ; traduit les erreurs."""
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = self._http.get(url)
            except httpx.HTTPError as exc:
                raise SourceError(f"Chess.com injoignable : {exc}") from exc

            if response.status_code == 429:
                pause = _retry_after(response)
                if attempt == MAX_RETRIES or pause > MAX_PAUSE_S:
                    raise RateLimitError(Site.CHESSCOM, retry_after=pause)
                self._sleep(pause)
                continue
            if response.status_code == 404:
                raise UserNotFoundError(Site.CHESSCOM, username)
            if response.is_error:
                raise SourceError(f"Erreur Chess.com : HTTP {response.status_code} sur {url}")
            try:
                data = response.json()
            except ValueError as exc:
                raise SourceError(f"Réponse Chess.com illisible sur {url}") from exc
            if not isinstance(data, dict):
                raise SourceError(f"Réponse Chess.com inattendue sur {url}")
            return data
        raise AssertionError("inaccessible")  # pragma: no cover


def _retry_after(response: httpx.Response) -> float:
    try:
        return float(response.headers["Retry-After"])
    except (KeyError, ValueError):
        return RATE_LIMIT_PAUSE_S


def _keep_archive(url: str, since: datetime | None) -> bool:
    """Garde le mois `url` s'il peut contenir des parties commencées à partir de `since`."""
    if since is None:
        return True
    match = _ARCHIVE_RE.search(url)
    if match is None:
        return True  # format inconnu : on garde, le filtre par partie fera le tri
    month = (int(match[1]), int(match[2]))
    start = since.astimezone(UTC) - ARCHIVE_MARGIN
    return month >= (start.year, start.month)


def _last_date(game: Game, data: Mapping[str, Any]) -> datetime:
    """Date la plus tardive connue de la partie : sa fin (`end_time`), sinon son début."""
    end = data.get("end_time")
    if not isinstance(end, int):
        return game.meta.date
    return max(game.meta.date, datetime.fromtimestamp(end, UTC))


def game_from_json(data: Mapping[str, Any]) -> Game | None:
    """Convertit une partie JSON d'une archive Chess.com en `Game`.

    Renvoie `None` pour une variante non gérée. Lève `SourceError` si une donnée
    indispensable manque.
    """
    if data.get("rules") not in SUPPORTED_RULES:
        return None
    try:
        pgn = data["pgn"]
        white = data["white"]
        black = data["black"]
        game_id = data.get("uuid") or data["url"].rstrip("/").rsplit("/", 1)[-1]
    except KeyError as exc:
        raise SourceError(f"Partie Chess.com incomplète, champ manquant : {exc}") from exc

    tags = pgn_tags(pgn)
    meta = GameMeta(
        game_id=game_id,
        site=Site.CHESSCOM,
        date=_start_date(tags, data.get("end_time")),
        white=str(white.get("username", "?")),
        black=str(black.get("username", "?")),
        white_elo=white.get("rating"),
        black_elo=black.get("rating"),
        time_control=str(data.get("time_control") or tags.get("TimeControl") or "-"),
        result=_result(white.get("result"), black.get("result")),
        eco=tags.get("ECO"),
        opening=_opening_name(tags.get("ECOUrl") or data.get("eco")),
    )
    return Game(meta=meta, pgn=pgn)


def pgn_tags(pgn: str) -> dict[str, str]:
    """Balises d'en-tête d'un PGN (`[Nom "valeur"]`), sans analyser les coups."""
    return {name: value for name, value in _TAG_RE.findall(pgn)}


def _start_date(tags: Mapping[str, str], end_time: int | None) -> datetime:
    """Date de début, d'après les balises PGN `UTCDate` et `UTCTime`.

    À défaut, on prend la date de fin (`end_time`, en secondes).
    """
    date, clock = tags.get("UTCDate"), tags.get("UTCTime")
    if date and clock:
        try:
            return datetime.strptime(f"{date} {clock}", "%Y.%m.%d %H:%M:%S").replace(tzinfo=UTC)
        except ValueError:
            pass
    if end_time is None:
        raise SourceError("Partie Chess.com sans date")
    return datetime.fromtimestamp(end_time, UTC)


def _result(white: str | None, black: str | None) -> Result:
    if white == "win":
        return Result.WHITE_WIN
    if black == "win":
        return Result.BLACK_WIN
    if white in DRAW_CODES or black in DRAW_CODES:
        return Result.DRAW
    return Result.UNKNOWN


def _opening_name(eco_url: str | None) -> str | None:
    """Nom lisible de l'ouverture, tiré de l'URL Chess.com.

    Ex. `.../openings/Ruy-Lopez-Opening-Jaenisch-Gambit` → `Ruy Lopez Opening Jaenisch Gambit`.
    """
    if not eco_url or "/openings/" not in eco_url:
        return None
    slug = eco_url.rstrip("/").rsplit("/", 1)[-1]
    return slug.replace("-", " ") or None


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : affiche les parties les plus récentes, de la plus récente à la plus ancienne.

    Chess.com renvoie les parties de la plus ancienne à la plus récente : tous les mois
    concernés sont donc téléchargés (utiliser `--since` pour limiter).
    """
    parser = argparse.ArgumentParser(description="Télécharge les parties d'un joueur Chess.com.")
    parser.add_argument("username", help="pseudo Chess.com")
    parser.add_argument(
        "--since",
        type=lambda s: datetime.fromisoformat(s).replace(tzinfo=UTC),
        help="date de début, format AAAA-MM-JJ (UTC)",
    )
    parser.add_argument("--max", type=int, default=10, help="nombre de parties récentes (10)")
    args = parser.parse_args(argv)

    with ChessComSource() as source:
        try:
            latest = deque(source.fetch_games(args.username, args.since), maxlen=args.max)
            for game in reversed(latest):
                m = game.meta
                print(
                    f"{m.date:%Y-%m-%d %H:%M}  {m.game_id}  {m.white} ({m.white_elo}) - "
                    f"{m.black} ({m.black_elo})  {m.result}  {m.time_control}  "
                    f"{m.opening or ''}"
                )
        except SourceError as exc:
            print(f"Erreur : {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
