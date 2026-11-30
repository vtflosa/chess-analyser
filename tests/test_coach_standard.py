"""Tests des commentaires standards : la phrase du coup (`coach/ideas.py`), sans LLM."""

import chess
import pytest

from chess_analyzer.coach.ideas import GENERAL
from chess_analyzer.coach.standard import (
    STANDARD_CATEGORIES,
    all_standard_texts,
    standard_comment_for,
)
from chess_analyzer.models import (
    GameAnalysis,
    GameReport,
    MoveCategory,
    MoveEval,
    PositionAnalysis,
    Score,
    SideReport,
)
from chess_analyzer.speech.text import speakable


def move(category: MoveCategory, ply: int = 1, uci: str = "e2e4", san: str = "e4") -> MoveEval:
    return MoveEval(
        ply=ply,
        san=san,
        uci=uci,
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


def analysis_of(*moves: MoveEval) -> GameAnalysis:
    side = SideReport(None, None, {}, {})
    report = GameReport(moves=moves, white=side, black=side, engine_name="SF", depth=14)
    positions = tuple(
        PositionAnalysis(chess.STARTING_FEN, 14, "SF", ()) for _ in range(len(moves) + 1)
    )
    return GameAnalysis(report=report, positions=positions)


@pytest.mark.parametrize(
    "category",
    [MoveCategory.BRILLIANT, MoveCategory.GREAT, MoveCategory.FORCED, MoveCategory.INACCURACY,
     MoveCategory.MISTAKE, MoveCategory.MISS, MoveCategory.BLUNDER],
)  # fmt: skip
def test_other_categories_go_to_the_llm(category: MoveCategory) -> None:
    assert standard_comment_for(analysis_of(move(category)), 1) is None


def test_standard_categories() -> None:
    assert STANDARD_CATEGORIES == {
        MoveCategory.BOOK,
        MoveCategory.BEST,
        MoveCategory.EXCELLENT,
        MoveCategory.GOOD,
    }


def test_comment_is_the_move_sentence_in_both_voices() -> None:
    """1. e4 : la phrase du coup ; vue des noirs, c'est celle de l'adversaire."""
    analysis = analysis_of(move(MoveCategory.BOOK))
    mine = standard_comment_for(analysis, 1, viewer="white")
    theirs = standard_comment_for(analysis, 1, viewer="black")
    assert mine is not None and mine.startswith("Ton pion prend le centre")
    assert theirs is not None and theirs.startswith("Son pion prend le centre")
    assert standard_comment_for(analysis, 1) == mine  # sans joueur : comme si c'était son coup
    with pytest.raises(ValueError, match="hors de la partie"):
        standard_comment_for(analysis, 2)


def test_general_phrase_when_no_idea() -> None:
    """1. a3 : aucune idée reconnue, phrase générale fixe de la catégorie."""
    analysis = analysis_of(move(MoveCategory.BEST, uci="a2a3", san="a3"))
    assert standard_comment_for(analysis, 1, viewer="white") in GENERAL[MoveCategory.BEST][0]
    assert standard_comment_for(analysis, 1, viewer="black") in GENERAL[MoveCategory.BEST][1]


def test_all_standard_texts() -> None:
    """Les phrases générales fixes (pré-générées en audio), simples et sans le moteur."""
    texts = all_standard_texts()
    assert len(texts) == len(set(texts)) == 26
    assert all(speakable(t) == t for t in texts)  # le texte lu est celui affiché
    assert not any("stockfish" in t.lower() or "moteur" in t.lower() for t in texts)


def test_opponent_general_phrases_never_say_tu() -> None:
    """Coup de l'adversaire : « Ton adversaire… », jamais « tu » pour lui."""
    import re

    for _, opponent in GENERAL.values():
        for text in opponent:
            assert not re.search(r"\b[Tt]u\b", text), text


def test_tres_bien_phrases_follow_chesscom_names() -> None:
    """« Très bien » (catégorie EXCELLENT, nom de Chess.com) : ses phrases le disent."""
    assert MoveCategory.EXCELLENT.label == "Très bien"
    assert all("très bien" in p.lower() for p in GENERAL[MoveCategory.EXCELLENT][0][:1])
    assert any("très bien" in p.lower() for p in GENERAL[MoveCategory.EXCELLENT][1])
