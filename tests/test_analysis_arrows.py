"""Tests des flèches des deux meilleurs coups."""

import chess
import pytest

from chess_analyzer.analysis.arrows import (
    GAP_FOR_MIN_WIDTH,
    MIN_WIDTH,
    SECOND_OPACITY,
    THIRD_OPACITY,
    arrow_width,
    best_move_arrows,
)
from chess_analyzer.analysis.classify import win_percent
from chess_analyzer.models import EngineLine, MoveArrow, PositionAnalysis, Score

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


def analysis(fen: str, *lines: tuple[int, str]) -> PositionAnalysis:
    """Analyse factice : (cp du point de vue des blancs, premier coup) par ligne."""
    return PositionAnalysis(
        fen,
        14,
        "test",
        tuple(
            EngineLine(rank=i, score=Score(cp=cp), pv=(uci,), depth=14)
            for i, (cp, uci) in enumerate(lines, 1)
        ),
    )


def test_width_scale() -> None:
    """Épaisseur maximale sans écart, minimale à partir de 15 points, linéaire entre les deux."""
    assert arrow_width(0) == 1.0
    assert arrow_width(-3) == 1.0  # bruit : le 2e coup paraît meilleur
    assert arrow_width(GAP_FOR_MIN_WIDTH) == pytest.approx(MIN_WIDTH)
    assert arrow_width(40) == pytest.approx(MIN_WIDTH)
    assert arrow_width(GAP_FOR_MIN_WIDTH / 2) == pytest.approx((1 + MIN_WIDTH) / 2)


def test_two_equal_moves() -> None:
    """Deux coups équivalents : même épaisseur, le 2e reste un peu transparent."""
    first, second = best_move_arrows(analysis(chess.STARTING_FEN, (20, "e2e4"), (20, "d2d4")))
    assert first == MoveArrow("e2e4", 1, 1.0, 1.0)
    assert (second.uci, second.rank, second.width) == ("d2d4", 2, 1.0)
    assert second.opacity == SECOND_OPACITY


def test_second_move_thinner_with_gap() -> None:
    """Le 2e coup s'amincit avec l'écart de chances de gain."""
    _, small = best_move_arrows(analysis(chess.STARTING_FEN, (20, "e2e4"), (0, "d2d4")))
    _, large = best_move_arrows(analysis(chess.STARTING_FEN, (20, "e2e4"), (-300, "a2a3")))
    assert 1.0 > small.width > large.width
    assert large.width == pytest.approx(MIN_WIDTH)


def test_gap_from_black_point_of_view() -> None:
    """Noirs au trait : l'écart se mesure de leur point de vue (scores des blancs inversés)."""
    _, second = best_move_arrows(analysis(AFTER_E4, (-30, "c7c5"), (60, "a7a6")))
    gap = win_percent(Score(cp=-30), chess.BLACK) - win_percent(Score(cp=60), chess.BLACK)
    assert gap > 0
    assert second.width == pytest.approx(arrow_width(gap))
    assert second.width < 1.0


def test_single_line_and_finished_game() -> None:
    """Un seul coup possible : une flèche. Partie finie : aucune."""
    assert len(best_move_arrows(analysis(chess.STARTING_FEN, (20, "e2e4")))) == 1
    assert best_move_arrows(PositionAnalysis(chess.STARTING_FEN, 0, "test", ())) == ()


def test_arrow_count() -> None:
    """Deux flèches par défaut, une à trois sur demande (3e plus transparente)."""
    three_lines = analysis(chess.STARTING_FEN, (20, "e2e4"), (15, "d2d4"), (10, "g1f3"))
    assert [a.uci for a in best_move_arrows(three_lines)] == ["e2e4", "d2d4"]
    assert [a.uci for a in best_move_arrows(three_lines, 1)] == ["e2e4"]
    arrows = best_move_arrows(three_lines, 3)
    assert [a.uci for a in arrows] == ["e2e4", "d2d4", "g1f3"]
    assert arrows[2].opacity == THIRD_OPACITY < SECOND_OPACITY
    assert len(best_move_arrows(three_lines, 5)) == 3  # plafonné


@pytest.mark.parametrize(("width", "opacity"), [(0, 1), (1.2, 1), (1, 0), (1, 1.5)])
def test_invalid_arrow(width: float, opacity: float) -> None:
    with pytest.raises(ValueError, match="MoveArrow"):
        MoveArrow("e2e4", 1, width, opacity)
