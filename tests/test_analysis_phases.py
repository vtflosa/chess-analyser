"""Phases de jeu, précision par phase et classement de la partie."""

import chess
import pytest

from chess_analyzer.analysis import game_rating as gr
from chess_analyzer.analysis.game_rating import expected_accuracy, game_rating
from chess_analyzer.analysis.phases import (
    format_phases,
    game_phase,
    main,
    phase_accuracy,
    phase_icon,
)
from chess_analyzer.models import GamePhase, MoveCategory, MoveEval, Score

MIDDLEGAME = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP2BPPP/R2QKB1R w KQ - 2 15"
ENDGAME = "8/5pk1/6p1/8/8/2R3P1/5PK1/3r4 w - - 0 40"


def test_game_phase() -> None:
    assert game_phase(chess.Board()) is GamePhase.OPENING
    assert game_phase(chess.Board(MIDDLEGAME)) is GamePhase.MIDDLEGAME
    assert game_phase(chess.Board(ENDGAME)) is GamePhase.ENDGAME
    assert [p.label for p in GamePhase] == ["Ouverture", "Milieu de partie", "Finale"]


@pytest.mark.parametrize(
    ("accuracy", "icon"),
    [
        (None, None),
        (100.0, MoveCategory.GREAT),
        (95.0, MoveCategory.GREAT),
        (90.0, MoveCategory.BEST),
        (80.0, MoveCategory.EXCELLENT),
        (70.0, MoveCategory.GOOD),
        (55.0, MoveCategory.INACCURACY),
        (40.0, MoveCategory.MISTAKE),
        (10.0, MoveCategory.BLUNDER),
    ],
)
def test_phase_icon(accuracy: float | None, icon: MoveCategory | None) -> None:
    assert phase_icon(accuracy) is icon


def move(fen: str, accuracy: float) -> MoveEval:
    return MoveEval(
        ply=1,
        san="x",
        uci="a1a1",
        fen_before=fen,
        eval_before=Score(cp=0),
        eval_after=Score(cp=0),
        best_move="a1a1",
        pv=("a1a1",),
        win_before=50,
        win_after=50,
        accuracy=accuracy,
        category=MoveCategory.BEST,
    )


def test_phase_accuracy() -> None:
    """Moyenne des précisions par camp et par phase (phase de la position avant le coup)."""
    black_endgame = ENDGAME.replace(" w ", " b ")
    phases = phase_accuracy(
        [
            move(chess.STARTING_FEN, 100),
            move(chess.STARTING_FEN, 80),
            move(MIDDLEGAME, 50),
            move(black_endgame, 30),
        ]
    )
    white, black = phases[chess.WHITE], phases[chess.BLACK]
    assert white[GamePhase.OPENING] == 90
    assert white[GamePhase.MIDDLEGAME] == 50
    assert white[GamePhase.ENDGAME] is None  # aucun coup : « — »
    assert black[GamePhase.ENDGAME] == 30 and black[GamePhase.OPENING] is None
    text = format_phases(phases)
    assert "Ouverture 90.0 % (Meilleur)" in text and "Finale —" in text


def test_phases_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([ENDGAME]) == 0
    assert capsys.readouterr().out.strip() == "Finale"
    assert main(["pas une fen"]) == 1


# --- Classement de la partie --------------------------------------------------------------


def test_game_rating_grows_with_accuracy() -> None:
    ratings = [game_rating(acc, 600, 30) for acc in (40, 60, 80, 95)]
    assert ratings == sorted(ratings) and len(set(ratings)) == 4


def test_game_rating_is_rounded_and_bounded() -> None:
    assert all(game_rating(acc, 1200, 30) % 50 == 0 for acc in range(0, 101, 7))
    assert game_rating(0, 150, 60) == gr.MIN_RATING
    assert game_rating(100, 2900, 500) == gr.MAX_RATING
    # Jouer exactement comme attendu à son niveau : son Elo (arrondi à 50).
    assert game_rating(expected_accuracy(1200), 1200, 30) == 1200


def test_short_game_is_attenuated() -> None:
    """Partie courte : le classement s'éloigne moins de l'Elo."""
    short, long = game_rating(95, 600, 5), game_rating(95, 600, 60)
    assert short is not None and long is not None
    assert 600 < short < long


def test_game_rating_needs_elo_and_moves() -> None:
    assert game_rating(90, None, 30) is None
    assert game_rating(None, 1500, 30) is None
    assert game_rating(90, 1500, 0) is None


def test_expected_accuracy_is_bounded() -> None:
    assert expected_accuracy(0) == gr.EXPECTED_BASE >= gr.EXPECTED_MIN
    assert expected_accuracy(5000) == gr.EXPECTED_MAX
    assert expected_accuracy(1000) == pytest.approx(67.0)


def test_game_rating_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert gr.main(["92", "586", "14"]) == 0
    assert "Classement de la partie" in capsys.readouterr().out
    assert gr.main(["x"]) == 1
