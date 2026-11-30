"""Flèches des meilleurs coups du moteur (2 par défaut, 3 au plus), d'une `PositionAnalysis`.

- Coup n°1 : épaisseur maximale, opaque.
- Coups n°2 et n°3 : plus fins, proportionnellement à leur écart de chances de gain avec le
  n°1 (même épaisseur s'ils se valent, épaisseur minimale à partir de `GAP_FOR_MIN_WIDTH`
  points, l'ancien seuil d'une gaffe de Lichess), et transparents (le n°3 davantage).

L'écart se mesure du point de vue du joueur au trait, comme les catégories des coups.
"""

import chess

from chess_analyzer.analysis.classify import win_percent
from chess_analyzer.models import MoveArrow, PositionAnalysis

DEFAULT_ARROWS = 2
MAX_ARROWS = 3
MIN_WIDTH = 0.3
# 15 points de win % : gardé quand la gaffe est passée à 20 (seuils de Chess.com), pour ne
# pas changer l'aspect des flèches.
GAP_FOR_MIN_WIDTH = 15.0
SECOND_OPACITY = 0.6
THIRD_OPACITY = 0.4


def arrow_width(gap: float) -> float:
    """Épaisseur relative (de `MIN_WIDTH` à 1) d'un coup qui perd `gap` points sur le meilleur."""
    ratio = min(max(gap, 0.0), GAP_FOR_MIN_WIDTH) / GAP_FOR_MIN_WIDTH
    return 1.0 - (1.0 - MIN_WIDTH) * ratio


def best_move_arrows(
    analysis: PositionAnalysis, count: int = DEFAULT_ARROWS
) -> tuple[MoveArrow, ...]:
    """Flèches des `count` meilleurs coups (1 à `MAX_ARROWS`) ; aucune si la partie est finie."""
    if not analysis.lines:
        return ()
    color = chess.Board(analysis.fen).turn
    best = win_percent(analysis.lines[0].score, color)
    arrows = [MoveArrow(analysis.lines[0].pv[0], rank=1, width=1.0, opacity=1.0)]
    for line in analysis.lines[1 : max(1, min(count, MAX_ARROWS))]:
        gap = best - win_percent(line.score, color)
        opacity = SECOND_OPACITY if line.rank == 2 else THIRD_OPACITY
        arrows.append(
            MoveArrow(line.pv[0], rank=line.rank, width=arrow_width(gap), opacity=opacity)
        )
    return tuple(arrows)
