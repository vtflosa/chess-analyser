"""Tests de l'analyse en direct (temps limité, publication par profondeur), avec un faux moteur."""

import itertools
import threading
import time
from typing import Any

import chess
import chess.engine
import pytest
from conftest import FakeLiveEngine

from chess_analyzer.analysis.engine import find_stockfish
from chess_analyzer.analysis.live import LiveAnalyzer, LiveUpdate, hash_choices
from chess_analyzer.config.settings import LiveSettings

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
MATED = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"


class Recorder:
    def __init__(self) -> None:
        self.updates: list[LiveUpdate] = []
        self.busy: list[bool] = []
        self.errors: list[str] = []
        self.lock = threading.Lock()
        self.final = threading.Event()

    def update(self, update: LiveUpdate) -> None:
        with self.lock:
            self.updates.append(update)
        if update.done:
            self.final.set()

    def on_busy(self, busy: bool) -> None:
        self.busy.append(busy)


def make(
    engine: FakeLiveEngine, settings: LiveSettings | None = None
) -> tuple[LiveAnalyzer, Recorder]:
    rec = Recorder()
    analyzer = LiveAnalyzer(
        settings or LiveSettings(time_s=8, lines=2, threads=2, hash_mb=32),
        lambda s: engine,
        on_update=rec.update,
        on_busy=rec.on_busy,
        on_error=rec.errors.append,
        min_interval_s=0,
    )
    return analyzer, rec


def wait_until(predicate: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "délai dépassé"
        time.sleep(0.01)


def test_publishes_each_complete_depth() -> None:
    """Une publication par profondeur complète, la recommandation qui évolue, puis le final."""
    engine = FakeLiveEngine(depths=5)
    analyzer, rec = make(engine)
    analyzer.request(chess.STARTING_FEN)
    assert rec.final.wait(5)
    analyzer.shutdown()
    depths = [u.analysis.depth for u in rec.updates]
    assert depths == [1, 2, 3, 4, 5, 5]  # 5 profondeurs + le résultat final
    assert [u.done for u in rec.updates] == [False] * 5 + [True]
    assert all(len(u.analysis.lines) == 2 for u in rec.updates)
    assert rec.updates[0].analysis.best_move != rec.updates[2].analysis.best_move  # a changé
    assert rec.updates[-1].nps == 1_000_000
    assert engine.calls == [(chess.STARTING_FEN, 8, 2)]  # limite de temps, pas de profondeur
    assert rec.busy == [True, False]
    assert engine.closed


def test_lines_are_capped_by_legal_moves() -> None:
    """3 lignes demandées, mais une position à un seul coup légal : une seule ligne."""
    engine = FakeLiveEngine(depths=2)
    analyzer, rec = make(engine, LiveSettings(time_s=4, lines=3, threads=1, hash_mb=16))
    one_move = "k7/8/8/8/8/8/1q6/K7 w - - 0 1"  # roi a1 en échec : seul coup Kxb2
    analyzer.request(one_move)
    assert rec.final.wait(5)
    analyzer.shutdown()
    assert engine.calls[0][2] == 1
    assert len(rec.updates[-1].analysis.lines) == 1


def test_new_position_stops_the_search() -> None:
    """Une nouvelle position arrête la recherche en cours, qui ne publie pas de final."""
    engine = FakeLiveEngine(depths=50, delay=0.05)
    analyzer, rec = make(engine)
    analyzer.request(chess.STARTING_FEN)
    wait_until(lambda: rec.updates)
    analyzer.request(AFTER_E4)
    wait_until(lambda: any(u.fen == AFTER_E4 for u in rec.updates))
    analyzer.shutdown()
    assert not any(u.done for u in rec.updates if u.fen == chess.STARTING_FEN)
    assert [c[0] for c in engine.calls] == [chess.STARTING_FEN, AFTER_E4]


def test_stop_keeps_the_engine_idle() -> None:
    """`stop` (retour à la liste) arrête la recherche ; le thread attend la suivante."""
    engine = FakeLiveEngine(depths=50, delay=0.05)
    analyzer, rec = make(engine)
    analyzer.request(chess.STARTING_FEN)
    wait_until(lambda: rec.updates)
    analyzer.stop()
    wait_until(lambda: rec.busy[-1] is False)
    analyzer.shutdown()
    assert len(engine.calls) == 1


def test_new_settings_restart_the_position() -> None:
    """Nouveaux réglages : moteur reconfiguré (cœurs, mémoire) et position relancée."""
    engine = FakeLiveEngine(depths=50, delay=0.05)
    analyzer, rec = make(engine)
    analyzer.request(chess.STARTING_FEN)
    wait_until(lambda: rec.updates)
    analyzer.update_settings(LiveSettings(time_s=4, lines=3, threads=6, hash_mb=256))
    wait_until(lambda: len(engine.calls) == 2)
    analyzer.shutdown()
    assert engine.configured == [{"Threads": 6, "Hash": 256}]
    assert engine.calls[1] == (chess.STARTING_FEN, 4, 3)


def test_finished_game_has_no_lines() -> None:
    """Position matée : résultat final immédiat, sans lancer de recherche."""
    engine = FakeLiveEngine()
    analyzer, rec = make(engine)
    analyzer.request(MATED)
    assert rec.final.wait(5)
    analyzer.shutdown()
    assert rec.updates[-1].analysis.lines == ()
    assert engine.calls == []


def test_engine_error_is_reported() -> None:
    """Stockfish introuvable : message d'erreur, et on réessaiera à la position suivante."""
    from chess_analyzer.analysis.engine import EngineNotFoundError

    def missing(settings: LiveSettings) -> FakeLiveEngine:
        raise EngineNotFoundError

    errors: list[str] = []
    analyzer = LiveAnalyzer(LiveSettings(), missing, on_error=errors.append)
    analyzer.request(chess.STARTING_FEN)
    wait_until(lambda: errors)
    analyzer.shutdown()
    assert "Stockfish introuvable" in errors[0]


def test_hash_choices_follow_ram() -> None:
    choices = hash_choices()
    assert choices[0] == 16 and all(b == 2 * a for a, b in itertools.pairwise(choices))


@pytest.mark.engine
@pytest.mark.skipif(find_stockfish() is None, reason="Stockfish introuvable")
def test_real_stockfish_goes_deeper() -> None:
    """Vrai Stockfish, 1 s : la profondeur augmente, deux lignes, résultat final."""
    from chess_analyzer.analysis.live import open_live_engine

    rec = Recorder()
    analyzer = LiveAnalyzer(
        LiveSettings(time_s=1, lines=2, threads=2, hash_mb=16),
        open_live_engine,
        on_update=rec.update,
    )
    started = time.monotonic()
    analyzer.request(AFTER_E4)
    assert rec.final.wait(10)
    elapsed = time.monotonic() - started
    analyzer.shutdown()
    depths = [u.analysis.depth for u in rec.updates]
    assert depths[-1] > depths[0] >= 1
    assert len(rec.updates[-1].analysis.lines) == 2
    assert elapsed < 3


# --- Recherche interrompue, réglages, moteur inactif ----------------------------------------


def test_stop_publishes_no_final_result() -> None:
    """Recherche coupée par `stop` : pas de résultat final (il serait gardé, trop peu profond)."""
    engine = FakeLiveEngine(depths=50, delay=0.05)
    analyzer, rec = make(engine)
    analyzer.request(chess.STARTING_FEN)
    wait_until(lambda: rec.updates)
    analyzer.stop()
    wait_until(lambda: rec.busy[-1] is False)
    analyzer.shutdown()
    assert not any(u.done for u in rec.updates)


def test_stop_before_the_search_begins() -> None:
    """`stop` pendant que le moteur prépare la recherche : elle continuait jusqu'au bout."""

    class SlowStart(FakeLiveEngine):
        def analysis(self, *args: Any, **kwargs: Any) -> Any:
            time.sleep(0.2)
            return super().analysis(*args, **kwargs)

    analyzer, rec = make(SlowStart(depths=50, delay=0.05))
    analyzer.request(chess.STARTING_FEN)
    time.sleep(0.05)
    analyzer.stop()
    wait_until(lambda: rec.busy == [True, False])
    analyzer.shutdown()
    assert len(rec.updates) <= 1


def test_update_carries_the_settings_of_its_search() -> None:
    engine = FakeLiveEngine(depths=3)
    analyzer, rec = make(engine)
    analyzer.request(chess.STARTING_FEN)
    assert rec.final.wait(5)
    analyzer.update_settings(LiveSettings(time_s=12, lines=3, threads=1, hash_mb=16))
    analyzer.shutdown()
    assert rec.updates[-1].settings.time_s == 8


def test_idle_engine_is_closed_then_restarted() -> None:
    engines: list[FakeLiveEngine] = []
    rec = Recorder()

    def factory(settings: LiveSettings) -> FakeLiveEngine:
        engines.append(FakeLiveEngine(depths=2))
        return engines[-1]

    analyzer = LiveAnalyzer(
        LiveSettings(8, 1, 1, 16), factory, on_update=rec.update, min_interval_s=0, idle_s=0.1
    )
    analyzer.request(chess.STARTING_FEN)
    assert rec.final.wait(5)
    wait_until(lambda: engines[0].closed)
    rec.final.clear()
    analyzer.request(AFTER_E4)
    assert rec.final.wait(5)
    analyzer.shutdown()
    assert len(engines) == 2


def test_no_request_is_lost_when_the_wait_expires() -> None:
    """Position demandée juste quand l'attente expire : analysée, jamais perdue."""
    rec = Recorder()
    analyzer = LiveAnalyzer(
        LiveSettings(8, 1, 1, 16),
        lambda s: FakeLiveEngine(depths=1),
        on_update=rec.update,
        min_interval_s=0,
        idle_s=0.002,
    )
    for _ in range(400):
        rec.final.clear()
        analyzer.request(chess.STARTING_FEN)
        assert rec.final.wait(5)
        time.sleep(0.0018)
    analyzer.shutdown()


class CrashedSearch:
    """Recherche d'un Stockfish arrêté en cours de route : même `stop` échoue (python-chess)."""

    def __iter__(self) -> Any:
        raise chess.engine.EngineTerminatedError("engine process died unexpectedly")

    def stop(self) -> None:
        raise chess.engine.EngineTerminatedError("engine event loop dead")


def test_engine_crash_does_not_kill_the_live_analysis() -> None:
    """Stockfish arrêté (manque de mémoire…) : erreur affichée, et la position suivante est
    analysée avec un nouveau moteur. Avant, plus rien jusqu'au redémarrage."""

    class Crashed(FakeLiveEngine):
        def analysis(self, *args: Any, **kwargs: Any) -> Any:
            return CrashedSearch()

    rec = Recorder()
    engines = iter([Crashed(), FakeLiveEngine(depths=2)])
    analyzer = LiveAnalyzer(
        LiveSettings(time_s=8, lines=2, threads=2, hash_mb=32),
        lambda settings: next(engines),
        on_update=rec.update,
        on_busy=rec.on_busy,
        on_error=rec.errors.append,
    )
    analyzer.request(chess.STARTING_FEN)
    wait_until(lambda: rec.errors)
    assert "arrêté" in rec.errors[0]
    analyzer.request(AFTER_E4)
    assert rec.final.wait(5)
    analyzer.shutdown()


def test_unexpected_error_does_not_kill_the_live_analysis() -> None:
    """Toute autre erreur est affichée sans arrêter le thread."""
    engine = FakeLiveEngine(depths=2)
    analyzer, rec = make(engine)
    failures = iter([True])

    def configure_fails(*args: Any, **kwargs: Any) -> Any:
        if next(failures, False):
            raise RuntimeError("inattendu")
        return FakeLiveEngine.analysis(engine, *args, **kwargs)

    engine.analysis = configure_fails  # type: ignore[method-assign]
    analyzer.request(chess.STARTING_FEN)
    wait_until(lambda: rec.errors)
    analyzer.request(AFTER_E4)
    assert rec.final.wait(5)
    analyzer.shutdown()


def test_request_while_the_engine_has_crashed() -> None:
    """Demander une autre position quand Stockfish vient de s'arrêter n'échoue pas."""
    analyzer, _ = make(FakeLiveEngine())
    analyzer._search = CrashedSearch()  # type: ignore[assignment]
    analyzer.request(AFTER_E4)
    analyzer.stop()
    analyzer.shutdown()
