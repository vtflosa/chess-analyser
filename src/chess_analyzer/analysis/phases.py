"""Phases de jeu (ouverture, milieu de partie, finale) et précision de chaque camp par phase.

Comme les « Statistiques avancées » de Chess.com, le bilan d'une partie donne, pour chaque
phase, une icône de catégorie d'après la précision moyenne des coups joués dans cette phase
(choix de Florian : Ouverture / Milieu de partie / Finale).

Heuristique simple pour la phase d'une position (règle de la finale : choix de Florian,
05/12/2026) :
- **finale** si les dames sont échangées (plus aucune dame sur l'échiquier) ou si un camp n'a
  plus que 16 points ou moins hors pions et roi ;
- sinon **ouverture** jusqu'au coup 12 ;
- sinon **milieu de partie**.

Dans une partie, la finale **commence** à la première position qui la remplit et dure jusqu'au
bout (`move_phases`) : un pion promu en dame ne ramène pas au milieu de partie.

Test manuel :

    python -m chess_analyzer.analysis.phases "<FEN>"
"""

import statistics
import sys
from collections.abc import Mapping, Sequence

import chess

from chess_analyzer.analysis.classify import PIECE_VALUES
from chess_analyzer.models import GamePhase, MoveCategory, MoveEval

# Matériel d'un camp (hors pions et roi) à partir duquel on parle de finale (≤).
ENDGAME_SIDE_MAX_MATERIAL = 16
# Numéro de coup jusqu'auquel on parle d'ouverture.
OPENING_LAST_MOVE = 12

# Icône d'une phase selon sa précision moyenne : première catégorie dont le seuil est atteint.
# Meilleur et Très bien relevés le 06/12/2026 (88 → 92, 78 → 85) d'après les « Statistiques
# avancées » de Chess.com (ouverture des blancs, 7 parties de Florian) : même icône 6 fois sur
# 7 au lieu de 3, nous étions un cran trop généreux. Ses 2 finales relevées (« Bon ») restent
# 2 crans au-dessous des nôtres (98,5 et 93 %) : Chess.com ne les juge pas sur la précision seule.
PHASE_THRESHOLDS: tuple[tuple[float, MoveCategory], ...] = (
    (95.0, MoveCategory.GREAT),  # « ! »
    (92.0, MoveCategory.BEST),  # ★
    (85.0, MoveCategory.EXCELLENT),  # pouce
    (65.0, MoveCategory.GOOD),  # ✓
    (50.0, MoveCategory.INACCURACY),  # ?!
    (35.0, MoveCategory.MISTAKE),  # ?
)
PHASE_WORST = MoveCategory.BLUNDER  # ??


def side_material(board: chess.Board, color: chess.Color) -> int:
    """Matériel d'un camp hors pions et roi (cavalier et fou 3, tour 5, dame 9)."""
    return sum(
        PIECE_VALUES[piece_type] * len(board.pieces(piece_type, color))
        for piece_type in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
    )


def game_phase(board: chess.Board) -> GamePhase:
    """Phase de jeu de la position seule (voir la docstring du module)."""
    lightest = min(side_material(board, color) for color in chess.COLORS)
    if not board.queens or lightest <= ENDGAME_SIDE_MAX_MATERIAL:
        return GamePhase.ENDGAME
    if board.fullmove_number <= OPENING_LAST_MOVE:
        return GamePhase.OPENING
    return GamePhase.MIDDLEGAME


def move_phases(moves: Sequence[MoveEval], chess960: bool = False) -> list[GamePhase]:
    """Phase de la position avant chaque coup de la partie (`moves` dans l'ordre).

    Une fois commencée, la finale dure jusqu'au bout, même si un pion devient dame.
    """
    phases: list[GamePhase] = []
    endgame = False
    for move in moves:
        phase = game_phase(chess.Board(move.fen_before, chess960=chess960))
        endgame = endgame or phase is GamePhase.ENDGAME
        phases.append(GamePhase.ENDGAME if endgame else phase)
    return phases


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

    La phase est celle de la position avant le coup (`move_phases` : la finale dure jusqu'au
    bout une fois commencée).
    """
    found: dict[chess.Color, dict[GamePhase, list[float]]] = {
        color: {phase: [] for phase in GamePhase} for color in chess.COLORS
    }
    for move, phase in zip(moves, move_phases(moves, chess960), strict=True):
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
