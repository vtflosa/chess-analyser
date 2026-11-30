"""Tests des commentaires standards (phrases fixes, sans LLM)."""

import random

import chess
import pytest

from chess_analyzer.coach.standard import (
    OPPONENT_PHRASES,
    PHRASES,
    all_standard_texts,
    standard_comment,
    standard_comment_for,
)
from chess_analyzer.models import (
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


def test_three_random_phrases_per_category() -> None:
    """Trois phrases par catégorie, tirées au hasard (toutes finissent par sortir)."""
    rng = random.Random(1)
    for category, phrases in PHRASES.items():
        assert len(set(phrases)) == 3
        seen = {standard_comment(move(category), rng) for _ in range(60)}
        assert seen == set(phrases)


def test_all_standard_texts() -> None:
    """Les 24 phrases (pour pré-générer leur audio), simples et sans le moteur."""
    texts = all_standard_texts()
    assert len(texts) == len(set(texts)) == 24
    assert all(speakable(t) == t for t in texts)  # le texte lu est celui affiché
    assert not any("stockfish" in t.lower() or "moteur" in t.lower() for t in texts)


def test_standard_comment_for() -> None:
    side = SideReport(None, None, {}, {})
    report = GameReport(
        moves=(move(MoveCategory.BOOK, ply=1),), white=side, black=side, engine_name="SF", depth=14
    )
    analysis = GameAnalysis(report=report, positions=())
    assert standard_comment_for(analysis, 1) is not None
    with pytest.raises(ValueError, match="hors de la partie"):
        standard_comment_for(analysis, 2)


def test_opponent_moves_use_opponent_phrases() -> None:
    """Coup de l'adversaire : « Ton adversaire… », jamais « tu » pour lui."""
    import re

    rng = random.Random(3)
    for category, phrases in OPPONENT_PHRASES.items():
        assert len(set(phrases)) == 3
        seen = {standard_comment(move(category), rng, by_opponent=True) for _ in range(60)}
        assert seen == set(phrases)
    for text in (t for p in OPPONENT_PHRASES.values() for t in p):
        assert not re.search(r"\b[Tt]u\b", text), text


def test_standard_comment_for_viewer() -> None:
    """Le coup 1 est blanc : vu des noirs, c'est celui de l'adversaire."""
    side = SideReport(None, None, {}, {})
    report = GameReport(
        moves=(move(MoveCategory.BOOK, ply=1),), white=side, black=side, engine_name="SF", depth=14
    )
    analysis = GameAnalysis(report=report, positions=())
    assert standard_comment_for(analysis, 1, viewer="black") in OPPONENT_PHRASES[MoveCategory.BOOK]
    assert standard_comment_for(analysis, 1, viewer="white") in PHRASES[MoveCategory.BOOK]


def test_tres_bien_phrases_follow_chesscom_names() -> None:
    """« Très bien » (catégorie EXCELLENT, nom de Chess.com) : ses phrases le disent ; les
    catégories commentées par le LLM (Excellent, Manqué…) n'ont pas de phrase standard."""
    from chess_analyzer.coach.standard import OPPONENT_PHRASES, PHRASES

    assert MoveCategory.EXCELLENT.label == "Très bien"
    assert all("très bien" in p.lower() for p in PHRASES[MoveCategory.EXCELLENT])
    assert any("très bien" in p.lower() for p in OPPONENT_PHRASES[MoveCategory.EXCELLENT])
    for category in (MoveCategory.GREAT, MoveCategory.MISS, MoveCategory.BLUNDER):
        assert category not in PHRASES and category not in OPPONENT_PHRASES
