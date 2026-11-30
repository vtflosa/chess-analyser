"""Phases de jeu (ouverture, milieu de partie, finale) et précision de chaque camp par phase.

Comme les « Statistiques avancées » de Chess.com, le bilan d'une partie donne, pour chaque
phase, une icône de catégorie d'après la précision moyenne des coups joués dans cette phase
(choix de Florian : Ouverture / Milieu de partie / Finale).

Heuristique simple pour la phase d'une position :
- **finale** si le matériel hors pions et rois (deux camps) vaut au plus 13 points ;
- sinon **ouverture** jusqu'au coup 12 ;
- sinon **milieu de partie**.

Test manuel :

    python -m chess_analyzer.analysis.phases "<FEN>"
"""

import statistics
import sys
from collections.abc import Mapping, Sequence

import chess

from chess_analyzer.analysis.classify import PIECE_VALUES
from chess_analyzer.models import GamePhase, MoveCategory, MoveEval

# Matériel (hors pions et rois, deux camps) en dessous duquel on parle de finale.
ENDGAME_MAX_MATERIAL = 13
# Numéro de coup jusqu'auquel on parle d'ouverture.
OPENING_LAST_MOVE = 12

# Icône d'une phase selon sa précision moyenne : première catégorie dont le seuil est atteint.
PHASE_THRESHOLDS: tuple[tuple[float, MoveCategory], ...] = (
    (95.0, MoveCategory.GREAT),  # « ! »
    (88.0, MoveCategory.BEST),  # ★
    (78.0, MoveCategory.EXCELLENT),  # pouce
    (65.0, MoveCategory.GOOD),  # ✓
    (50.0, MoveCategory.INACCURACY),  # ?!
    (35.0, MoveCategory.MISTAKE),  # ?
)
PHASE_WORST = MoveCategory.BLUNDER  # ??


def game_phase(board: chess.Board) -> GamePhase:
    """Phase de jeu de la position (voir la docstring du module)."""
    material = sum(
        PIECE_VALUES[piece.piece_type]
        for piece in board.piece_map().values()
        if piece.piece_type not in (chess.PAWN, chess.KING)
    )
    if material <= ENDGAME_MAX_MATERIAL:
        return GamePhase.ENDGAME
    if board.fullmove_number <= OPENING_LAST_MOVE:
        return GamePhase.OPENING
    return GamePhase.MIDDLEGAME


def phase_icon(accuracy: float | None) -> MoveCategory | None:
    """Catégorie dont l'icône résume une phase (`PHASE_THRESHOLDS`) ; `None` sans coup."""
    if accuracy is None:
        return None
    for threshold, category in PHASE_THRESHOLDS:
        if accuracy >= threshold:
            return category
    return PHASE_WORST


def phase_accuracy(
    moves: Sequence[MoveEval], chess960: bool = False
) -> dict[chess.Color, dict[GamePhase, float | None]]:
    """Précision moyenne des coups de chaque camp, par phase (`None` : aucun coup joué).

    La phase est celle de la position avant le coup.
    """
    found: dict[chess.Color, dict[GamePhase, list[float]]] = {
        color: {phase: [] for phase in GamePhase} for color in chess.COLORS
    }
    for move in moves:
        phase = game_phase(chess.Board(move.fen_before, chess960=chess960))
        found[chess.WHITE if move.is_white else chess.BLACK][phase].append(move.accuracy)
    return {
        color: {phase: statistics.fmean(v) if v else None for phase, v in phases.items()}
        for color, phases in found.items()
    }


def format_phases(phases: Mapping[chess.Color, Mapping[GamePhase, float | None]]) -> str:
    """Texte du bilan par phase pour le terminal."""
    lines = []
    for color, name in ((chess.WHITE, "Blancs"), (chess.BLACK, "Noirs")):
        parts = []
        for phase in GamePhase:
            accuracy = phases[color][phase]
            icon = phase_icon(accuracy)
            text = "—" if accuracy is None else f"{accuracy:.1f} % ({icon.label if icon else ''})"
            parts.append(f"{phase.label} {text}")
        lines.append(f"{name} : " + " · ".join(parts))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : phase de jeu d'une position."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print('Usage : python -m chess_analyzer.analysis.phases "<FEN>"', file=sys.stderr)
        return 1
    try:
        board = chess.Board(args[0])
    except ValueError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(game_phase(board).label)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
