"""Tests du service d'analyse (priorité, arrière-plan, pause, arrêt), avec de faux moteurs."""

import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import chess
import pytest
from conftest import FakeEngine, GameFactory

from chess_analyzer.analysis.engine import EngineError, EngineNotFoundError
from chess_analyzer.analysis.game_analyzer import AnalysisCancelled
from chess_analyzer.models import Site
from chess_analyzer.storage.database import GameDatabase
from chess_analyzer.ui.analysis_service import EXPLORE_DEPTH, AnalysisService

# 12 demi-coups (aller-retour des cavaliers, sans quintuple répétition).
SHUFFLE = '[Result "*"]\n\n1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 Nf6 4. Ng1 Ng8 5. Nc3 Nc6 6. Nb1 Nb8 *\n'


class Recorder:
    """Faux `publish` : garde les publications, thread-safe."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []
        self.lock = threading.Lock()

    def __call__(self, key: str, value: Any) -> None:
        with self.lock:
            self.events.append((key, value))

    def values(self, key: str) -> list[Any]:
        with self.lock:
            return [v for k, v in self.events if k == key]


def wait_until(predicate: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("délai dépassé")
        time.sleep(0.01)


def day(n: int) -> datetime:
    return datetime(2026, 11, n, 12, 0, tzinfo=UTC)


@pytest.fixture
def db_path(tmp_path: Path, make_game: GameFactory) -> Path:
    """Base avec 4 parties de 12 demi-coups, g4 la plus récente."""
    path = tmp_path / "games.sqlite"
    with GameDatabase(path) as db:
        db.add_games(make_game(game_id=f"g{i}", date=day(i), pgn=SHUFFLE) for i in range(1, 5))
    return path


@pytest.fixture
def publish() -> Recorder:
    return Recorder()


def make_service(
    db_path: Path, publish: Recorder, engines: list[FakeEngine] | None = None
) -> tuple[AnalysisService, list[FakeEngine]]:
    engines = engines if engines is not None else [FakeEngine(), FakeEngine()]
    return AnalysisService(db_path, lambda: engines, publish, depth=8), engines


@pytest.fixture
def service_factory(
    db_path: Path, publish: Recorder
) -> Iterator[Callable[..., tuple[AnalysisService, list[FakeEngine]]]]:
    services: list[AnalysisService] = []

    def factory(
        engines: list[FakeEngine] | None = None,
    ) -> tuple[AnalysisService, list[FakeEngine]]:
        service, used = make_service(db_path, publish, engines)
        services.append(service)
        return service, used

    yield factory
    for service in services:
        service.shutdown()


def analysed(db_path: Path) -> int:
    with GameDatabase(db_path) as db:
        return db.count_games() - db.count_unanalysed()


# --- Arrière-plan -----------------------------------------------------------------------


def test_background_analyses_newest_first(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any]
) -> None:
    """Toutes les parties sont analysées, de la plus récente à la plus ancienne."""
    service, _ = service_factory()
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    order = [v["game_id"] for v in publish.values("summary")]
    assert order == ["g4", "g3", "g2", "g1"]
    wait_until(lambda: not service.status()["running"])
    assert service.status() == {
        "running": False,
        "paused": False,
        "done": 4,
        "total": 4,
        "error": None,
    }
    summary = publish.values("summary")[0]["summary"]
    assert summary["engine"] == "Faux moteur"
    assert set(summary["white"]["counts"]) >= {"best", "blunder"}


def test_pause_and_resume(db_path: Path, service_factory: Callable[..., Any]) -> None:
    """En pause, rien n'est analysé en arrière-plan ; la reprise relance l'analyse."""
    service, _ = service_factory()
    service.set_paused(True)
    service.start()
    time.sleep(0.2)
    assert analysed(db_path) == 0
    assert service.status()["paused"] is True
    service.set_paused(False)
    wait_until(lambda: analysed(db_path) == 4)


def test_wake_after_new_games(
    db_path: Path, make_game: GameFactory, service_factory: Callable[..., Any]
) -> None:
    """Une fois tout analysé, de nouvelles parties sont prises après `wake`."""
    service, _ = service_factory()
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    with GameDatabase(db_path) as db:
        db.add_game(make_game(game_id="g9", date=day(9), pgn=SHUFFLE))
    service.wake()
    wait_until(lambda: analysed(db_path) == 5)


def test_unreadable_game_is_skipped(
    db_path: Path, make_game: GameFactory, service_factory: Callable[..., Any]
) -> None:
    """Une partie au PGN illisible est sautée, les autres sont analysées."""
    with GameDatabase(db_path) as db:
        db.add_game(make_game(game_id="bad", date=day(20), pgn='[Result "*"]\n\n1. e4 e4 *\n'))
    service, _ = service_factory()
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    assert service.status()["error"] is None


# --- Priorité ---------------------------------------------------------------------------


def test_priority_interrupts_background(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any]
) -> None:
    """La partie ouverte passe devant l'arrière-plan, qui reprend ensuite."""
    service, _ = service_factory([FakeEngine(delay=0.03)])
    service.start()
    wait_until(lambda: service.status()["running"])
    started = time.monotonic()
    analysis = service.analyse_now(Site.LICHESS, "g1")  # la plus ancienne
    elapsed = time.monotonic() - started
    assert len(analysis.positions) == 13
    # 13 positions à 0,03 s : moins d'une partie d'arrière-plan d'attente au plus.
    assert elapsed < 13 * 0.03 * 2 + 1
    assert publish.values("summary")[0]["game_id"] == "g1"
    progress = [v for v in publish.values("analysis") if v["game_id"] == "g1"]
    assert progress[-1] == {"site": "lichess", "game_id": "g1", "done": 13, "total": 13}
    wait_until(lambda: analysed(db_path) == 4)


def test_new_priority_cancels_previous(service_factory: Callable[..., Any]) -> None:
    """Ouvrir une autre partie annule l'analyse prioritaire en cours."""
    service, _ = service_factory([FakeEngine(delay=0.03)])
    service.set_paused(True)
    results: dict[str, Any] = {}

    def open_first() -> None:
        try:
            results["g1"] = service.analyse_now(Site.LICHESS, "g1")
        except AnalysisCancelled as exc:
            results["g1"] = exc

    first = threading.Thread(target=open_first)
    first.start()
    time.sleep(0.1)
    second = service.analyse_now(Site.LICHESS, "g2")
    first.join(5)
    assert isinstance(results["g1"], AnalysisCancelled)
    assert len(second.positions) == 13


def test_priority_works_while_paused(db_path: Path, service_factory: Callable[..., Any]) -> None:
    """La pause ne concerne que l'arrière-plan."""
    service, _ = service_factory()
    service.set_paused(True)
    service.analyse_now(Site.LICHESS, "g2")
    assert analysed(db_path) == 1


def test_missing_game(service_factory: Callable[..., Any]) -> None:
    service, _ = service_factory()
    service.set_paused(True)
    with pytest.raises(LookupError, match="introuvable"):
        service.analyse_now(Site.LICHESS, "absente")


# --- Échiquier d'analyse -----------------------------------------------------------------


def test_analyse_position(service_factory: Callable[..., Any]) -> None:
    """Une position seule, à la profondeur de l'échiquier d'analyse, même en pause."""
    service, engines = service_factory()
    service.set_paused(True)
    position = service.analyse_position(chess.STARTING_FEN)
    assert position.fen == chess.STARTING_FEN
    assert position.depth == EXPLORE_DEPTH
    assert sum(e.calls for e in engines) == 1


def test_newer_position_replaces_waiting_one(service_factory: Callable[..., Any]) -> None:
    """Une position pas encore commencée est remplacée par la suivante (AnalysisCancelled)."""
    service, _ = service_factory([FakeEngine(delay=0.03)])
    service.set_paused(True)
    results: dict[str, Any] = {}

    def run(name: str, fen: str) -> None:
        try:
            results[name] = service.analyse_position(fen)
        except AnalysisCancelled as exc:
            results[name] = exc

    # La partie ouverte occupe le moteur : les positions attendent leur tour.
    game = threading.Thread(target=lambda: service.analyse_now(Site.LICHESS, "g1"))
    game.start()
    time.sleep(0.05)
    first = threading.Thread(target=run, args=("first", chess.STARTING_FEN))
    first.start()
    time.sleep(0.05)
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    run("second", after_e4)
    first.join(5)
    game.join(5)
    assert isinstance(results["first"], AnalysisCancelled)
    assert results["second"].fen == after_e4


def test_position_interrupts_background(db_path: Path, service_factory: Callable[..., Any]) -> None:
    """L'arrière-plan cède la place à une position, puis reprend."""
    service, _ = service_factory([FakeEngine(delay=0.03)])
    service.start()
    wait_until(lambda: service.status()["running"])
    started = time.monotonic()
    service.analyse_position(chess.STARTING_FEN)
    assert time.monotonic() - started < 1
    wait_until(lambda: analysed(db_path) == 4)


# --- Erreurs et arrêt -------------------------------------------------------------------


def test_engine_not_found(db_path: Path, publish: Recorder) -> None:
    """Sans Stockfish : message clair, arrière-plan arrêté, l'appli continue."""

    def no_engine() -> list[FakeEngine]:
        raise EngineNotFoundError

    service = AnalysisService(db_path, no_engine, publish)
    try:
        service.start()
        wait_until(lambda: service.status()["error"] is not None)
        assert "stockfish_install" in service.status()["error"]
        with pytest.raises(EngineError):
            service.analyse_now(Site.LICHESS, "g1")
        assert analysed(db_path) == 0
    finally:
        service.shutdown()


def test_shutdown_closes_engines(service_factory: Callable[..., Any]) -> None:
    """L'arrêt ferme les moteurs ; une demande ensuite est refusée."""
    service, engines = service_factory()
    service.analyse_now(Site.LICHESS, "g1")
    service.shutdown()
    assert all(e.closed for e in engines)
    with pytest.raises(AnalysisCancelled):
        service.analyse_now(Site.LICHESS, "g2")


def test_status_counts(db_path: Path, service_factory: Callable[..., Any]) -> None:
    """`status` compte les parties analysées sur le total."""
    service, _ = service_factory()
    assert service.status()["done"] == 0
    assert service.status()["total"] == 4
    service.set_paused(True)
    service.analyse_now(Site.LICHESS, "g3")
    assert service.status()["done"] == 1


def test_published_values_are_json(publish: Recorder, service_factory: Callable[..., Any]) -> None:
    """Tout ce qui est publié vers le JavaScript passe en JSON."""
    import json

    service, _ = service_factory()
    service.analyse_now(Site.LICHESS, "g1")
    for _, value in publish.events:
        json.dumps(value)
