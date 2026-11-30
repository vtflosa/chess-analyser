"""Tests du livre d'ouvertures (coups théoriques) et du marquage « coup théorique »."""

from pathlib import Path

import chess
import pytest

from chess_analyzer.analysis.book import (
    SOURCE_FILES,
    Opening,
    OpeningBook,
    build_entries,
    load_book,
    main,
    read_book,
    write_book,
)
from chess_analyzer.analysis.classify import mark_book_moves
from chess_analyzer.models import MissKind, MoveCategory, MoveEval, Score


def play(san: str) -> tuple[list[chess.Move], list[chess.Board]]:
    """Coups et positions successives d'une suite en SAN (« 1. e4 e5 … »)."""
    board = chess.Board()
    moves, boards = [], []
    for token in san.split():
        if not token[0].isdigit():
            moves.append(board.push_san(token))
            boards.append(board.copy(stack=False))
    return moves, boards


ITALIAN = "1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. c3 Nf6 5. d4 exd4 6. cxd4 Bb4+ 7. Kf1"


def test_book_plies_and_opening_name() -> None:
    """La Giuoco Piano (variante de Cracovie) est théorique jusqu'au bout, et nommée."""
    book = load_book()
    moves, boards = play(ITALIAN + " a6")
    assert book.book_plies(chess.Board(), moves) == 13  # 7...a6 sort du livre
    opening = book.opening_at(boards[:13])
    assert opening == Opening("C54", "Italian Game: Giuoco Piano, Cracow Variation")
    assert book.opening(boards[0]) is not None  # 1. e4 a un nom (King's Pawn Game)


def test_book_stops_at_first_unknown_move() -> None:
    """Un coup hors théorie arrête le livre, même si la suite y revient."""
    book = load_book()
    moves, _ = play("1. h4 h5 2. e4")  # 1. h4 (Kádas) est nommé, 1...h5 n'est pas au livre
    assert book.book_plies(chess.Board(), moves) == 1
    moves, _ = play("1. e4 e5 2. Ke2 Ke7 3. Ke1")
    assert book.book_plies(chess.Board(), moves) == 3  # Bongcloud : 2...Ke7 hors livre


def test_book_needs_standard_start() -> None:
    """Partie depuis une position (FEN) ou Chess960 : aucun coup théorique."""
    board = chess.Board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 1")
    assert load_book().book_plies(board, [chess.Move.from_uci("e7e5")]) == 0


def test_precomputed_book_matches_sources() -> None:
    """`openings/book.tsv` est à jour avec les TSV de Lichess (sinon : tools/make_opening_book.py)."""
    built = build_entries(SOURCE_FILES)
    book = load_book()
    assert len(book) == len(built) > 7000
    start = chess.Board()
    start.push_san("e4")
    assert book.opening(start) == built[chess.polyglot.zobrist_hash(start)]


def test_write_and_read_round_trip(tmp_path: Path) -> None:
    """Petit livre : lignes rejouées, positions intermédiaires sans nom, relecture identique."""
    source = tmp_path / "x.tsv"
    source.write_text(
        "eco\tname\tpgn\nC20\tKing's Pawn Game\t1. e4 e5\nC40\tKing's Knight\t1. e4 e5 2. Nf3\n",
        encoding="utf-8",
    )
    entries = build_entries([source])
    assert len(entries) == 3
    path = tmp_path / "book.tsv"
    write_book(entries, path)
    book = read_book(path)
    _, boards = play("1. e4 e5 2. Nf3")
    assert book.opening(boards[0]) is None  # 1. e4 : position du livre, sans nom ici
    assert boards[0] in book
    assert book.opening(boards[1]) == Opening("C20", "King's Pawn Game")
    assert book.opening_at(boards) == Opening("C40", "King's Knight")
    assert isinstance(book, OpeningBook)


def test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([ITALIAN]) == 0
    out = capsys.readouterr().out
    assert "13 / 13 coups théoriques" in out
    assert "Cracow Variation" in out


# --- Marquage des coups théoriques ------------------------------------------------------


def fake_move(
    ply: int,
    category: MoveCategory,
    missed: MissKind | None = None,
    fault: MoveCategory | None = None,
) -> MoveEval:
    return MoveEval(
        ply=ply,
        san="e4",
        uci="e2e4",
        fen_before=chess.STARTING_FEN,
        eval_before=Score(cp=20),
        eval_after=Score(cp=20),
        best_move="e2e4",
        pv=("e2e4",),
        win_before=52.0,
        win_after=52.0,
        accuracy=100.0,
        category=category,
        missed=missed,
        fault=fault,
    )


def test_mark_book_moves() -> None:
    """Dans le livre : bons coups et imprécisions (même « Manqué ») → théorique ; erreurs et
    gaffes gardées, « Manqué » compris."""
    moves = [
        fake_move(1, MoveCategory.BEST),
        fake_move(2, MoveCategory.MISS, MissKind.OPPORTUNITY, MoveCategory.INACCURACY),
        fake_move(3, MoveCategory.MISTAKE),
        fake_move(4, MoveCategory.GOOD),  # hors du livre (3 demi-coups théoriques)
    ]
    marked = mark_book_moves(moves, 3)
    assert [m.category for m in marked] == [
        MoveCategory.BOOK,
        MoveCategory.BOOK,
        MoveCategory.MISTAKE,
        MoveCategory.GOOD,
    ]
    assert (marked[1].missed, marked[1].fault) == (None, None)
    assert marked[1].accuracy == moves[1].accuracy
    missed_blunder = fake_move(1, MoveCategory.MISS, MissKind.CAPTURE, MoveCategory.BLUNDER)
    assert mark_book_moves([missed_blunder], 1) == [missed_blunder]
