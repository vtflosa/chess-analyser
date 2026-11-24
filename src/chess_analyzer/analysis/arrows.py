"""Flèches des deux meilleurs coups du moteur, à partir d'une `PositionAnalysis`.

- Coup n°1 : épaisseur maximale, opaque.
- Coup n°2 : plus fin, proportionnellement à l'écart de chances de gain avec le n°1
  (même épaisseur s'ils se valent, épaisseur minimale à partir de `GAP_FOR_MIN_WIDTH`
  points, le seuil d'une gaffe), et un peu transparent.

L'écart se mesure du point de vue du joueur au trait, comme les catégories des coups.
"""

import chess

from chess_analyzer.analysis.classify import BLUNDER_LOSS, win_percent
from chess_analyzer.models import MoveArrow, PositionAnalysis

MAX_ARROWS = 2
MIN_WIDTH = 0.3
GAP_FOR_MIN_WIDTH = BLUNDER_LOSS  # 15 points de win %
SECOND_OPACITY = 0.6


def arrow_width(gap: float) -> float:
    """Épaisseur relative (de `MIN_WIDTH` à 1) d'un coup qui perd `gap` points sur le meilleur."""
    ratio = min(max(gap, 0.0), GAP_FOR_MIN_WIDTH) / GAP_FOR_MIN_WIDTH
    return 1.0 - (1.0 - MIN_WIDTH) * ratio


def best_move_arrows(analysis: PositionAnalysis) -> tuple[MoveArrow, ...]:
    """Flèches des `MAX_ARROWS` meilleurs coups ; aucune si la partie est finie."""
    if not analysis.lines:
        return ()
    color = chess.Board(analysis.fen).turn
    best = win_percent(analysis.lines[0].score, color)
    arrows = [MoveArrow(analysis.lines[0].pv[0], rank=1, width=1.0, opacity=1.0)]
    for line in analysis.lines[1:MAX_ARROWS]:
        gap = best - win_percent(line.score, color)
        arrows.append(
            MoveArrow(line.pv[0], rank=line.rank, width=arrow_width(gap), opacity=SECOND_OPACITY)
        )
    return tuple(arrows)
