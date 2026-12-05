"""Phases de jeu, précision par phase et classement de la partie."""

import chess
import pytest

from chess_analyzer.analysis import game_rating as gr
from chess_analyzer.analysis.game_rating import expected_accuracy, game_rating
from chess_analyzer.analysis.phases import (
    format_phases,
    game_phase,
    main,
    move_phases,
    phase_accuracy,
    phase_icon,
)
from chess_analyzer.models import GamePhase, MoveCategory, MoveEval, Score

MIDDLEGAME = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP2BPPP/R2QKB1R w KQ - 2 15"
ENDGAME = "8/5pk1/6p1/8/8/2R3P1/5PK1/3r4 w - - 0 40"
# Défense berlinoise : dames échangées au coup 8 (« finale berlinoise »).
BERLIN = "r1bk1b1r/ppp2ppp/2p5/4Pn2/8/5N2/PPP2PPP/RNB2RK1 w - - 0 9"
# Dames sur l'échiquier ; blancs : dame, tour, fou = 17 ; noirs : dame, 2 tours, cavalier = 22.
SIDE_17 = "r2qr1k1/ppp2ppp/2n5/8/8/2B5/PPP2PPP/3QR1K1 w - - 0 20"
# Blancs sans dame : 2 tours, fou, cavalier = 16 ; les noirs ont encore la leur.
SIDE_16 = "r2qr1k1/ppp2ppp/2n5/8/8/2B5/PPP2PPP/R3RNK1 w - - 0 20"


def test_game_phase() -> None:
    assert game_phase(chess.Board()) is GamePhase.OPENING
    assert game_phase(chess.Board(MIDDLEGAME)) is GamePhase.MIDDLEGAME
    assert game_phase(chess.Board(ENDGAME)) is GamePhase.ENDGAME
    assert [p.label for p in GamePhase] == ["Ouverture", "Milieu de partie", "Finale"]


def test_endgame_starts_when_queens_are_exchanged() -> None:
    """Dames échangées : finale, même en pleine ouverture (choix de Florian)."""
    assert game_phase(chess.Board(BERLIN)) is GamePhase.ENDGAME


def test_endgame_starts_at_16_points_on_one_side() -> None:
    """16 points ou moins hors pions et roi d'un seul côté suffisent ; 17 non."""
    assert game_phase(chess.Board(SIDE_16)) is GamePhase.ENDGAME
    assert game_phase(chess.Board(SIDE_17)) is GamePhase.MIDDLEGAME


def test_endgame_lasts_until_the_end() -> None:
    """Une fois commencée, la finale dure : un pion promu en dame n'y change rien."""
    # MIDDLEGAME après la finale : comme une partie où une dame revient sur l'échiquier.
    fens = [chess.STARTING_FEN, MIDDLEGAME, ENDGAME, MIDDLEGAME.replace(" w ", " b ")]
    phases = move_phases([move(fen, 100) for fen in fens])
    assert phases == [
        GamePhase.OPENING,
        GamePhase.MIDDLEGAME,
        GamePhase.ENDGAME,
        GamePhase.ENDGAME,
    ]
    black = phase_accuracy([move(fen, 100 - 10 * i) for i, fen in enumerate(fens)])[chess.BLACK]
    assert black[GamePhase.ENDGAME] == 70 and black[GamePhase.MIDDLEGAME] is None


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
