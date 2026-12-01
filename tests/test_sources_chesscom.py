"""Tests de la source Chess.com, avec la PubAPI simulée par `respx`.

Les fixtures `fixtures/chesscom/` sont de vraies réponses de la PubAPI (joueur public
pionnier), réduites à quelques parties : rapide, correspondance (daily), bughouse
(variante ignorée, sans PGN), nulle par répétition.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from chess_analyzer.models import Result, Site
from chess_analyzer.sources import GameSource, RateLimitError, SourceError, UserNotFoundError
from chess_analyzer.sources.chesscom import (
    MAX_RETRIES,
    ChessComSource,
    game_from_json,
    main,
    pgn_tags,
)

FIXTURES = Path(__file__).parent / "fixtures" / "chesscom"
API = "https://api.chess.com/pub/player/pionnier/games"
MONTHS = ("09", "10", "11")


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def month_games(month: str) -> list[dict[str, Any]]:
    return load(f"games_2026_{month}.json")["games"]


@pytest.fixture
def api() -> respx.MockRouter:
    """PubAPI simulée avec les fixtures ; toute requête non prévue fait échouer le test."""
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/archives").respond(json=load("archives.json"))
        for month in MONTHS:
            router.get(f"{API}/2026/{month}").respond(json=load(f"games_2026_{month}.json"))
        yield router


@pytest.fixture
def source() -> ChessComSource:
    """Source sans vraie pause après un HTTP 429."""
    with ChessComSource(sleep=lambda _: None) as src:
        yield src


# --- Conversion JSON -> Game ------------------------------------------------------------


def test_rapid_game_is_converted() -> None:
    """Partie rapide : métadonnées, date de début tirée du PGN, ouverture lisible."""
    game = game_from_json(month_games("11")[0])
    assert game is not None
    meta = game.meta
    assert meta.key == (Site.CHESSCOM, "facade0d-0000-4000-8000-000000000013")
    assert meta.date == datetime(2026, 11, 1, 17, 37, 55, tzinfo=UTC)
    assert (meta.white, meta.white_elo) == ("Joueur_b", 477)
    assert (meta.black, meta.black_elo) == ("pionnier", 505)
    assert meta.time_control == "600"
    assert meta.result is Result.BLACK_WIN
    assert meta.eco == "C63"
    assert meta.opening == "Ruy Lopez Opening Jaenisch Gambit 4.d3 fxe4 5.dxe4 Nf6"
    assert "[%clk" in game.pgn


def test_draw_by_repetition() -> None:
    """Une répétition de coups est une nulle."""
    game = game_from_json(month_games("11")[1])
    assert game is not None
    assert game.meta.result is Result.DRAW


def test_daily_game() -> None:
    """Partie en correspondance : cadence PGN `1/259200` (3 jours par coup)."""
    game = game_from_json(month_games("09")[1])
    assert game is not None
    assert game.meta.time_control == "1/259200"
    assert game.meta.result is Result.WHITE_WIN
    assert game.meta.date == datetime(2026, 9, 15, 16, 1, 0, tzinfo=UTC)


def test_bughouse_is_skipped() -> None:
    """Le bughouse (variante non gérée, sans PGN) est ignoré."""
    assert game_from_json(month_games("09")[2]) is None


def test_date_falls_back_to_end_time() -> None:
    """Sans balises `UTCDate`/`UTCTime`, la date de fin sert de date."""
    data = dict(month_games("11")[0])
    data["pgn"] = '[Event "Live Chess"]\n[Result "0-1"]\n\n1. e4 e5 0-1\n'
    game = game_from_json(data)
    assert game is not None
    assert game.meta.date == datetime.fromtimestamp(data["end_time"], UTC)
    assert game.meta.eco is None


def test_unknown_result_code() -> None:
    """Un code de résultat inconnu donne `Result.UNKNOWN`."""
    data = dict(month_games("11")[0])
    data["white"] = dict(data["white"], result="mystere")
    data["black"] = dict(data["black"], result="mystere")
    game = game_from_json(data)
    assert game is not None
    assert game.meta.result is Result.UNKNOWN


def test_missing_pgn_raises() -> None:
    """Une partie d'échecs classique sans PGN est une réponse invalide."""
    data = dict(month_games("11")[0])
    del data["pgn"]
    with pytest.raises(SourceError, match="pgn"):
        game_from_json(data)


def test_pgn_tags() -> None:
    """Les balises d'en-tête sont lues sans toucher aux coups."""
    tags = pgn_tags('[White "a"]\n[Black "b c"]\n\n1. e4 {[%clk 0:09:58]} *\n')
    assert tags == {"White": "a", "Black": "b c"}


# --- ChessComSource avec l'API simulée --------------------------------------------------


def test_source_satisfies_protocol(source: ChessComSource) -> None:
    """`ChessComSource` respecte l'interface `GameSource`."""
    assert isinstance(source, GameSource)
    assert source.site is Site.CHESSCOM


def test_fetch_all_games(api: respx.MockRouter, source: ChessComSource) -> None:
    """Toutes les parties d'échecs des trois mois, du plus ancien au plus récent."""
    games = list(source.fetch_games("pionnier"))
    assert [g.meta.date.month for g in games] == [9, 9, 10, 11, 11]


def test_incomplete_game_is_skipped(source: ChessComSource) -> None:
    """Une partie sans PGN (ou à PGN vide) est sautée : les autres arrivent quand même."""
    games = month_games("11")
    no_pgn = {k: v for k, v in games[0].items() if k != "pgn"}
    empty_pgn = dict(games[0], pgn="", uuid="vide")
    with respx.mock() as router:
        router.get(f"{API}/archives").respond(json={"archives": [f"{API}/2026/11"]})
        router.get(f"{API}/2026/11").respond(json={"games": [no_pgn, empty_pgn, *games]})
        fetched = list(source.fetch_games("pionnier"))
    assert len(fetched) == len([g for g in games if g.get("rules") in ("chess", "chess960")])


def test_username_is_lowercased_in_url(api: respx.MockRouter, source: ChessComSource) -> None:
    """Le pseudo est mis en minuscules dans l'URL (la PubAPI l'attend ainsi)."""
    assert len(list(source.fetch_games("Pionnier"))) == 5


def test_since_skips_old_months(api: respx.MockRouter, source: ChessComSource) -> None:
    """Avec `since`, les mois antérieurs ne sont pas téléchargés et `since` est inclus."""
    since = datetime(2026, 11, 1, 17, 37, 55, tzinfo=UTC)
    games = list(source.fetch_games("pionnier", since=since))
    assert [g.meta.game_id[:8] for g in games] == ["facade0d", "facade02"]
    assert not api.routes[1].called  # 2026/09
    assert not api.routes[2].called  # 2026/10


def test_since_filters_within_month(api: respx.MockRouter, source: ChessComSource) -> None:
    """Dans le mois de `since`, les parties commencées avant sont écartées."""
    since = datetime(2026, 11, 10, tzinfo=UTC)
    games = list(source.fetch_games("pionnier", since=since))
    assert [g.meta.result for g in games] == [Result.DRAW]


def test_months_are_fetched_lazily(api: respx.MockRouter, source: ChessComSource) -> None:
    """Seules les archives sont demandées à l'appel ; les mois le sont à l'itération."""
    games = source.fetch_games("pionnier")
    assert [r.call_count for r in api.routes] == [1, 0, 0, 0]
    next(games)
    assert [r.call_count for r in api.routes] == [1, 1, 0, 0]


def test_user_agent_is_identifiable(api: respx.MockRouter, source: ChessComSource) -> None:
    """La PubAPI exige un User-Agent qui identifie l'outil."""
    list(source.fetch_games("pionnier"))
    assert api.calls[0].request.headers["User-Agent"].startswith("chess-analyzer/")


def test_unknown_user(source: ChessComSource) -> None:
    """HTTP 404 sur les archives → `UserNotFoundError`, levée dès l'appel."""
    with respx.mock() as router:
        router.get(f"{API}/archives").respond(404, json={"code": 0, "message": "not found"})
        with pytest.raises(UserNotFoundError) as excinfo:
            source.fetch_games("pionnier")
    assert excinfo.value.username == "pionnier"


def test_rate_limit_pause_then_success() -> None:
    """Après un HTTP 429, la source attend le délai `Retry-After` puis réessaie."""
    pauses: list[float] = []
    with respx.mock() as router:
        router.get(f"{API}/archives").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "7"}),
                httpx.Response(200, json={"archives": []}),
            ]
        )
        with ChessComSource(sleep=pauses.append) as source:
            assert list(source.fetch_games("pionnier")) == []
    assert pauses == [7.0]


def test_rate_limit_gives_up(source: ChessComSource) -> None:
    """Après `MAX_RETRIES` nouveaux essais, `RateLimitError` est levée."""
    with respx.mock() as router:
        route = router.get(f"{API}/archives").respond(429)
        with pytest.raises(RateLimitError):
            source.fetch_games("pionnier")
    assert route.call_count == MAX_RETRIES + 1


def test_server_error(source: ChessComSource) -> None:
    """Autre erreur HTTP → `SourceError`."""
    with respx.mock() as router:
        router.get(f"{API}/archives").respond(503)
        with pytest.raises(SourceError, match="503"):
            source.fetch_games("pionnier")


def test_network_error(source: ChessComSource) -> None:
    """Erreur réseau → `SourceError`."""
    with respx.mock() as router:
        router.get(f"{API}/archives").mock(side_effect=httpx.ConnectError("pas de réseau"))
        with pytest.raises(SourceError, match="injoignable"):
            source.fetch_games("pionnier")


def test_invalid_json(source: ChessComSource) -> None:
    """Réponse non JSON → `SourceError`."""
    with respx.mock() as router:
        router.get(f"{API}/archives").respond(200, text="<html>")
        with pytest.raises(SourceError, match="illisible"):
            source.fetch_games("pionnier")


def test_naive_since_is_rejected(source: ChessComSource) -> None:
    """`since` sans fuseau est refusé avant toute requête."""
    with pytest.raises(ValueError, match="fuseau"):
        source.fetch_games("pionnier", since=datetime(2026, 11, 1))


def test_daily_game_finished_since(source: ChessComSource) -> None:
    """Partie par correspondance commencée avant la dernière partie connue et finie après : elle
    n'était jamais téléchargée."""
    game = dict(month_games("11")[0])
    started = datetime(2026, 10, 3, tzinfo=UTC)
    game["pgn"] = re.sub(r'UTCDate "[^"]*"', 'UTCDate "2026.10.03"', game["pgn"])
    game["end_time"] = int(datetime(2026, 11, 20, tzinfo=UTC).timestamp())
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{API}/archives").respond(json={"archives": [f"{API}/2026/11"]})
        router.get(f"{API}/2026/11").respond(json={"games": [game]})
        since = datetime(2026, 11, 15, tzinfo=UTC)
        [fetched] = source.fetch_games("pionnier", since=since)
        assert fetched.meta.date.date() == started.date()
        after = datetime(2026, 11, 21, tzinfo=UTC)
        assert list(source.fetch_games("pionnier", since=after)) == []


def test_months_are_not_in_utc(api: respx.MockRouter, source: ChessComSource) -> None:
    """Le 1er du mois à 1 h UTC, les parties sont encore rangées dans le mois d'avant : il n'est
    pas sauté (elles étaient perdues)."""
    list(source.fetch_games("pionnier", since=datetime(2026, 11, 1, 1, 30, tzinfo=UTC)))
    assert not api.routes[1].called  # 2026/09
    assert api.routes[2].called  # 2026/10


def test_long_rate_limit_is_an_error() -> None:
    """`Retry-After` d'une heure : erreur tout de suite, la mise à jour ne reste pas bloquée."""
    pauses: list[float] = []
    with respx.mock() as router:
        router.get(f"{API}/archives").respond(429, headers={"Retry-After": "3600"})
        with ChessComSource(sleep=pauses.append) as source, pytest.raises(RateLimitError):
            source.fetch_games("pionnier")
    assert pauses == []


# --- CLI --------------------------------------------------------------------------------


def test_cli_shows_latest_games_first(
    api: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    """Le CLI affiche les `--max` parties les plus récentes, la plus récente en premier."""
    assert main(["pionnier", "--max", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("2026-11-14")
    assert lines[1].startswith("2026-11-01")


def test_cli_unknown_user(capsys: pytest.CaptureFixture[str]) -> None:
    """Le CLI renvoie 1 et un message en français si le joueur n'existe pas."""
    with respx.mock() as router:
        router.get(f"{API}/archives").respond(404)
        assert main(["pionnier"]) == 1
    assert "introuvable" in capsys.readouterr().err
