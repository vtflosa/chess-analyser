"""Tests du pilotage de Stockfish.

Les tests marqués `engine` lancent le vrai Stockfish à faible profondeur ; ils sont
ignorés s'il est introuvable (`pytest -m "not engine"` pour les exclure).
"""

import os
import stat
import threading
from collections.abc import Iterator
from pathlib import Path

import chess
import pytest

from chess_analyzer.analysis import engine as eng
from chess_analyzer.analysis.engine import (
    EngineError,
    EngineNotFoundError,
    StockfishEngine,
    find_stockfish,
    open_engine,
)
from chess_analyzer.models import EngineLine, PositionAnalysis, Score

MATE_IN_ONE = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
MATED = "r1bqkb1r/pppp1Qpp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 0 4"
STALEMATE = "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1"
ONE_LEGAL_MOVE = "7k/8/8/8/8/8/6R1/K7 b - - 0 1"  # seul coup : Kh7


def executable(path: Path) -> Path:
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# --- Modèles ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("score", "text"),
    [
        (Score(cp=35), "+0.35"),
        (Score(cp=-120), "-1.20"),
        (Score(cp=0), "+0.00"),
        (Score(mate=3), "#3"),
        (Score(mate=-2), "#-2"),
    ],
)
def test_score_text(score: Score, text: str) -> None:
    """`to_text` donne la notation habituelle, du point de vue des blancs."""
    assert score.to_text() == text


@pytest.mark.parametrize("kwargs", [{}, {"cp": 10, "mate": 2}, {"mate": 0}])
def test_invalid_score(kwargs: dict[str, int]) -> None:
    """Un score a soit `cp`, soit `mate` (non nul)."""
    with pytest.raises(ValueError, match="Score"):
        Score(**kwargs)


def test_position_analysis_helpers() -> None:
    """`best_move` et `score` viennent de la première ligne, `None` si partie finie."""
    line = EngineLine(rank=1, score=Score(cp=20), pv=("e2e4", "e7e5"), depth=10)
    analysis = PositionAnalysis(chess.STARTING_FEN, 10, "Stockfish", (line,))
    assert analysis.best_move == "e2e4"
    assert analysis.score == Score(cp=20)
    finished = PositionAnalysis(MATED, 0, "Stockfish", ())
    assert finished.best_move is None
    assert finished.score is None


def test_engine_line_requires_pv() -> None:
    """Une ligne sans coup n'a pas de sens."""
    with pytest.raises(ValueError, match="pv"):
        EngineLine(rank=1, score=Score(cp=0), pv=(), depth=1)


# --- Recherche du moteur ----------------------------------------------------------------


@pytest.fixture
def no_stockfish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Environnement sans aucun Stockfish."""
    monkeypatch.delenv("STOCKFISH_PATH", raising=False)
    monkeypatch.setattr(eng, "installed_stockfish", lambda: None)
    monkeypatch.setattr(eng.shutil, "which", lambda _: None)
    monkeypatch.setattr(eng, "DEBIAN_STOCKFISH", tmp_path / "absent")


@pytest.mark.usefixtures("no_stockfish")
def test_find_nothing() -> None:
    """Sans aucun moteur : `None`, et `open_engine` explique comment l'installer."""
    assert find_stockfish() is None
    with pytest.raises(EngineNotFoundError, match="stockfish_install"):
        open_engine()


@pytest.mark.usefixtures("no_stockfish")
def test_find_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Ordre : paramètres > STOCKFISH_PATH > installation gérée > PATH > /usr/games."""
    debian = executable(tmp_path / "debian")
    on_path = executable(tmp_path / "on_path")
    managed = executable(tmp_path / "managed")
    env = executable(tmp_path / "env")
    configured = executable(tmp_path / "configured")

    monkeypatch.setattr(eng, "DEBIAN_STOCKFISH", debian)
    assert find_stockfish() == debian
    monkeypatch.setattr(eng.shutil, "which", lambda _: str(on_path))
    assert find_stockfish() == on_path
    monkeypatch.setattr(eng, "installed_stockfish", lambda: managed)
    assert find_stockfish() == managed
    monkeypatch.setenv("STOCKFISH_PATH", str(env))
    assert find_stockfish() == env
    assert find_stockfish(configured) == configured


@pytest.mark.usefixtures("no_stockfish")
def test_find_skips_missing_or_not_executable(tmp_path: Path) -> None:
    """Un chemin configuré absent ou non exécutable est ignoré."""
    not_exec = tmp_path / "texte"
    not_exec.write_text("rien")
    assert find_stockfish(tmp_path / "absent") is None
    assert find_stockfish(not_exec) is None


def test_start_failure(tmp_path: Path) -> None:
    """Un exécutable qui n'est pas un moteur UCI donne une `EngineError` lisible."""
    fake = tmp_path / "faux"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    with pytest.raises(EngineError, match="démarrer"):
        StockfishEngine(fake)


def test_engine_command_lowers_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stockfish est lancé par `nice` (priorité basse), ou tel quel si `nice` manque."""
    monkeypatch.setattr(eng.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert eng.engine_command("/sf") == ["/usr/bin/nice", "-n", "10", "/sf"]
    monkeypatch.setattr(eng.shutil, "which", lambda name: None)
    assert eng.engine_command(Path("/sf")) == ["/sf"]


# --- Vrai Stockfish ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine() -> Iterator[StockfishEngine]:
    """Stockfish réel, partagé par les tests du module ; ignoré s'il est introuvable."""
    path = find_stockfish()
    if path is None:
        pytest.skip("Stockfish introuvable")
    with StockfishEngine(path, threads=2, hash_mb=32) as sf:
        yield sf


@pytest.mark.engine
@pytest.mark.skipif(not Path("/proc/self/task").is_dir(), reason="threads lus dans /proc")
def test_engine_threads_run_at_low_priority() -> None:
    """Tous les threads de Stockfish sont en priorité basse, même ceux créés après un
    changement de `Threads` : à priorité égale, l'interface attendait le processeur."""
    path = find_stockfish()
    if path is None:
        pytest.skip("Stockfish introuvable")
    expected = min(19, os.getpriority(os.PRIO_PROCESS, 0) + eng.ENGINE_NICENESS)
    with StockfishEngine(path, threads=2, hash_mb=16) as sf:
        sf.configure({"Threads": 3})
        sf.analyse(chess.STARTING_FEN, depth=8)  # les threads de recherche existent
        tasks = Path(f"/proc/{sf._engine.transport.get_pid()}/task")
        nice = {int(t.name): os.getpriority(os.PRIO_PROCESS, int(t.name)) for t in tasks.iterdir()}
    assert len(nice) >= 3
    assert set(nice.values()) == {expected}


@pytest.mark.engine
def test_engine_name(engine: StockfishEngine) -> None:
    """Le moteur s'annonce comme Stockfish."""
    assert engine.name.startswith("Stockfish")


@pytest.mark.engine
def test_starting_position(engine: StockfishEngine) -> None:
    """Position initiale : 2 lignes légales par défaut (2 flèches), triées, score raisonnable."""
    analysis = engine.analyse(chess.STARTING_FEN, depth=10)
    assert [line.rank for line in analysis.lines] == [1, 2]
    assert analysis.depth >= 10
    assert analysis.engine_name == engine.name
    board = chess.Board()
    for line in analysis.lines:
        assert chess.Move.from_uci(line.pv[0]) in board.legal_moves
    assert analysis.score is not None and analysis.score.cp is not None
    assert -100 < analysis.score.cp < 100
    assert len({line.pv[0] for line in analysis.lines}) == 2
    assert len(engine.analyse(chess.STARTING_FEN, depth=8, multipv=3).lines) == 3


@pytest.mark.engine
def test_mate_in_one(engine: StockfishEngine) -> None:
    """Mat en 1 pour les blancs : `mate == 1` et le bon coup."""
    analysis = engine.analyse(MATE_IN_ONE, depth=8)
    assert analysis.best_move == "h5f7"
    assert analysis.score == Score(mate=1)


@pytest.mark.engine
def test_score_is_from_white_point_of_view(engine: StockfishEngine) -> None:
    """Noirs au trait, blancs largement gagnants : score positif."""
    # Les blancs ont une dame de plus, les noirs sont au trait.
    fen = "4k3/8/8/8/8/8/8/3QK3 b - - 0 1"
    score = engine.analyse(fen, depth=8).score
    assert score is not None
    assert (score.cp is not None and score.cp > 500) or (score.mate or 0) > 0


@pytest.mark.engine
def test_multipv_limited_to_legal_moves(engine: StockfishEngine) -> None:
    """Avec un seul coup légal, une seule ligne."""
    analysis = engine.analyse(ONE_LEGAL_MOVE, depth=6)
    assert len(analysis.lines) == 1
    assert analysis.best_move == "h8h7"


@pytest.mark.engine
@pytest.mark.parametrize("fen", [MATED, STALEMATE])
def test_finished_game_has_no_lines(engine: StockfishEngine, fen: str) -> None:
    """Mat ou pat : pas de ligne, le moteur n'est pas sollicité."""
    analysis = engine.analyse(fen)
    assert analysis.lines == ()
    assert analysis.best_move is None


@pytest.mark.engine
def test_invalid_fen(engine: StockfishEngine) -> None:
    """FEN invalide ou position illégale : `ValueError` en français."""
    with pytest.raises(ValueError, match="FEN invalide"):
        engine.analyse("pas un fen")
    with pytest.raises(ValueError, match="illégale"):
        engine.analyse("8/8/8/8/8/8/8/8 w - - 0 1")  # aucun roi


@pytest.mark.engine
def test_time_limit(engine: StockfishEngine) -> None:
    """Une limite de temps seule suffit."""
    assert engine.analyse(chess.STARTING_FEN, time_s=0.1).lines


@pytest.mark.engine
def test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    """Le CLI affiche le moteur puis les lignes en SAN."""
    if find_stockfish() is None:
        pytest.skip("Stockfish introuvable")
    assert eng.main([MATE_IN_ONE, "--depth", "8", "--multipv", "2"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Stockfish")
    assert "#1" in out[1] and "Qxf7#" in out[1]
    assert len(out) == 3


def test_threads_default() -> None:
    """Par défaut, un cœur est laissé libre pour l'interface."""
    assert eng.default_threads() == max(1, (os.cpu_count() or 2) - 1)


# --- Pool de moteurs --------------------------------------------------------------------


def test_default_pool_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un moteur par cœur moins un, entre 1 et `MAX_POOL_SIZE`."""
    for cpus, expected in ((1, 1), (2, 1), (4, 3), (8, eng.MAX_POOL_SIZE), (64, eng.MAX_POOL_SIZE)):
        monkeypatch.setattr(eng.os, "cpu_count", lambda c=cpus: c)
        assert eng.default_pool_size() == min(expected, eng.MAX_POOL_SIZE)


def test_pool_start_failure_closes_started_engines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Si un moteur du pool ne démarre pas, les précédents sont arrêtés."""
    started: list[str] = []
    closed: list[str] = []
    lock = threading.Lock()  # les moteurs démarrent en parallèle

    class FakeEngine:
        def __init__(self, path: Path, threads: int, hash_mb: int) -> None:
            with lock:
                if len(started) == 2:
                    raise EngineError("plus de mémoire")
                started.append(f"moteur {len(started)}")
                self.label = started[-1]

        def close(self) -> None:
            closed.append(self.label)

    monkeypatch.setattr(eng, "find_stockfish", lambda configured=None: tmp_path / "sf")
    monkeypatch.setattr(eng, "StockfishEngine", FakeEngine)
    with pytest.raises(EngineError, match="mémoire"):
        eng.open_engines(4)
    assert sorted(closed) == ["moteur 0", "moteur 1"]


def test_pool_starts_in_parallel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Six moteurs démarrent en même temps : chacun attend les cinq autres pour continuer."""
    barrier = threading.Barrier(6, timeout=5)

    class FakeEngine:
        def __init__(self, path: Path, threads: int, hash_mb: int) -> None:
            barrier.wait()

    monkeypatch.setattr(eng, "find_stockfish", lambda configured=None: tmp_path / "sf")
    monkeypatch.setattr(eng, "StockfishEngine", FakeEngine)
    assert len(eng.open_engines(6).engines) == 6


@pytest.mark.usefixtures("no_stockfish")
def test_pool_without_stockfish() -> None:
    """Sans Stockfish, le pool lève `EngineNotFoundError`."""
    with pytest.raises(EngineNotFoundError):
        eng.open_engines(2)


@pytest.mark.engine
def test_chess960_positions(engine: StockfishEngine) -> None:
    """Chess960 : position de départ acceptée, roque donné « roi sur la tour ». Sans ça, aucune
    partie de Chess960 ne pouvait être analysée (« Position illégale »)."""
    start = chess.Board.from_chess960_pos(333).fen()
    assert engine.analyse(start, depth=4, chess960=True).lines
    with pytest.raises(ValueError, match="illégale"):
        engine.analyse(start, depth=4)
    castle = chess.Board("4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1", chess960=True)
    lines = engine.analyse(castle.fen(), depth=6, multipv=60, chess960=True).lines
    moves = {line.pv[0] for line in lines}
    assert {"e1h1", "e1a1"} <= moves and not {"e1g1", "e1c1"} <= moves
