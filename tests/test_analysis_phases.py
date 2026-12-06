"""Phases de jeu, précision par phase et classement de la partie."""

import chess
import pytest

from chess_analyzer.analysis import game_rating as gr
from chess_analyzer.analysis.game_rating import game_rating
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
        (93.5, MoveCategory.BEST),  # Chess.com : Meilleur
        (90.0, MoveCategory.EXCELLENT),  # Chess.com : Très bien
        (82.4, MoveCategory.GOOD),  # Chess.com : Bon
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
    assert "Ouverture 90.0 % (Très bien)" in text and "Finale —" in text


def test_phases_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([ENDGAME]) == 0
    assert capsys.readouterr().out.strip() == "Finale"
    assert main(["pas une fen"]) == 1


# --- Classement de la partie --------------------------------------------------------------


def test_game_rating_falls_with_acpl() -> None:
    ratings = [game_rating(acpl, 600) for acpl in (20, 50, 90, 150)]
    assert ratings == sorted(ratings, reverse=True) and len(set(ratings)) == 4


@pytest.mark.parametrize(
    ("acpl", "elo", "chesscom"),
    [
        # Relevés sur Chess.com (parties de Florian, 06/12/2026), écart noté s'il y en a.
        (39, 599, 1350),  # plafond : Elo + 750
        (18, 577, 1350),
        (27, 570, 1300),  # plafond 1320, arrondi à 1300
        (41, 578, 1350),  # Chess.com : 1300
        (73, 541, 850),  # Chess.com : 750
        (95, 584, 600),  # Chess.com : 650
        (119, 476, 400),  # Chess.com : 450
        (162, 489, 100),  # plancher
    ],
)
def test_game_rating_matches_chesscom(acpl: int, elo: int, chesscom: int) -> None:
    assert game_rating(acpl, elo) == chesscom


def test_game_rating_is_rounded_and_bounded() -> None:
    assert all(game_rating(acpl, 1200) % 50 == 0 for acpl in range(1, 300, 7))
    assert game_rating(400, 1500) == gr.MIN_RATING
    assert game_rating(1, 2900) == gr.MAX_RATING
    assert game_rating(0, 2900) == gr.MAX_RATING  # partie sans perte : pas de ln(∞)
    # Hors de la plage relevée, la forme logarithmique reste sensée pour un joueur fort.
    assert 2200 <= game_rating(15, 2600) <= 2400  # type: ignore[operator]


def test_game_rating_needs_elo_and_acpl() -> None:
    assert game_rating(50, None) is None
    assert game_rating(50, 0) is None
    assert game_rating(None, 1500) is None


def test_game_rating_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert gr.main(["39", "586"]) == 0
    assert "Classement de la partie" in capsys.readouterr().out
    assert gr.main(["x"]) == 1
