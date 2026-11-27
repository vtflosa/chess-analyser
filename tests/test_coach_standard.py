"""Tests des commentaires standards (sans LLM)."""

import chess
import pytest

from chess_analyzer.coach.standard import standard_comment, standard_comment_for
from chess_analyzer.models import (
    CoachStyle,
    EngineLine,
    GameAnalysis,
    GameReport,
    MoveCategory,
    MoveEval,
    PositionAnalysis,
    Score,
    SideReport,
)


def move(category: MoveCategory, san: str = "Nf3", ply: int = 3) -> MoveEval:
    return MoveEval(
        ply=ply,
        san=san,
        uci="g1f3",
        fen_before=chess.STARTING_FEN,
        eval_before=Score(cp=30),
        eval_after=Score(cp=10),
        best_move="e2e4",
        pv=("e2e4",),
        win_before=61.4,
        win_after=58.6,
        accuracy=90.0,
        category=category,
    )


@pytest.mark.parametrize(
    "category",
    [MoveCategory.BRILLIANT, MoveCategory.GREAT, MoveCategory.FORCED, MoveCategory.INACCURACY,
     MoveCategory.MISTAKE, MoveCategory.BLUNDER],
)  # fmt: skip
def test_other_categories_go_to_the_llm(category: MoveCategory) -> None:
    assert standard_comment(move(category), "e4") is None


def test_best_move_comment() -> None:
    """Meilleur coup : notation dite à l'oral, chances de gain arrondies."""
    texts = {standard_comment(move(MoveCategory.BEST, ply=p), "e4") for p in range(3)}
    assert len(texts) == 3  # plusieurs formulations, selon le demi-coup
    first = standard_comment(move(MoveCategory.BEST, ply=3), "e4")
    assert first == (
        "Cavalier f3 : c'est le meilleur coup, celui que choisit Stockfish. "
        "Tes chances de gain restent à 59 %."
    )
    assert standard_comment(move(MoveCategory.BEST, ply=3), "e4") == first  # stable


def test_good_and_excellent_mention_best_move() -> None:
    good = standard_comment(move(MoveCategory.GOOD, ply=3), "Bxf7+")
    assert good is not None and "fou prend f7, échec" in good
    assert "61 à 59 %" in good
    excellent = standard_comment(move(MoveCategory.EXCELLENT, ply=2), "e4")
    assert excellent is not None and excellent.startswith("Cavalier f3 est un excellent coup")


def test_book_comment_with_opening_name() -> None:
    text = standard_comment(move(MoveCategory.BOOK, ply=3), "e4", opening_name="Partie italienne")
    assert text == (
        "Cavalier f3 est un coup théorique, dans la ligne « Partie italienne » : "
        "tu suis les lignes connues de l'ouverture."
    )
    assert "ligne «" not in (standard_comment(move(MoveCategory.BOOK, ply=3), "e4") or "")


def test_styles() -> None:
    """Court : neutre (pas de tutoiement) ; détaillé : une phrase pédagogique en plus."""
    short = standard_comment(move(MoveCategory.GOOD), "e4", CoachStyle.SHORT)
    assert short == "Bon coup ; e4 était légèrement plus précis."
    coach = standard_comment(move(MoveCategory.BEST), "e4", CoachStyle.COACH)
    detailed = standard_comment(move(MoveCategory.BEST), "e4", CoachStyle.DETAILED)
    assert coach and detailed and detailed.startswith(coach) and len(detailed) > len(coach)


def analysed_italian() -> GameAnalysis:
    """Analyse factice de 1. e4 e5 2. Nf3 : trois coups théoriques."""
    board = chess.Board()
    positions, moves = [], []
    for ply, san in enumerate(["e4", "e5", "Nf3"], start=1):
        fen = board.fen()
        m = board.parse_san(san)
        line = EngineLine(rank=1, score=Score(cp=20), pv=(m.uci(),), depth=14)
        positions.append(PositionAnalysis(fen=fen, depth=14, engine_name="SF", lines=(line,)))
        moves.append(move(MoveCategory.BOOK, san=san, ply=ply))
        moves[-1] = MoveEval(**{**_fields(moves[-1]), "fen_before": fen, "best_move": m.uci()})
        board.push(m)
    positions.append(PositionAnalysis(fen=board.fen(), depth=14, engine_name="SF", lines=()))
    side = SideReport(None, None, {}, {})
    report = GameReport(engine_name="SF", depth=14, moves=tuple(moves), white=side, black=side)
    return GameAnalysis(report=report, positions=tuple(positions))


def _fields(m: MoveEval) -> dict[str, object]:
    return {name: getattr(m, name) for name in MoveEval.__dataclass_fields__}


def test_standard_comment_for_names_the_opening() -> None:
    analysis = analysed_italian()
    text = standard_comment_for(analysis, 3)
    assert text is not None and "« Ouverture du cavalier roi »" in text  # traduit
    with pytest.raises(ValueError, match="hors de la partie"):
        standard_comment_for(analysis, 4)


def test_pawn_move_keeps_lowercase() -> None:
    """« e4 est… » et non « E4 est… » ; une prise de pion reste aussi en minuscule."""
    assert standard_comment(move(MoveCategory.BOOK, san="e4"), "d4", opening_name="X") == (
        "e4 est un coup théorique, dans la ligne « X » : tu suis les lignes connues de l'ouverture."
    )
    text = standard_comment(move(MoveCategory.BEST, san="exd5", ply=5), "e4")
    assert text is not None and text.startswith("e prend d5")
