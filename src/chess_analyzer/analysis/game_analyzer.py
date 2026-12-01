"""Analyse d'une partie complète : `Game` (PGN) → `GameReport`.

Chaque position de la partie est analysée **une seule fois** : l'analyse de la position i
sert d'« après » au coup i - 1 et d'« avant » au coup i (comme Lichess). Une partie de
n demi-coups demande donc n + 1 analyses, et les évaluations restent cohérentes d'un
coup à l'autre.

Analyse progressive : `QUICK_DEPTH` pour la passe rapide sur toute la partie (graphique,
compteurs), puis l'UI approfondit la position affichée directement avec le moteur.

Réglages (mesurés sur i7-6700, Stockfish 19, référence profondeur 24) :

- profondeur 14 : même catégorie et mêmes 2 meilleurs coups que la référence dans 5 cas
  sur 7, contre 3 sur 7 à profondeur 12, pour 0,3 s par position. Au-delà, le gain est
  marginal ; la profondeur 30 demande 36 à 450 s pour **une** position ;
- MultiPV 2 (deux flèches) : 0,14 s par position à profondeur 14, contre 0,30 s en MultiPV 3 ;
- à profondeur fixe, plusieurs threads dans un même Stockfish ralentissent (la recherche
  parallèle explore beaucoup plus de nœuds) : on lance plutôt **plusieurs moteurs à
  1 thread** qui se partagent les positions (`open_engines`) : 1 moteur 11,4 s par
  partie de 72 demi-coups, 6 moteurs 3,2 s.

Test manuel :

    python -m chess_analyzer.analysis.game_analyzer --last <pseudo> [--depth 12]
    python -m chess_analyzer.analysis.game_analyzer --pgn partie.pgn
"""

import argparse
import io
import queue
import sys
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Protocol

import chess
import chess.pgn

from chess_analyzer.analysis.book import load_book
from chess_analyzer.analysis.classify import build_report, evaluate_move, mark_book_moves
from chess_analyzer.analysis.stockfish_install import STOCKFISH_VERSION
from chess_analyzer.models import (
    FAULT_CATEGORIES,
    EngineLine,
    Game,
    GameAnalysis,
    GameReport,
    MoveCategory,
    MoveEval,
    PositionAnalysis,
    Score,
)

QUICK_DEPTH = 14
QUICK_THREADS = 1
DEEP_DEPTH = 20
MULTIPV = 2

# À augmenter si la façon d'analyser ou de garder les positions change : les analyses gardées
# en base sont alors refaites. Changer de Stockfish ou de profondeur suffit aussi (voir
# `analysis_format`) ; changer les règles de classement, non : le rapport est reconstruit.
ANALYSIS_FORMAT = 1

# (positions analysées, nombre total de positions)
ProgressCallback = Callable[[int, int], None]
StopCallback = Callable[[], bool]


class PositionAnalyser(Protocol):
    """Ce dont l'analyseur a besoin d'un moteur (`StockfishEngine` en pratique)."""

    @property
    def name(self) -> str: ...

    def analyse(
        self,
        fen: str,
        depth: int | None = None,
        time_s: float | None = None,
        multipv: int = MULTIPV,
        chess960: bool = False,
    ) -> PositionAnalysis: ...


class AnalysisCancelled(Exception):
    """L'analyse a été interrompue à la demande de l'utilisateur."""


def read_pgn(pgn: str) -> chess.pgn.Game:
    """Lit le PGN d'une partie ; `ValueError` s'il est vide ou contient un coup illégal."""
    game = chess.pgn.read_game(io.StringIO(pgn))
    if game is None:
        raise ValueError("PGN vide : aucune partie trouvée")
    if game.errors:
        raise ValueError(f"PGN illisible : {game.errors[0]}")
    return game


def pgn_elos(game: chess.pgn.Game) -> tuple[int | None, int | None]:
    """Elo des blancs et des noirs d'après les balises du PGN (`None` si absent ou « ? »)."""

    def elo(tag: str) -> int | None:
        value = game.headers.get(tag, "")
        return int(value) if value.isdigit() and int(value) > 0 else None

    return elo("WhiteElo"), elo("BlackElo")


def analysis_format(depth: int = QUICK_DEPTH, multipv: int = MULTIPV) -> str:
    """Étiquette d'une analyse gardée en base : elle n'est relue que sous la même étiquette."""
    return f"{ANALYSIS_FORMAT}-sf{STOCKFISH_VERSION}-d{depth}-l{multipv}"


def _boards(parsed: chess.pgn.Game) -> tuple[list[chess.Move], list[chess.Board]]:
    """Coups de la partie et ses positions (avant chaque coup, puis la position finale)."""
    board = parsed.board()
    moves = list(parsed.mainline_moves())
    boards = [board.copy(stack=False)]
    for move in moves:
        board.push(move)
        boards.append(board.copy(stack=False))
    return moves, boards


def _continued(
    position: PositionAnalysis, board: chess.Board, move: chess.Move
) -> PositionAnalysis:
    """Analyse d'une position d'où la partie a continué avec `move`.

    Les sites n'arrêtent pas toujours la partie là où python-chess la dit nulle (fou contre fou
    de même couleur chez Chess.com, 75 coups) : le moteur n'y donne rien, et toute la partie
    était impossible à analyser. La position vaut 0,00 et le coup joué est le meilleur.
    """
    if position.lines or not board.is_game_over(claim_draw=False):
        return position
    line = EngineLine(1, Score(cp=0), (move.uci(),), 0)
    return replace(position, lines=(line,))


def build_analysis(
    pgn: str,
    positions: Sequence[PositionAnalysis],
    depth: int = QUICK_DEPTH,
    *,
    elos: tuple[int | None, int | None] | None = None,
) -> GameAnalysis:
    """Rapport d'une partie d'après ses positions déjà analysées, sans Stockfish (≈ 16 ms).

    `ValueError` si les positions ne sont pas celles de ce PGN (partie modifiée depuis).
    """
    parsed = read_pgn(pgn)
    moves, boards = _boards(parsed)
    if [b.fen() for b in boards] != [p.fen for p in positions]:
        raise ValueError("Ces positions ne sont pas celles de la partie")
    white_elo, black_elo = elos if elos is not None else pgn_elos(parsed)
    positions = [
        *(_continued(p, b, m) for p, b, m in zip(positions, boards, moves, strict=False)),
        positions[-1],
    ]
    evals: list[MoveEval] = []
    for i, move in enumerate(moves):
        previous = evals[-1] if evals else None
        elo = white_elo if boards[i].turn == chess.WHITE else black_elo
        evals.append(
            evaluate_move(
                boards[i], move, positions[i], positions[i + 1], previous, ply=i + 1, elo=elo
            )
        )
    evals = mark_book_moves(evals, load_book().book_plies(boards[0], moves))
    report = build_report(evals, positions[0].engine_name, depth)
    return GameAnalysis(report=report, positions=tuple(positions))


class GameAnalyzer:
    """Analyse des parties avec un ou plusieurs moteurs, position par position.

    Avec plusieurs moteurs, les positions sont réparties entre eux en parallèle ; chaque
    moteur n'est utilisé que par un seul thread à la fois.
    """

    def __init__(
        self,
        engines: PositionAnalyser | Sequence[PositionAnalyser],
        multipv: int = MULTIPV,
    ) -> None:
        self._engines = list(engines) if isinstance(engines, Sequence) else [engines]
        if not self._engines:
            raise ValueError("Il faut au moins un moteur")
        self._multipv = multipv

    def analyse_game(
        self,
        game: Game,
        depth: int = QUICK_DEPTH,
        *,
        on_progress: ProgressCallback | None = None,
        should_stop: StopCallback | None = None,
    ) -> GameReport:
        """Analyse une partie stockée (voir `analyse_pgn`)."""
        return self.analyse_game_detailed(
            game, depth, on_progress=on_progress, should_stop=should_stop
        ).report

    def analyse_game_detailed(
        self,
        game: Game,
        depth: int = QUICK_DEPTH,
        *,
        on_progress: ProgressCallback | None = None,
        should_stop: StopCallback | None = None,
    ) -> GameAnalysis:
        """Analyse une partie stockée (voir `analyse_pgn_detailed`), avec les Elo de la base."""
        return self.analyse_pgn_detailed(
            game.pgn,
            depth,
            on_progress=on_progress,
            should_stop=should_stop,
            elos=(game.meta.white_elo, game.meta.black_elo),
        )

    def analyse_pgn(
        self,
        pgn: str,
        depth: int = QUICK_DEPTH,
        *,
        on_progress: ProgressCallback | None = None,
        should_stop: StopCallback | None = None,
    ) -> GameReport:
        """Rapport de la partie (voir `analyse_pgn_detailed`)."""
        return self.analyse_pgn_detailed(
            pgn, depth, on_progress=on_progress, should_stop=should_stop
        ).report

    def analyse_pgn_detailed(
        self,
        pgn: str,
        depth: int = QUICK_DEPTH,
        *,
        on_progress: ProgressCallback | None = None,
        should_stop: StopCallback | None = None,
        elos: tuple[int | None, int | None] | None = None,
    ) -> GameAnalysis:
        """Analyse tous les coups du PGN à la profondeur `depth`.

        `on_progress(fait, total)` est appelé après chaque position analysée. Si
        `should_stop()` devient vrai, `AnalysisCancelled` est levée. Les variantes et
        commentaires du PGN sont ignorés ; la position de départ (`FEN`, Chess960)
        est respectée. `elos` : Elo des blancs et des noirs (catégories selon le niveau du
        joueur au trait) ; par défaut, ceux des balises `WhiteElo` / `BlackElo` du PGN.
        """
        _, boards = _boards(read_pgn(pgn))
        chess960 = boards[0].chess960
        fens = [b.fen() for b in boards]
        if len(self._engines) == 1:
            analyses = self._analyse_sequential(fens, depth, chess960, on_progress, should_stop)
        else:
            analyses = self._analyse_parallel(fens, depth, chess960, on_progress, should_stop)
        return build_analysis(pgn, analyses, depth, elos=elos)

    def _analyse_sequential(
        self,
        fens: list[str],
        depth: int,
        chess960: bool,
        on_progress: ProgressCallback | None,
        should_stop: StopCallback | None,
    ) -> list[PositionAnalysis]:
        engine = self._engines[0]
        analyses: list[PositionAnalysis] = []
        for done, fen in enumerate(fens, 1):
            if should_stop and should_stop():
                raise AnalysisCancelled("Analyse interrompue")
            analyses.append(
                engine.analyse(fen, depth=depth, multipv=self._multipv, chess960=chess960)
            )
            if on_progress:
                on_progress(done, len(fens))
        return analyses

    def _analyse_parallel(
        self,
        fens: list[str],
        depth: int,
        chess960: bool,
        on_progress: ProgressCallback | None,
        should_stop: StopCallback | None,
    ) -> list[PositionAnalysis]:
        free: queue.Queue[PositionAnalyser] = queue.Queue()
        for engine in self._engines:
            free.put(engine)
        lock = threading.Lock()
        cancelled = threading.Event()
        done = 0

        def task(fen: str) -> PositionAnalysis:
            nonlocal done
            if cancelled.is_set() or (should_stop and should_stop()):
                cancelled.set()
                raise AnalysisCancelled("Analyse interrompue")
            engine = free.get()
            try:
                result = engine.analyse(fen, depth=depth, multipv=self._multipv, chess960=chess960)
            finally:
                free.put(engine)
            with lock:
                done += 1
                if on_progress:
                    on_progress(done, len(fens))
            return result

        executor = ThreadPoolExecutor(max_workers=len(self._engines))
        try:
            futures = [executor.submit(task, fen) for fen in fens]
            return [future.result() for future in futures]
        except BaseException:
            cancelled.set()
            raise
        finally:
            executor.shutdown(wait=True, cancel_futures=True)


# --- CLI --------------------------------------------------------------------------------


def format_report(
    report: GameReport, headers: dict[str, str] | None = None, chess960: bool = False
) -> str:
    """Rapport lisible dans le terminal : coups, puis bilan de chaque camp."""
    headers = headers or {}
    out: list[str] = []
    if headers:
        out.append(
            f"{headers.get('White', '?')} - {headers.get('Black', '?')}  "
            f"{headers.get('Result', '*')}  ({headers.get('Date', '?')})"
        )
    out.append(f"Analyse : {report.engine_name}, profondeur {report.depth}")
    out.append("")

    for m in report.moves:
        number = f"{m.move_number}." if m.is_white else f"{m.move_number}..."
        after = m.eval_after.to_text() if m.eval_after else "fin"
        label = m.category.label + (f" ({m.fault.label.lower()})" if m.fault else "")
        line = f"{number:>6} {m.san + m.category.symbol:<10} {after:>7}  {label}"
        if m.severity in FAULT_CATEGORIES:
            before = chess.Board(m.fen_before, chess960=chess960)
            best = before.san(chess.Move.from_uci(m.best_move))
            line += f" (meilleur : {best})"
        out.append(line)

    out.append("")
    for name, side in (("Blancs", report.white), ("Noirs", report.black)):
        accuracy = f"{side.accuracy:.1f} %" if side.accuracy is not None else "—"
        acpl = str(side.acpl) if side.acpl is not None else "—"
        counts = ", ".join(f"{c.label} {side.count(c)}" for c in MoveCategory if side.count(c))
        out.append(f"{name} : précision {accuracy}, perte moyenne {acpl} cp")
        out.append(f"  {counts}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : analyse une partie et affiche le rapport."""
    # Imports ici : ces modules ne servent qu'au CLI.
    from chess_analyzer.analysis.engine import EngineError, default_pool_size, open_engines
    from chess_analyzer.models import Site
    from chess_analyzer.storage.database import DatabaseError, GameDatabase, default_db_path

    parser = argparse.ArgumentParser(description="Analyse une partie avec Stockfish.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pgn", type=Path, help="fichier PGN (première partie)")
    source.add_argument("--last", metavar="PSEUDO", help="dernière partie du joueur en base")
    source.add_argument("--id", metavar="ID", help="identifiant de la partie en base")
    parser.add_argument("--site", type=Site, choices=list(Site), help="site (avec --last/--id)")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="fichier SQLite")
    parser.add_argument(
        "--depth", type=int, default=QUICK_DEPTH, help=f"profondeur ({QUICK_DEPTH})"
    )
    parser.add_argument(
        "--engines",
        type=int,
        default=default_pool_size(),
        help=f"moteurs en parallèle ({default_pool_size()} ici)",
    )
    args = parser.parse_args(argv)

    try:
        if args.pgn:
            pgn = args.pgn.read_text(encoding="utf-8")
        else:
            with GameDatabase(args.db) as db:
                if args.last:
                    metas = db.list_games(args.last, args.site, limit=1)
                    game = db.get_game(metas[0].site, metas[0].game_id) if metas else None
                else:
                    sites = [args.site] if args.site else list(Site)
                    game = next(
                        (g for s in sites if (g := db.get_game(s, args.id)) is not None), None
                    )
            if game is None:
                print("Erreur : partie introuvable dans la base", file=sys.stderr)
                return 1
            pgn = game.pgn
        parsed = read_pgn(pgn)
        headers, chess960 = dict(parsed.headers), parsed.board().chess960
    except (OSError, ValueError, DatabaseError) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1

    def show_progress(done: int, total: int) -> None:
        print(f"\r  analyse : {done}/{total} positions", end="", file=sys.stderr, flush=True)

    try:
        with open_engines(args.engines, threads=QUICK_THREADS) as engines:
            report = GameAnalyzer(engines).analyse_pgn(pgn, args.depth, on_progress=show_progress)
    except (EngineError, ValueError) as exc:
        print(f"\nErreur : {exc}", file=sys.stderr)
        return 1
    print(file=sys.stderr)
    print(format_report(report, headers, chess960))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
