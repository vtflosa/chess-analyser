"""Flèches de l'entraîneur : orange (idée du coup), et après une faute vert (le coup qu'il
fallait jouer) et réponse adverse (rouge ou bleue selon qui regarde, choisi par l'affichage)."""

import chess
import pytest

from chess_analyzer.coach.arrows import MAX_ARROWS, coach_arrows, main
from chess_analyzer.models import CoachArrow, CoachArrowColor, MoveCategory

ORANGE, GREEN, REPLY = CoachArrowColor.ORANGE, CoachArrowColor.GREEN, CoachArrowColor.REPLY

# Avant 8. dxe5 : le pion prend en e5 et attaque le fou d6 et le cavalier f6 (fourchette).
BEFORE_DXE5 = "r1bq1rk1/ppp2ppp/2nb1n2/3pp3/3P4/3BPNB1/PPPN1PPP/R2QK2R w KQ - 0 8"
# Avant 3. e3 : le pion libère le fou f1, qui vient en d3 (comme chez Chess.com).
BEFORE_E3 = "r1bqkbnr/ppp1pppp/2n5/3p4/3P1B2/8/PPP1PPPP/RN1QKBNR w KQkq - 2 3"
# Avant 7... e5 (gaffe) : la réponse dxe5.
BEFORE_E5 = "r1bq1rk1/ppp2ppp/2nbpn2/3p4/3P4/3BPNB1/PPPN1PPP/R2QK2R b KQ - 5 7"


def arrows(
    fen: str,
    san: str,
    category: MoveCategory | None = None,
    reply: str | None = None,
    best: str | None = None,
) -> list[tuple[CoachArrowColor, str, str]]:
    board = chess.Board(fen)
    return [
        (a.color, a.orig, a.dest)
        for a in coach_arrows(board, board.parse_san(san), category, reply, best)
    ]


def test_fork_gives_two_orange_arrows() -> None:
    assert arrows(BEFORE_DXE5, "dxe5", MoveCategory.GREAT) == [
        (ORANGE, "e5", "d6"),
        (ORANGE, "e5", "f6"),
    ]


def test_pawn_move_frees_the_bishop_to_its_development_square() -> None:
    """e2-e3 : flèche f1-d3 (case de développement), plus jusqu'au bout de la diagonale."""
    assert arrows(BEFORE_E3, "e3", MoveCategory.BEST) == [(ORANGE, "f1", "d3")]


def test_discovered_attack() -> None:
    """Le cavalier s'écarte : la tour attaque la dame non défendue (attaque à la découverte)."""
    fen = "4k3/8/8/3q4/8/3N4/8/3RK3 w - - 0 1"
    assert (ORANGE, "d1", "d5") in arrows(fen, "Nf4")


def test_no_red_hanging_piece_arrow_on_good_moves() -> None:
    """Plus de flèche rouge « pièce en prise » : le rouge ne vient que de la réponse à une faute."""
    fen = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    assert all(color is ORANGE for color, _, _ in arrows(fen, "Ba6"))


@pytest.mark.parametrize(
    "category",
    [MoveCategory.INACCURACY, MoveCategory.MISTAKE, MoveCategory.MISS, MoveCategory.BLUNDER],
)
def test_fault_shows_best_move_and_reply(category: MoveCategory) -> None:
    """Après une faute : le coup qu'il fallait jouer en vert, la réponse adverse ; pas d'orange."""
    assert arrows(BEFORE_E5, "e5", category, "d4e5", "d8e7") == [
        (GREEN, "d8", "e7"),
        (REPLY, "d4", "e5"),
    ]


def test_good_move_has_no_reply_arrow() -> None:
    result = arrows(BEFORE_E5, "e5", MoveCategory.GOOD, "d4e5", "d8e7")
    assert all(color is ORANGE for color, _, _ in result)


def test_reply_equal_to_best_move_is_drawn_once() -> None:
    """Le meilleur coup et la réponse sur les mêmes cases : une seule flèche (verte)."""
    fen = "4k3/8/8/8/8/8/4r3/R3K3 w - - 0 1"
    assert arrows(fen, "Kd1", MoveCategory.MISTAKE, "e1e2", "e1e2") == [(GREEN, "e1", "e2")]


def test_coach_arrow_is_a_dataclass() -> None:
    board = chess.Board(BEFORE_E3)
    assert coach_arrows(board, board.parse_san("e3")) == [CoachArrow("f1", "d3", ORANGE)]
    assert MAX_ARROWS == 3


def test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([BEFORE_DXE5, "dxe5"]) == 0
    assert "e5 → d6" in capsys.readouterr().out
    assert main([BEFORE_E5, "e5", "--best", "d8e7", "--reply", "d4e5"]) == 0
    out = capsys.readouterr().out
    assert "green  d8 → e7" in out and "reply  d4 → e5" in out
    assert main(["pas une fen", "e4"]) == 1
