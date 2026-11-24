"""Tests de l'API appelée depuis le JavaScript (sans fenêtre)."""

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeEngine, GameFactory

from chess_analyzer.models import Game, Site
from chess_analyzer.sources import InMemorySource
from chess_analyzer.storage.database import GameDatabase
from chess_analyzer.ui.analysis_service import AnalysisService
from chess_analyzer.ui.api import Api

SCHOLAR = '[Result "1-0"]\n\n1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'


def day(n: int) -> datetime:
    return datetime(2026, 11, n, 12, 0, tzinfo=UTC)


class Recorder:
    """Faux `publish` : enregistre ce qui serait envoyé à `window.state`."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    def __call__(self, key: str, value: Any) -> None:
        json.dumps(value)  # doit passer en JSON
        self.events.append((key, value))


@pytest.fixture
def remote_games(make_game: GameFactory) -> list[Game]:
    """Parties « sur les sites » : 3 Lichess de Pionnier, 1 Chess.com."""
    return [
        make_game(game_id="l1", date=day(1), pgn=SCHOLAR, white="Pionnier", black="a"),
        make_game(game_id="l2", date=day(2), pgn=SCHOLAR, white="b", black="Pionnier"),
        make_game(game_id="l3", date=day(3), pgn=SCHOLAR, white="Pionnier", black="c"),
        make_game(
            game_id="c1", site=Site.CHESSCOM, date=day(4), pgn=SCHOLAR, white="pionnier", black="d"
        ),
    ]


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "games.sqlite"


@pytest.fixture
def publish() -> Recorder:
    return Recorder()


@pytest.fixture
def api(db_path: Path, remote_games: list[Game], publish: Recorder) -> Api:
    def sources() -> list[InMemorySource]:
        return [
            InMemorySource(Site.LICHESS, remote_games, known_users=["Pionnier"]),
            InMemorySource(Site.CHESSCOM, remote_games, known_users=["pionnier"]),
        ]

    return Api(db_path, sources_factory=sources, publish=publish)


ACCOUNTS = [
    {"site": "lichess", "username": "Pionnier"},
    {"site": "chesscom", "username": "pionnier"},
]


# --- Synchronisation --------------------------------------------------------------------


def test_sync_downloads_and_reports(api: Api, publish: Recorder) -> None:
    """La synchro remplit la base, publie la progression et renvoie les bilans."""
    result = api.sync(ACCOUNTS)
    assert result["cancelled"] is False
    assert [(r["site"], r["added"], r["completed"]) for r in result["reports"]] == [
        ("lichess", 3, True),
        ("chesscom", 1, True),
    ]
    states = [value for key, value in publish.events if key == "sync"]
    assert states[0] == {"running": True, "report": None}
    assert states[-1]["running"] is False
    assert any(s["running"] and s["report"] for s in states)  # progression intermédiaire


def test_accounts_after_sync(api: Api) -> None:
    """Les comptes synchronisés apparaissent avec leur nombre de parties."""
    assert api.get_accounts() == []
    api.sync(ACCOUNTS)
    accounts = {(a["site"], a["username"]): a for a in api.get_accounts()}
    assert accounts[("lichess", "Pionnier")]["game_count"] == 3
    assert accounts[("chesscom", "pionnier")]["game_count"] == 1
    assert accounts[("lichess", "Pionnier")]["last_game_date"].startswith("2026-11-03")


def test_unknown_account_error_does_not_stop_others(api: Api) -> None:
    """Un pseudo inconnu donne une erreur dans son bilan, les autres comptes passent."""
    result = api.sync([{"site": "lichess", "username": "personne"}, ACCOUNTS[1]])
    first, second = result["reports"]
    assert "introuvable" in first["error"]
    assert second["added"] == 1


def test_invalid_sync_requests(api: Api) -> None:
    """Site inconnu ou pseudo vide : erreur claire, avant tout téléchargement."""
    with pytest.raises(ValueError, match="Site inconnu"):
        api.sync([{"site": "fics", "username": "x"}])
    with pytest.raises(ValueError, match="Pseudo vide"):
        api.sync([{"site": "lichess", "username": "  "}])


def test_only_one_sync_at_a_time(db_path: Path, remote_games: list[Game]) -> None:
    """Une deuxième synchro pendant la première est refusée."""
    started, release = threading.Event(), threading.Event()

    class SlowSource(InMemorySource):
        def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
            started.set()
            release.wait(5)
            return super().fetch_games(username, since)

    api = Api(db_path, sources_factory=lambda: [SlowSource(Site.LICHESS, remote_games)])
    worker = threading.Thread(target=api.sync, args=([ACCOUNTS[0]],))
    worker.start()
    assert started.wait(5)
    with pytest.raises(RuntimeError, match="déjà en cours"):
        api.sync([ACCOUNTS[0]])
    release.set()
    worker.join(5)
    assert api.sync([ACCOUNTS[0]])["cancelled"] is False  # le verrou est libéré


def test_cancel_sync(db_path: Path, make_game: GameFactory) -> None:
    """L'annulation arrête la synchro ; les parties reçues sont gardées."""
    many = [make_game(game_id=f"g{i}", date=day(1 + i % 20), white="Pionnier") for i in range(120)]
    api: Api

    class CancellingSource(InMemorySource):
        def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
            for i, game in enumerate(super().fetch_games(username, since)):
                if i == 60:
                    api.cancel_sync()
                yield game

    api = Api(db_path, sources_factory=lambda: [CancellingSource(Site.LICHESS, many)])
    result = api.sync([ACCOUNTS[0]])
    assert result["cancelled"] is True
    with GameDatabase(db_path) as db:
        assert 0 < db.count_games() < 120


def test_sources_are_closed(db_path: Path) -> None:
    """Les sources qui ont une méthode `close` sont fermées après la synchro."""
    closed: list[bool] = []

    class ClosableSource(InMemorySource):
        def close(self) -> None:
            closed.append(True)

    api = Api(db_path, sources_factory=lambda: [ClosableSource(Site.LICHESS, [], ["Pionnier"])])
    api.sync([ACCOUNTS[0]])
    assert closed == [True]


# --- Liste et ouverture des parties -----------------------------------------------------


def test_list_games(api: Api) -> None:
    """Liste filtrée et paginée, de la plus récente à la plus ancienne, en JSON."""
    api.sync(ACCOUNTS)
    everything = api.list_games()
    assert everything["total"] == 4
    assert [g["game_id"] for g in everything["games"]] == ["c1", "l3", "l2", "l1"]
    lichess = api.list_games("pionnier", "lichess", limit=2, offset=1)
    assert lichess["total"] == 3
    assert [g["game_id"] for g in lichess["games"]] == ["l2", "l1"]
    json.dumps(everything)


def test_open_game(api: Api) -> None:
    """Ouverture d'une partie : coups, positions, orientation du compte."""
    api.sync(ACCOUNTS)
    view = api.open_game("lichess", "l2", "pionnier")
    assert view["meta"]["game_id"] == "l2"
    assert view["orientation"] == "black"
    assert len(view["plies"]) == 7


def test_open_missing_game(api: Api) -> None:
    with pytest.raises(LookupError, match="introuvable"):
        api.open_game("lichess", "absente")


def test_private_helpers_are_not_exposed() -> None:
    """pywebview n'expose que les méthodes publiques : rien d'interne ne doit l'être."""
    public = {
        name for name in dir(Api) if not name.startswith("_") and callable(getattr(Api, name))
    }
    assert public == {
        "get_accounts",
        "list_games",
        "open_game",
        "sync",
        "cancel_sync",
        "analyse_game",
        "set_background_paused",
        "background_status",
    }


# --- Analyse ----------------------------------------------------------------------------


@pytest.fixture
def analysed_api(db_path: Path, remote_games: list[Game], publish: Recorder) -> Iterator[Api]:
    """Api avec un service d'analyse à faux moteurs, arrière-plan en pause."""
    service = AnalysisService(db_path, lambda: [FakeEngine()], publish, depth=6)
    service.set_paused(True)

    def sources() -> list[InMemorySource]:
        return [InMemorySource(Site.LICHESS, remote_games, known_users=["Pionnier"])]

    api = Api(db_path, sources_factory=sources, publish=publish, analysis=service)
    api.sync([ACCOUNTS[0]])
    yield api
    service.shutdown()


def test_analyse_game(analysed_api: Api) -> None:
    """L'analyse renvoie positions et coups alignés, en JSON, et remplit le résumé."""
    view = analysed_api.analyse_game("lichess", "l1")
    assert view is not None
    assert (view["site"], view["game_id"], view["engine"]) == ("lichess", "l1", "Faux moteur")
    assert len(view["positions"]) == len(view["moves"]) + 1 == 8
    first = view["positions"][0]
    assert first["win_white"] == 50.0 and first["eval"] == "+0.00"
    assert first["arrows"][0]["rank"] == 1 and len(first["arrows"][0]["orig"]) == 2
    assert view["positions"][-1]["eval"] == "1-0"  # position matée
    assert view["moves"][0]["category_label"]
    json.dumps(view)
    games = {g["game_id"]: g for g in analysed_api.list_games()["games"]}
    assert games["l1"]["summary"]["engine"] == "Faux moteur"
    assert games["l2"]["summary"] is None


def test_background_controls(analysed_api: Api) -> None:
    """Pause et état de l'arrière-plan."""
    status = analysed_api.set_background_paused(True)
    assert status["paused"] is True
    assert status["total"] == 3
    background = analysed_api.background_status()
    assert background is not None and background["done"] == 0


def test_analysis_unavailable(api: Api) -> None:
    """Sans service d'analyse, `analyse_game` le dit clairement."""
    assert api.background_status() is None
    with pytest.raises(RuntimeError, match="indisponible"):
        api.analyse_game("lichess", "l1")
