"""Tests des commentaires standards (phrases fixes, sans LLM)."""

import chess
import pytest

from chess_analyzer.coach.standard import (
    all_standard_texts,
    standard_comment,
    standard_comment_for,
)
from chess_analyzer.models import (
    CoachStyle,
    GameAnalysis,
    GameReport,
    MoveCategory,
    MoveEval,
    Score,
    SideReport,
)
from chess_analyzer.speech.text import speakable


def move(category: MoveCategory, ply: int = 3) -> MoveEval:
    return MoveEval(
        ply=ply,
        san="Nf3",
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
    assert standard_comment(move(category)) is None


def test_fixed_phrases_vary_with_the_ply() -> None:
    """Plusieurs formulations, choisies selon le demi-coup ; stables pour un même coup."""
    texts = {standard_comment(move(MoveCategory.BEST, ply=p)) for p in range(3)}
    assert len(texts) == 3
    assert standard_comment(move(MoveCategory.BEST, ply=3)) == (
        "C'est le meilleur coup, celui que choisit Stockfish. Rien à redire."
    )
    assert standard_comment(move(MoveCategory.BOOK, ply=3)) == (
        "Coup théorique : tu suis les lignes connues de l'ouverture."
    )


def test_styles() -> None:
    """Court : neutre (pas de tutoiement) ; détaillé : une phrase pédagogique en plus."""
    short = standard_comment(move(MoveCategory.GOOD), CoachStyle.SHORT)
    assert short == "Bon coup ; le meilleur était légèrement plus précis."
    coach = standard_comment(move(MoveCategory.BEST), CoachStyle.COACH)
    detailed = standard_comment(move(MoveCategory.BEST), CoachStyle.DETAILED)
    assert coach and detailed and detailed.startswith(coach) and len(detailed) > len(coach)


def test_all_standard_texts_is_finite_and_complete() -> None:
    """Toutes les phrases possibles (pour pré-générer leur audio), sans notation à convertir."""
    texts = all_standard_texts()
    assert len(texts) == len(set(texts)) == 26
    for category in (
        MoveCategory.BOOK,
        MoveCategory.BEST,
        MoveCategory.EXCELLENT,
        MoveCategory.GOOD,
    ):
        for style in CoachStyle:
            for ply in range(6):
                assert standard_comment(move(category, ply), style) in texts
    assert all(speakable(t) == t for t in texts)  # le texte lu est celui affiché


def test_standard_comment_for() -> None:
    side = SideReport(None, None, {}, {})
    report = GameReport(
        moves=(move(MoveCategory.BOOK, ply=1),), white=side, black=side, engine_name="SF", depth=14
    )
    analysis = GameAnalysis(report=report, positions=())
    assert standard_comment_for(analysis, 1) is not None
    with pytest.raises(ValueError, match="hors de la partie"):
        standard_comment_for(analysis, 2)
