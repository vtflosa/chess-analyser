"""Tests des faits tactiques donnés au coach (positions réelles de la comparaison des IA)."""

import chess

from chess_analyzer.coach.tactics import (
    LINE_PLIES,
    hanging_text,
    line_moves,
    material_text,
    threats_text,
)

# 9. e5 : le pion attaque le fou d6 et le cavalier f6 (partie pionnier – joueur_k).
BEFORE_E5 = "r1bq1rk1/p1pp1pp1/1pnbpn1p/8/3PP3/2PB1N1P/PP3PP1/RNBQR1K1 w - - 0 9"
# 34... c5 : Bxe6 gagnait la qualité (partie joueur_l – pionnier).
BEFORE_C5 = "r1b1R3/p7/2p1R3/1p4k1/8/2P5/2P5/1K6 b - - 0 34"


def test_fork_is_named() -> None:
    """Attaque double : les deux pièces, pourquoi elles sont menacées."""
    board = chess.Board(BEFORE_E5)
    assert threats_text(board, chess.Move.from_uci("e4e5")) == (
        "le pion blanc en e5 attaque le fou noir en d6 (vaut plus que le pion) et le cavalier "
        "noir en f6 (vaut plus que le pion) : attaque double, deux pièces menacées à la fois"
    )


def test_quiet_move_threatens_nothing() -> None:
    board = chess.Board()
    assert threats_text(board, chess.Move.from_uci("g1f3")) == ""


def test_undefended_piece_and_hanging() -> None:
    """Dame attaquée par un cavalier ; tour non défendue laissée en prise."""
    board = chess.Board("4k3/8/8/3q4/8/8/8/4K1N1 w - - 0 1")
    assert threats_text(board, chess.Move.from_uci("g1f4")) == (
        "le cavalier blanc en f4 attaque la dame noire en d5 (non défendue)"
    )
    board = chess.Board("4k3/8/8/8/8/8/R6r/4K3 w - - 0 1")  # aux blancs : Rxh2
    assert hanging_text(board, chess.BLACK) == "la tour noire en h2 (non défendue)"


def test_pinned_attacker_does_not_count() -> None:
    """Pièce clouée : sa prise est illégale, la cible n'est donc pas en prise."""
    # Cavalier blanc d4 cloué par la tour noire d8 sur le roi d1 ; fou noir en e6.
    board = chess.Board("3r3k/8/4b3/8/3N4/8/8/3K4 w - - 0 1")
    assert hanging_text(board, chess.BLACK) == ""


def test_material_of_a_line() -> None:
    """Bilan des prises : qui prend quoi, et le solde en points."""
    board = chess.Board(BEFORE_C5)
    best = ["c8e6", "e8e6", "a8f8", "e6c6", "g5f5", "c6c5"]
    assert material_text(board, best) == (
        "les noirs prennent une tour ; les blancs prennent un fou et un pion : +1 pour les noirs"
    )
    assert material_text(chess.Board(), ["e2e4", "e7e5", "g1f3"]) == ""


def test_exchange_is_not_cut() -> None:
    """Une suite dont le 6e demi-coup est une prise est prolongée par la reprise, pas plus."""
    board = chess.Board("3r3k/8/8/8/3R4/8/8/3R3K w - - 0 1")
    pv = ["h1g1", "h8g8", "g1f1", "g8f8", "f1e1", "d8d4", "d1d4", "f8e7"]
    assert len(line_moves(board, pv)) == LINE_PLIES + 1  # 6... Rxd4 7. Rxd4, sans f8e7
    assert material_text(board, pv) == (
        "les blancs prennent une tour ; les noirs prennent une tour : matériel égal au bout de la suite"
    )
    assert len(line_moves(board, pv[:6])) == LINE_PLIES


def test_promotion_counts() -> None:
    board = chess.Board("8/4P2k/8/8/8/8/8/K7 w - - 0 1")
    assert material_text(board, ["e7e8q"]) == "un pion blanc devient une dame : +8 pour les blancs"
