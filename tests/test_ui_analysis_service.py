"""Tests du service d'analyse (priorité, arrière-plan, pause, arrêt), avec de faux moteurs."""

import sqlite3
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
from chess_analyzer.storage.database import DatabaseError, GameDatabase
from chess_analyzer.ui.analysis_service import AnalysisService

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


# --- Analyse en direct ---------------------------------------------------------------


def test_background_yields_to_live_analysis(
    db_path: Path, service_factory: Callable[..., Any]
) -> None:
    """Pendant l'analyse en direct, l'arrière-plan s'interrompt puis reprend à la fin."""
    service, _ = service_factory([FakeEngine(delay=0.03)])
    service.start()
    wait_until(lambda: service.status()["running"])
    service.set_live_busy(True)
    wait_until(lambda: not service.status()["running"])
    done = analysed(db_path)
    time.sleep(0.3)
    assert analysed(db_path) == done  # rien n'avance pendant le direct
    service.set_live_busy(False)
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


class CrashingEngine(FakeEngine):
    """Faux moteur qui plante tant que `crash` est vrai (processus Stockfish mort)."""

    def __init__(self) -> None:
        super().__init__()
        self.crash = False

    def analyse(
        self,
        fen: str,
        depth: int | None = None,
        time_s: float | None = None,
        multipv: int = 2,
        chess960: bool = False,
    ) -> Any:
        if self.crash:
            raise EngineError("Stockfish s'est arrêté pendant l'analyse")
        return super().analyse(fen, depth, time_s, multipv)


def test_engine_crash_restarts_pool(db_path: Path, publish: Recorder) -> None:
    """Stockfish planté pendant la partie ouverte : le pool est relancé à la demande suivante."""
    pools: list[CrashingEngine] = []

    def factory() -> list[CrashingEngine]:
        pools.append(CrashingEngine())
        return [pools[-1]]

    service = AnalysisService(db_path, factory, publish, depth=8)
    try:
        service.set_paused(True)
        service.analyse_now(Site.LICHESS, "g1")
        pools[-1].crash = True
        with pytest.raises(EngineError):
            service.analyse_now(Site.LICHESS, "g2")
        assert pools[0].closed
        service.analyse_now(Site.LICHESS, "g2")  # nouveau moteur
        assert len(pools) == 2
    finally:
        service.shutdown()


def test_game_crashing_the_engine_is_skipped(db_path: Path, publish: Recorder) -> None:
    """Arrière-plan : une partie qui fait planter le moteur deux fois est sautée."""
    pools: list[CrashingEngine] = []

    def factory() -> list[CrashingEngine]:
        engine = CrashingEngine()
        engine.crash = len(pools) < 2  # les deux premiers moteurs plantent sur g4
        pools.append(engine)
        return [engine]

    service = AnalysisService(db_path, factory, publish, depth=8)
    try:
        service.start()
        wait_until(lambda: analysed(db_path) == 3)  # g4 sautée, les 3 autres analysées
        assert len(pools) == 3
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


# --- Analyses gardées en base ---------------------------------------------------------------


def no_engine() -> list[FakeEngine]:
    raise AssertionError("aucun moteur ne devait démarrer")


def test_kept_analysis_opens_without_engine(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any]
) -> None:
    """Une partie déjà analysée se rouvre à l'identique, sans démarrer Stockfish."""
    service, _ = service_factory()
    service.set_paused(True)
    first = service.analyse_now(Site.LICHESS, "g2")
    service.shutdown()

    again = AnalysisService(db_path, no_engine, publish, depth=8)
    assert again.analyse_now(Site.LICHESS, "g2") == first
    again.shutdown()

    other_depth = AnalysisService(db_path, lambda: [FakeEngine()], publish, depth=9)
    other_depth.set_paused(True)  # autre profondeur : analyse refaite
    assert other_depth.analyse_now(Site.LICHESS, "g2").report.depth == 9
    other_depth.shutdown()


def test_kept_analysis_of_a_changed_game_is_redone(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any], make_game: GameFactory
) -> None:
    service, _ = service_factory()
    service.set_paused(True)
    service.analyse_now(Site.LICHESS, "g2")
    with GameDatabase(db_path) as db:
        db.add_game(make_game(game_id="g2", date=day(2), pgn="1. e4 e5 *"))
    analysis = service.analyse_now(Site.LICHESS, "g2")
    assert len(analysis.report.moves) == 2
    board = chess.Board()
    board.push_san("e4")
    assert analysis.positions[1].fen == board.fen()  # celle de la nouvelle partie


def test_new_classification_rules_need_no_engine(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any]
) -> None:
    """Règles de classement changées : résumés refaits d'après les positions gardées."""
    service, _ = service_factory()
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    service.shutdown()
    with GameDatabase(db_path) as db:
        db._conn.execute("UPDATE reports SET version = 1")
        db._conn.commit()
    assert analysed(db_path) == 0

    again = AnalysisService(db_path, no_engine, publish, depth=8)
    again.start()
    wait_until(lambda: analysed(db_path) == 4)
    again.shutdown()


def test_stored_callback(db_path: Path, service_factory: Callable[..., Any]) -> None:
    """`bind` : appelée pour chaque analyse calculée (élagage du cache)."""
    service, _ = service_factory()
    stored: list[int] = []
    service.bind(lambda key: stored.append(1))
    service.start()
    wait_until(lambda: len(stored) == 4)


# --- Concurrence ------------------------------------------------------------------------------


def test_replaced_request_that_never_started_is_answered(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any]
) -> None:
    """Trois parties ouvertes à la suite : celle du milieu, remplacée avant d'avoir commencé,
    attendait pour toujours (thread et promesse JavaScript perdus)."""
    service, _ = service_factory([FakeEngine(delay=0.15)])
    service.set_paused(True)
    outcomes: dict[str, str] = {}

    def ask(game_id: str) -> None:
        try:
            service.analyse_now(Site.LICHESS, game_id)
            outcomes[game_id] = "ok"
        except AnalysisCancelled:
            outcomes[game_id] = "annulée"

    threads = []
    for game_id in ("g1", "g2", "g3"):
        threads.append(threading.Thread(target=ask, args=(game_id,), daemon=True))
        threads[-1].start()
        time.sleep(0.04)
    for thread in threads:
        thread.join(10)
    assert outcomes == {"g1": "annulée", "g2": "annulée", "g3": "ok"}


def test_background_failure_does_not_kill_the_thread(
    db_path: Path,
    publish: Recorder,
    service_factory: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Base occupée pendant l'arrière-plan : la partie ouverte ensuite est quand même analysée."""
    service, _ = service_factory()

    def fail(self: GameDatabase, limit: int | None = None) -> list[Any]:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(GameDatabase, "unanalysed_games", fail)
    service.start()
    wait_until(lambda: "database is locked" in capsys.readouterr().err)
    assert service.analyse_now(Site.LICHESS, "g1").report.moves


# --- Moteurs inactifs ---------------------------------------------------------------------------


def test_idle_engines_are_closed_then_restarted(db_path: Path, publish: Recorder) -> None:
    pools: list[list[FakeEngine]] = []

    def factory() -> list[FakeEngine]:
        pools.append([FakeEngine()])
        return pools[-1]

    service = AnalysisService(db_path, factory, publish, depth=8, idle_s=0.2)
    service.set_paused(True)
    service.analyse_now(Site.LICHESS, "g1")
    wait_until(lambda: pools[0][0].closed)
    service.analyse_now(Site.LICHESS, "g2")
    assert len(pools) == 2
    service.shutdown()
    assert pools[1][0].closed


def test_engines_stay_open_while_used(db_path: Path, publish: Recorder) -> None:
    pools: list[list[FakeEngine]] = []

    def factory() -> list[FakeEngine]:
        pools.append([FakeEngine()])
        return pools[-1]

    service = AnalysisService(db_path, factory, publish, depth=8, idle_s=0.5)
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    assert len(pools) == 1 and not pools[0][0].closed
    service.shutdown()


def test_slow_page_does_not_hold_the_engines(db_path: Path) -> None:
    """Page lente à répondre : l'analyse n'attend pas chaque publication, et la progression
    finale arrive quand même, dans l'ordre."""
    seen: list[int] = []

    def slow_publish(key: str, value: Any) -> None:
        if key == "analysis":
            time.sleep(0.15)
            seen.append(value["done"])

    engines = [FakeEngine(delay=0.01), FakeEngine(delay=0.01)]
    service = AnalysisService(db_path, lambda: engines, slow_publish, depth=8)
    service.set_paused(True)
    started = time.monotonic()
    service.analyse_now(Site.LICHESS, "g1")
    assert time.monotonic() - started < 1.0  # 13 × 0,15 s = 2 s si chacune était attendue
    assert seen[-1] == 13 and seen == sorted(seen) and len(seen) < 13
    service.shutdown()


def test_unexpected_error_on_a_game_does_not_block_the_others(
    db_path: Path, service_factory: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Erreur inattendue sur une partie : elle est sautée. Avant, l'arrière-plan s'arrêtait et la
    reprenait en premier à chaque fois, sans jamais analyser les suivantes."""
    from chess_analyzer.ui import analysis_service as module

    original = module.GameAnalyzer.analyse_game_detailed

    def analyse(self: Any, game: Any, *args: Any, **kwargs: Any) -> Any:
        if game.meta.game_id == "g4":
            raise KeyError("inattendu")
        return original(self, game, *args, **kwargs)

    monkeypatch.setattr(module.GameAnalyzer, "analyse_game_detailed", analyse)
    service, _ = service_factory()
    service.start()
    wait_until(lambda: analysed(db_path) == 3)


def test_analysis_is_shown_even_if_it_cannot_be_kept(
    service_factory: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Disque plein ou base occupée : la partie ouverte est affichée quand même."""

    def full(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(GameDatabase, "save_report_summary", full)
    service, _ = service_factory()
    service.set_paused(True)
    assert len(service.analyse_now(Site.LICHESS, "g1").report.moves) == 12


def test_thread_restarts_after_a_database_error(
    service_factory: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Base occupée au démarrage du thread : la partie suivante le relance, au lieu d'attendre
    pour toujours."""
    from chess_analyzer.ui import analysis_service as module

    service, _ = service_factory()
    service.set_paused(True)
    real = module.GameDatabase

    def busy(path: Any) -> Any:
        if threading.current_thread().name == "analyse":
            raise DatabaseError("database is locked")
        return real(path)

    monkeypatch.setattr(module, "GameDatabase", busy)
    with pytest.raises(DatabaseError):
        service.analyse_now(Site.LICHESS, "g1")
    monkeypatch.setattr(module, "GameDatabase", real)
    assert service.analyse_now(Site.LICHESS, "g1").report.moves


def test_engine_is_tried_again_after_a_sync(db_path: Path, publish: Recorder) -> None:
    """Stockfish qui n'a pas démarré (PC trop chargé) : réessayé après la mise à jour suivante ;
    l'arrière-plan restait arrêté jusqu'à l'ouverture d'une partie."""
    starts = iter([False])

    def engines() -> list[FakeEngine]:
        if not next(starts, True):
            raise EngineError("Impossible de démarrer Stockfish")
        return [FakeEngine()]

    service = AnalysisService(db_path, engines, publish, depth=8)
    service.start()
    wait_until(lambda: service.status()["error"] is not None)
    service.wake()
    wait_until(lambda: analysed(db_path) == 4)
    assert service.status()["error"] is None
    service.shutdown()


# --- Dernières parties préparées à l'avance -----------------------------------------------------


def forget_analyses(db_path: Path) -> None:
    """Résumés gardés, analyses effacées (parties analysées avant le cache, ou élaguées)."""
    with GameDatabase(db_path) as db:
        db.clear_cache()


def test_preferred_games_first(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any]
) -> None:
    """Parties préférées avant les autres, dans l'ordre ; une partie absente est ignorée."""
    service, _ = service_factory()
    service.prefer([(Site.LICHESS, "absente"), (Site.LICHESS, "g1"), (Site.LICHESS, "g3")])
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    assert [v["game_id"] for v in publish.values("summary")] == ["g1", "g3", "g4", "g2"]


def test_preferred_game_with_a_summary_is_analysed_again(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any]
) -> None:
    """Résumé présent mais analyse absente : calculée, **une fois** par session (élaguée aussitôt
    écrite, elle serait refaite sans fin)."""
    service, _ = service_factory()
    stored: list[Any] = []
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    service.shutdown()
    forget_analyses(db_path)

    again, engines = service_factory([FakeEngine()])
    again.bind(stored.append)
    key = (Site.LICHESS, "g4")
    again.start()
    again.prefer([key])
    wait_until(lambda: stored == [key])
    assert again.kept_analysis(*key) is not None
    forget_analyses(db_path)
    again.prefer([key])
    time.sleep(0.2)
    assert stored == [key]
    assert engines[0].calls == 13


def test_kept_preferred_game_needs_no_engine(
    db_path: Path, service_factory: Callable[..., Any]
) -> None:
    """Analyse déjà gardée : les moteurs ne démarrent pas."""
    service, _ = service_factory()
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    service.shutdown()
    again = AnalysisService(db_path, no_engine, depth=8)
    again.start()
    again.prefer([(Site.LICHESS, "g4")])
    time.sleep(0.2)
    assert again._engines is None
    again.shutdown()


@pytest.mark.parametrize("busy", ["", "pause", "direct"])
def test_opening_the_game_being_analysed_finishes_it(
    db_path: Path, publish: Recorder, service_factory: Callable[..., Any], busy: str
) -> None:
    """La partie ouverte est celle de l'arrière-plan : elle se termine (même en pause ou pendant
    l'analyse en direct) au lieu de repartir de zéro, avec sa progression."""
    service, engines = service_factory([FakeEngine(delay=0.05)])
    service.start()
    wait_until(lambda: engines[0].calls >= 4)
    result: list[Any] = []
    opened = threading.Thread(
        target=lambda: result.append(service.analyse_now(Site.LICHESS, "g4")), daemon=True
    )
    opened.start()
    wait_until(lambda: service._priority is not None)
    if busy == "pause":
        service.set_paused(True)
    elif busy == "direct":
        service.set_live_busy(True)
    opened.join(10)
    assert len(result[0].positions) == 13
    if busy:  # rien d'autre n'a démarré
        assert engines[0].calls == 13
    progress = [v for v in publish.values("analysis") if v["game_id"] == "g4"]
    assert progress[-1] == {"site": "lichess", "game_id": "g4", "done": 13, "total": 13}
    assert 1 < progress[0]["done"] <= 13
    assert publish.values("summary")[0]["game_id"] == "g4"


def test_games_arriving_during_the_search_are_not_missed(
    db_path: Path, make_game: GameFactory, service_factory: Callable[..., Any]
) -> None:
    """Partie reçue pendant que l'arrière-plan constate qu'il n'a plus rien : analysée quand même
    (`wake` était écrasé, elle attendait la mise à jour suivante)."""
    service, _ = service_factory()
    service.start()
    wait_until(lambda: analysed(db_path) == 4)
    wait_until(lambda: service._idle)
    original = service._db.unanalysed_games
    late = [make_game(game_id="g9", date=day(9), pgn=SHUFFLE)]

    def search(limit: int | None = None) -> Any:
        found = original(limit)
        if late:
            with GameDatabase(db_path) as db:
                db.add_game(late.pop())
            service.wake()
        return found

    service._db.unanalysed_games = search
    service.wake()
    wait_until(lambda: analysed(db_path) == 5, timeout=3)
