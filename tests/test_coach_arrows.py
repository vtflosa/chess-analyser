"""Flèches de l'entraîneur (orange : idée, rouge : danger, bleu : réponse après une faute)."""

import chess

from chess_analyzer.coach.arrows import MAX_ARROWS, coach_arrows, main
from chess_analyzer.models import CoachArrow, CoachArrowColor, MoveCategory

ORANGE, RED, BLUE = CoachArrowColor.ORANGE, CoachArrowColor.RED, CoachArrowColor.BLUE

# Partie des captures de Chess.com (pionnier – joueur_j), avant 8. dxe5 : le pion prend en e5
# et attaque le fou d6 et le cavalier f6 (fourchette).
BEFORE_DXE5 = "r1bq1rk1/ppp2ppp/2nb1n2/3pp3/3P4/3BPNB1/PPPN1PPP/R2QK2R w KQ - 0 8"
# Avant 3. e3 : le pion libère la diagonale f1-a6 du fou.
BEFORE_E3 = "r1bqkbnr/ppp1pppp/2n5/3p4/3P1B2/8/PPP1PPPP/RN1QKBNR w KQkq - 2 3"
# Avant 7... e5 (gaffe) : la réponse dxe5 est montrée en bleu.
BEFORE_E5 = "r1bq1rk1/ppp2ppp/2nbpn2/3p4/3P4/3BPNB1/PPPN1PPP/R2QK2R b KQ - 5 7"
AFTER_E4_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"


def arrows(fen: str, san: str, category: MoveCategory | None = None, reply: str | None = None):
    board = chess.Board(fen)
    return [
        (a.color, a.orig, a.dest)
        for a in coach_arrows(board, board.parse_san(san), category, reply)
    ]


def test_fork_gives_two_orange_arrows() -> None:
    assert arrows(BEFORE_DXE5, "dxe5", MoveCategory.GREAT) == [
        (ORANGE, "e5", "d6"),
        (ORANGE, "e5", "f6"),
    ]


def test_pawn_move_opens_the_bishop_line() -> None:
    """e2-e3 : flèche orange f1-a6, comme sur la capture de Chess.com."""
    assert arrows(BEFORE_E3, "e3", MoveCategory.BEST) == [(ORANGE, "f1", "a6")]


def test_discovered_attack() -> None:
    """Le cavalier s'écarte : la tour attaque la dame non défendue (attaque à la découverte)."""
    fen = "4k3/8/8/3q4/8/3N4/8/3RK3 w - - 0 1"
    assert (ORANGE, "d1", "d5") in arrows(fen, "Nf4")


def test_hanging_piece_is_red() -> None:
    """Fou laissé en prise en a6 : flèche rouge du pion b7 (l'attaquant le moins cher)."""
    assert arrows(AFTER_E4_E5, "Ba6", MoveCategory.MISTAKE, "b8c6")[:2] == [
        (BLUE, "b8", "c6"),
        (RED, "b7", "a6"),
    ]


def test_even_exchange_is_not_a_danger() -> None:
    """Prendre une pièce défendue par une pièce de même valeur : pas de flèche rouge."""
    fen = "4k3/8/2n5/1p6/8/5B2/8/4K3 w - - 0 1"
    assert all(color is not RED for color, _, _ in arrows(fen, "Bxc6+"))


def test_fault_shows_the_reply_in_blue() -> None:
    """Après la gaffe 7... e5, seule la réponse dxe5 est montrée (pas de ligne ouverte)."""
    assert arrows(BEFORE_E5, "e5", MoveCategory.BLUNDER, "d4e5") == [(BLUE, "d4", "e5")]
    assert arrows(BEFORE_E5, "e5", MoveCategory.MISS, "d4e5") == [(BLUE, "d4", "e5")]
    # Pas de réponse en bleu pour un bon coup ; la ligne ouverte du fou c8 est montrée.
    assert arrows(BEFORE_E5, "e5", MoveCategory.GOOD, "d4e5") == [(ORANGE, "c8", "h3")]


def test_duplicates_removed_and_limited() -> None:
    """Réponse = prise de la pièce en prise : une seule flèche (la bleue) ; 3 au plus."""
    result = arrows(AFTER_E4_E5, "Ba6", MoveCategory.BLUNDER, "b7a6")
    assert result == [(BLUE, "b7", "a6")]
    assert MAX_ARROWS == 3


def test_coach_arrow_is_a_dataclass() -> None:
    board = chess.Board(BEFORE_E3)
    first = coach_arrows(board, board.parse_san("e3"))[0]
    assert first == CoachArrow("f1", "a6", ORANGE)


def test_cli(capsys) -> None:
    assert main([BEFORE_DXE5, "dxe5"]) == 0
    assert "e5 → d6" in capsys.readouterr().out
    assert main(["pas une fen", "e4"]) == 1
