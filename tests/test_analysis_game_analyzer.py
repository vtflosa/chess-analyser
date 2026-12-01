"""Tests de l'analyse d'une partie complète.

Un faux moteur scripté (`ScriptedEngine`) remplace Stockfish : il renvoie, pour chaque
position, le score et le meilleur coup prévus par le test. Les tests marqués `engine`
utilisent le vrai Stockfish.
"""

from collections.abc import Iterator
from pathlib import Path

import chess
import pytest
from conftest import GameFactory

from chess_analyzer.analysis.engine import StockfishEngine, find_stockfish
from chess_analyzer.analysis.game_analyzer import (
    AnalysisCancelled,
    GameAnalyzer,
    format_report,
    main,
    read_pgn,
)
from chess_analyzer.models import EngineLine, MissKind, MoveCategory, PositionAnalysis, Score

SCHOLAR = '[White "Blanc"]\n[Black "Noir"]\n[Result "1-0"]\n\n1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'
FIXTURE = Path(__file__).parent / "fixtures" / "lichess" / "games.ndjson"


class ScriptedEngine:
    """Faux moteur : score et meilleur coup fixés par position (FEN), sinon 0 et 1er coup légal."""

    name = "Moteur scripté"

    def __init__(self, script: dict[str, tuple[Score, str]] | None = None) -> None:
        self.script = script or {}
        self.calls: list[tuple[str, int | None, int]] = []

    def analyse(
        self,
        fen: str,
        depth: int | None = None,
        time_s: float | None = None,
        multipv: int = 2,
        chess960: bool = False,
    ) -> PositionAnalysis:
        self.calls.append((fen, depth, multipv))
        board = chess.Board(fen)
        if board.is_game_over():
            return PositionAnalysis(fen, 0, self.name, ())
        score, best = self.script.get(fen, (Score(cp=0), next(iter(board.legal_moves)).uci()))
        line = EngineLine(rank=1, score=score, pv=(best,), depth=depth or 0)
        return PositionAnalysis(fen, depth or 0, self.name, (line,))


def scholar_script(blunder: bool = True) -> dict[str, tuple[Score, str]]:
    """Script réaliste du coup du berger : les coups joués sont les meilleurs, sauf 3... Nf6."""
    game = read_pgn(SCHOLAR)
    board = game.board()
    script = {}
    for move in game.mainline_moves():
        script[board.fen()] = (Score(cp=30), move.uci())
        board.push(move)
    # Avant 3... Nf6 : la meilleure défense est 3... g6 ; après Nf6, mat en 1 pour les blancs.
    before_nf6 = "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3"
    script[before_nf6] = (Score(cp=30), "g7g6")
    after_nf6 = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
    script[after_nf6] = (Score(mate=1), "h5f7")
    return script


def test_scholars_mate_report() -> None:
    """Coup du berger : 7 coups, 3... Nf6 est une gaffe, Qxf7# termine la partie."""
    engine = ScriptedEngine(scholar_script())
    report = GameAnalyzer(engine).analyse_pgn(SCHOLAR, depth=10)

    assert [m.san for m in report.moves] == ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"]
    assert [m.ply for m in report.moves] == list(range(1, 8))
    nf6, mate = report.moves[5], report.moves[6]
    assert nf6.category is MoveCategory.BLUNDER
    assert nf6.best_move == "g7g6"
    assert mate.eval_after is None and mate.win_after == 100
    assert report.black.count(MoveCategory.BLUNDER) == 1
    assert report.white.count(MoveCategory.BLUNDER) == 0
    assert report.white.accuracy is not None and report.black.accuracy is not None
    assert report.white.accuracy > report.black.accuracy
    assert (report.engine_name, report.depth) == ("Moteur scripté", 10)


def test_each_position_is_analysed_once() -> None:
    """n demi-coups → n + 1 analyses, à la profondeur demandée, MultiPV 2."""
    engine = ScriptedEngine(scholar_script())
    GameAnalyzer(engine).analyse_pgn(SCHOLAR, depth=7)
    assert len(engine.calls) == 8
    assert len({fen for fen, _, _ in engine.calls}) == 8
    assert {(depth, multipv) for _, depth, multipv in engine.calls} == {(7, 2)}


def test_consecutive_evals_are_consistent() -> None:
    """L'éval après un coup est l'éval avant le coup suivant (même analyse)."""
    report = GameAnalyzer(ScriptedEngine(scholar_script())).analyse_pgn(SCHOLAR)
    for prev, nxt in zip(report.moves, report.moves[1:], strict=False):
        assert prev.eval_after == nxt.eval_before


def test_progress_and_cancel() -> None:
    """La progression est signalée par position ; l'arrêt lève `AnalysisCancelled`."""
    progress: list[tuple[int, int]] = []
    GameAnalyzer(ScriptedEngine()).analyse_pgn(
        SCHOLAR, on_progress=lambda d, t: progress.append((d, t))
    )
    assert progress == [(i, 8) for i in range(1, 9)]

    engine = ScriptedEngine()
    with pytest.raises(AnalysisCancelled):
        GameAnalyzer(engine).analyse_pgn(SCHOLAR, should_stop=lambda: len(engine.calls) >= 3)
    assert len(engine.calls) == 3


def test_analyse_game_uses_stored_pgn(make_game: GameFactory) -> None:
    """`analyse_game` analyse le PGN d'une partie stockée."""
    report = GameAnalyzer(ScriptedEngine()).analyse_game(make_game(pgn=SCHOLAR))
    assert len(report.moves) == 7


def test_custom_start_position() -> None:
    """Une partie depuis une position (balises SetUp/FEN) part de cette position."""
    fen = "7k/8/5K2/8/8/8/8/6Q1 w - - 0 1"
    pgn = f'[SetUp "1"]\n[FEN "{fen}"]\n[Result "1-0"]\n\n1. Qg7# 1-0\n'
    engine = ScriptedEngine({fen: (Score(mate=1), "g1g7")})
    report = GameAnalyzer(engine).analyse_pgn(pgn)
    assert report.moves[0].fen_before == fen
    assert report.moves[0].category is MoveCategory.BEST


def test_plies_count_from_the_custom_start_position() -> None:
    """Partie depuis une position avec les noirs au trait au coup 30 : le 1er coup joué est
    le demi-coup 1 (index des positions et de l'interface), numéroté « 30... »."""
    fen = "3r3k/4P3/8/8/8/8/8/K7 b - - 0 30"
    pgn = f'[SetUp "1"]\n[FEN "{fen}"]\n[Result "*"]\n\n30... Kh7 31. exd8=Q *\n'
    analysis = GameAnalyzer(ScriptedEngine()).analyse_pgn_detailed(pgn)
    moves = analysis.report.moves
    assert [m.ply for m in moves] == [1, 2]
    assert [(m.move_number, m.is_white) for m in moves] == [(30, False), (31, True)]
    assert len(analysis.positions) == 3


def test_game_without_moves() -> None:
    """Une partie sans coup donne un rapport vide (une seule position analysée)."""
    engine = ScriptedEngine()
    report = GameAnalyzer(engine).analyse_pgn('[Result "*"]\n\n*\n')
    assert report.moves == ()
    assert report.white.accuracy is None
    assert len(engine.calls) == 1


@pytest.mark.parametrize(
    ("pgn", "message"),
    [("", "vide"), ('[Result "*"]\n\n1. e4 e4 *\n', "illisible")],
)
def test_invalid_pgn(pgn: str, message: str) -> None:
    """PGN vide ou coup illégal : `ValueError` explicite."""
    with pytest.raises(ValueError, match=message):
        GameAnalyzer(ScriptedEngine()).analyse_pgn(pgn)


def test_lichess_pgn_with_comments_and_clocks() -> None:
    """Un vrai PGN Lichess (pendules, évaluations en commentaires) est lu sans erreur."""
    import json

    data = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[1])  # aiDraw01
    report = GameAnalyzer(ScriptedEngine()).analyse_pgn(data["pgn"])
    assert [m.san for m in report.moves] == ["e4", "e5", "Nf3"]


def test_format_report() -> None:
    """Le rapport texte contient les joueurs, les coups annotés et le bilan."""
    report = GameAnalyzer(ScriptedEngine(scholar_script())).analyse_pgn(SCHOLAR)
    text = format_report(report, dict(read_pgn(SCHOLAR).headers))
    assert text.splitlines()[0].startswith("Blanc - Noir  1-0")
    assert "3... Nf6??" in text
    assert "Gaffe (meilleur : g6)" in text
    assert "Noirs : précision" in text


# --- Vrai Stockfish ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def stockfish() -> Iterator[StockfishEngine]:
    """Vrai Stockfish à 1 thread, partagé par les tests du module."""
    path = find_stockfish()
    if path is None:
        pytest.skip("Stockfish introuvable")
    with StockfishEngine(path, threads=1, hash_mb=32) as engine:
        yield engine


@pytest.mark.engine
def test_scholars_mate_with_stockfish(stockfish: StockfishEngine) -> None:
    """Avec Stockfish : 3... Nf6 est une gaffe et 4. Qxf7# le meilleur coup."""
    report = GameAnalyzer(stockfish).analyse_pgn(SCHOLAR, depth=10)
    assert report.moves[5].category is MoveCategory.BLUNDER
    assert report.moves[6].category is MoveCategory.BEST
    assert report.engine_name.startswith("Stockfish")


@pytest.mark.engine
def test_cli_with_pgn_file(
    stockfish: StockfishEngine,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Le CLI analyse un fichier PGN et affiche le rapport."""
    pgn = tmp_path / "berger.pgn"
    pgn.write_text(SCHOLAR, encoding="utf-8")
    assert main(["--pgn", str(pgn), "--depth", "8"]) == 0
    out = capsys.readouterr().out
    assert "Nf6??" in out
    assert "Blancs : précision" in out


def test_cli_game_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Partie absente de la base : code 1 et message."""
    assert main(["--db", str(tmp_path / "vide.sqlite"), "--last", "personne"]) == 1
    assert "introuvable" in capsys.readouterr().err


# --- Plusieurs moteurs en parallèle -----------------------------------------------------


def test_parallel_gives_same_report() -> None:
    """Avec 3 moteurs, le rapport est identique à celui d'un seul moteur."""
    script = scholar_script()
    single = GameAnalyzer(ScriptedEngine(script)).analyse_pgn(SCHOLAR)
    engines = [ScriptedEngine(script) for _ in range(3)]
    parallel = GameAnalyzer(engines).analyse_pgn(SCHOLAR)
    assert parallel == single
    # Chaque position n'est analysée qu'une fois, toutes moteurs confondus.
    assert sum(len(e.calls) for e in engines) == 8


def test_parallel_engines_are_not_shared() -> None:
    """Un moteur n'est jamais utilisé par deux threads en même temps."""
    import threading
    import time

    class SlowEngine(ScriptedEngine):
        def __init__(self) -> None:
            super().__init__()
            self.busy = threading.Lock()
            self.overlap = False

        def analyse(
            self,
            fen: str,
            depth: int | None = None,
            time_s: float | None = None,
            multipv: int = 2,
            chess960: bool = False,
        ) -> PositionAnalysis:
            if not self.busy.acquire(blocking=False):
                self.overlap = True
                self.busy.acquire()
            try:
                time.sleep(0.005)
                return super().analyse(fen, depth, time_s, multipv)
            finally:
                self.busy.release()

    engines = [SlowEngine() for _ in range(2)]
    GameAnalyzer(engines).analyse_pgn(SCHOLAR)
    assert not any(e.overlap for e in engines)
    assert all(e.calls for e in engines)  # le travail est bien réparti


def test_parallel_progress_and_cancel() -> None:
    """En parallèle : progression complète et ordonnée, arrêt possible."""
    progress: list[int] = []
    GameAnalyzer([ScriptedEngine(), ScriptedEngine()]).analyse_pgn(
        SCHOLAR, on_progress=lambda done, total: progress.append(done)
    )
    assert progress == list(range(1, 9))

    engines = [ScriptedEngine(), ScriptedEngine()]
    with pytest.raises(AnalysisCancelled):
        GameAnalyzer(engines).analyse_pgn(
            SCHOLAR, should_stop=lambda: sum(len(e.calls) for e in engines) >= 3
        )
    assert sum(len(e.calls) for e in engines) < 8


def test_parallel_engine_error_is_propagated() -> None:
    """Une erreur d'un moteur arrête l'analyse et remonte telle quelle."""

    class BrokenEngine(ScriptedEngine):
        def analyse(
            self,
            fen: str,
            depth: int | None = None,
            time_s: float | None = None,
            multipv: int = 2,
            chess960: bool = False,
        ) -> PositionAnalysis:
            raise RuntimeError("moteur planté")

    with pytest.raises(RuntimeError, match="planté"):
        GameAnalyzer([ScriptedEngine(), BrokenEngine()]).analyse_pgn(SCHOLAR)


def test_needs_an_engine() -> None:
    with pytest.raises(ValueError, match="moteur"):
        GameAnalyzer([])


@pytest.mark.engine
def test_engine_pool_with_stockfish() -> None:
    """Pool de 2 vrais moteurs : rapport complet, moteurs arrêtés à la sortie."""
    from chess_analyzer.analysis.engine import open_engines

    if find_stockfish() is None:
        pytest.skip("Stockfish introuvable")
    with open_engines(2) as engines:
        assert len(engines) == 2
        report = GameAnalyzer(engines).analyse_pgn(SCHOLAR, depth=8)
    assert report.moves[5].category is MoveCategory.BLUNDER
    assert all(e._engine.returncode.done() for e in engines)


# --- Analyse détaillée (positions pour les flèches) ------------------------------------


def test_detailed_analysis_keeps_positions() -> None:
    """`analyse_pgn_detailed` garde l'analyse de chaque position, alignée sur les coups."""
    analysis = GameAnalyzer(ScriptedEngine(scholar_script())).analyse_pgn_detailed(SCHOLAR)
    assert len(analysis.positions) == len(analysis.report.moves) + 1
    for i, move in enumerate(analysis.report.moves):
        assert analysis.positions[i].fen == move.fen_before
    assert analysis.positions[-1].lines == ()  # position matée


def test_previous_move_is_used_for_missed_opportunity() -> None:
    """Après la gaffe 3... Nf6, ne pas mater (4. Qd1) est une occasion manquée."""
    pgn = SCHOLAR.replace("4. Qxf7# 1-0", "4. Qd1 *").replace('"1-0"', '"*"')
    script = scholar_script()
    before_qd1 = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
    after_qd1 = "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNBQK1NR b KQkq - 5 4"
    script[before_qd1] = (Score(mate=1), "h5f7")
    script[after_qd1] = (Score(cp=-50), "f6e4")
    report = GameAnalyzer(ScriptedEngine(script)).analyse_pgn(pgn)
    assert report.moves[5].category is MoveCategory.BLUNDER  # 3... Nf6
    # Qxf7 prend un pion (gain < 2) : ce n'est pas une prise manquée, mais une occasion manquée.
    assert report.moves[6].missed is MissKind.OPPORTUNITY


CHESS960 = (
    '[Variant "Chess960"]\n[SetUp "1"]\n'
    '[FEN "nrqbkrbn/pppppppp/8/8/8/8/PPPPPPPP/NRQBKRBN w KQkq - 0 1"]\n\n'
    "1. f3 f6 2. Bf2 Bf7 3. O-O O-O *\n"
)


@pytest.mark.parametrize("engines", [1, 2])
def test_chess960_is_passed_to_the_engines(engines: int) -> None:
    """Une partie de Chess960 demande au moteur les règles du Chess960 ; pas les autres."""
    seen: list[bool] = []

    class Engine(ScriptedEngine):
        def analyse(
            self,
            fen: str,
            depth: int | None = None,
            time_s: float | None = None,
            multipv: int = 2,
            chess960: bool = False,
        ) -> PositionAnalysis:
            seen.append(chess960)
            board = chess.Board(fen, chess960=chess960)
            assert board.is_valid()
            move = next(iter(board.legal_moves)).uci()
            return PositionAnalysis(fen, 1, "x", (EngineLine(1, Score(cp=0), (move,), 1),))

    analyzer = GameAnalyzer([Engine() for _ in range(engines)])
    report = analyzer.analyse_pgn(CHESS960)
    assert [m.san for m in report.moves][-2:] == ["O-O", "O-O"]
    assert seen == [True] * 7
    seen.clear()
    analyzer.analyse_pgn("1. e4 e5 *")
    assert seen == [False] * 3


# Fou contre fou de même couleur : nulle pour python-chess, mais la partie continue (Chess.com).
DEAD_DRAW = (
    '[SetUp "1"]\n[FEN "8/8/4k3/8/3b4/8/4KB2/8 w - - 0 1"]\n\n1. Kd3 Kd5 2. Bg1 Bc5 1/2-1/2\n'
)


def test_game_that_goes_on_after_a_dead_draw() -> None:
    """Elle était impossible à analyser (« la position avant le coup doit avoir une analyse »)."""

    class Engine(ScriptedEngine):
        def analyse(
            self,
            fen: str,
            depth: int | None = None,
            time_s: float | None = None,
            multipv: int = 2,
            chess960: bool = False,
        ) -> PositionAnalysis:
            assert chess.Board(fen).is_game_over()
            return PositionAnalysis(fen, 0, "x", ())  # comme StockfishEngine

    analysis = GameAnalyzer(Engine()).analyse_pgn_detailed(DEAD_DRAW)
    assert [m.san for m in analysis.report.moves] == ["Kd3", "Kd5", "Bg1", "Bc5"]
    assert all(m.accuracy == 100 and m.best_move == m.uci for m in analysis.report.moves)
    assert analysis.positions[0].score == Score(cp=0)
    assert analysis.positions[-1].lines == ()  # vraie fin de la partie


def test_missing_analysis_is_still_an_error() -> None:
    """Une position jouable sans analyse (moteur défaillant) reste refusée."""

    class Engine(ScriptedEngine):
        def analyse(
            self,
            fen: str,
            depth: int | None = None,
            time_s: float | None = None,
            multipv: int = 2,
            chess960: bool = False,
        ) -> PositionAnalysis:
            return PositionAnalysis(fen, 0, "x", ())

    with pytest.raises(ValueError, match="analyse"):
        GameAnalyzer(Engine()).analyse_pgn("1. e4 e5 *")
