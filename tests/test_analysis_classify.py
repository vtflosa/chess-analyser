"""Tests des chances de gain, de la précision et des catégories des coups.

Les analyses du moteur sont construites à la main (`PositionAnalysis`) : ces tests
n'ont pas besoin de Stockfish, sauf le dernier (marqué `engine`).
"""

import dataclasses

import chess
import pytest

from chess_analyzer.analysis import classify as cl
from chess_analyzer.analysis.classify import (
    build_report,
    evaluate_move,
    game_accuracy,
    material_sacrificed,
    material_won,
    move_accuracy,
    score_to_cp,
    win_percent,
    win_percent_from_cp,
)
from chess_analyzer.models import (
    EngineLine,
    MissKind,
    MoveCategory,
    MoveEval,
    PositionAnalysis,
    Score,
)

START = chess.STARTING_FEN
GREEK_GIFT = "rnbq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 7"
MATE_IN_ONE = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
ONE_LEGAL_MOVE = "7k/8/8/8/8/8/6R1/K7 b - - 0 1"
LEGACY_INITIAL_CP = 15  # éval initiale utilisée par les tests de lila


def analysis(fen: str, *lines: tuple[Score, str]) -> PositionAnalysis:
    """Analyse factice : une ligne par (score, premier coup UCI)."""
    return PositionAnalysis(
        fen=fen,
        depth=20,
        engine_name="Stockfish test",
        lines=tuple(
            EngineLine(rank=i, score=score, pv=(uci,), depth=20)
            for i, (score, uci) in enumerate(lines, 1)
        ),
    )


def after_fen(fen: str, san: str) -> tuple[chess.Board, chess.Move, str]:
    board = chess.Board(fen)
    move = board.parse_san(san)
    after = board.copy()
    after.push(move)
    return board, move, after.fen()


def evaluate(
    fen: str,
    san: str,
    before_lines: list[tuple[Score, str]],
    after_score: Score | None,
) -> MoveCategory:
    """Catégorie du coup `san`, avec les scores donnés (point de vue des blancs)."""
    board, move, fen_after = after_fen(fen, san)
    after = analysis(fen_after, (after_score, "a1a1")) if after_score else analysis(fen_after)
    return evaluate_move(board, move, analysis(fen, *before_lines), after).category


# --- Chances de gain et précision d'un coup -----------------------------------------------


def test_win_percent_from_cp() -> None:
    """Formule de Lichess : 50 % à 0, symétrique, plafonnée à ±1000 cp."""
    assert win_percent_from_cp(0) == 50
    assert win_percent_from_cp(100) == pytest.approx(59.1026, abs=1e-3)
    assert win_percent_from_cp(-300) == pytest.approx(24.8874, abs=1e-3)
    assert win_percent_from_cp(100) + win_percent_from_cp(-100) == pytest.approx(100)
    assert (
        win_percent_from_cp(5000) == win_percent_from_cp(1000) == pytest.approx(97.5447, abs=1e-3)
    )


def test_score_to_cp_point_of_view() -> None:
    """Le score (point de vue des blancs) est inversé pour les noirs ; mat = ±1000."""
    assert score_to_cp(Score(cp=120)) == 120
    assert score_to_cp(Score(cp=120), chess.BLACK) == -120
    assert score_to_cp(Score(cp=4000)) == 1000
    assert score_to_cp(Score(mate=3)) == 1000
    assert score_to_cp(Score(mate=-2)) == -1000
    assert score_to_cp(Score(mate=-2), chess.BLACK) == 1000
    assert win_percent(Score(cp=100), chess.BLACK) == pytest.approx(100 - 59.1026, abs=1e-3)


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (60, 60, 100.0),
        (60, 70, 100.0),  # le coup améliore la position
        (60, 59.99, 100.0),  # bonus d'incertitude : plafonné à 100
        (60, 50, 64.5798),
        (60, 30, 25.7720),
        (100, 0, 0.0),  # plancher à 0
    ],
)
def test_move_accuracy(before: float, after: float, expected: float) -> None:
    """Précision d'un coup selon la perte de win %, avec le +1 de Lichess."""
    assert move_accuracy(before, after) == pytest.approx(expected, abs=1e-3)


# --- Précision de la partie : tests de lila (AccuracyPercentTest.scala) ------------------


def compute(cps: list[int], white_first: bool = True) -> tuple[float | None, float | None]:
    wins = [win_percent_from_cp(cp) for cp in [LEGACY_INITIAL_CP, *cps]]
    return game_accuracy(wins, white_first=white_first)


def close(value: float | None, target: float, tolerance: float) -> bool:
    return value is not None and abs(value - target) <= tolerance


def test_game_accuracy_empty_and_single_move() -> None:
    """Sans coup : rien. Un seul coup : seul le camp qui a joué a une précision."""
    assert compute([]) == (None, None)
    white, black = compute([15])
    assert close(white, 100, 1)
    assert black is None


@pytest.mark.parametrize(
    ("cps", "white", "black"),
    [
        ([15, 15], (100, 1), (100, 1)),
        ([-900, -900], (10, 5), (100, 1)),
        ([15, 900], (100, 1), (10, 5)),
        ([-900, 0], (10, 5), (10, 5)),
        ([15] * 20, (100, 1), (100, 1)),
        ([15] * 20 + [-900], (50, 5), (100, 1)),
        ([15] * 21 + [900], (100, 1), (50, 5)),
        ([-50, 15] * 5, (76, 8), (76, 8)),
        ([-50, 15] * 50, (76, 8), (76, 8)),
        ([-135, 15] * 50, (54, 8), (54, 8)),
        ([-435, 15] * 50, (20, 8), (20, 8)),
    ],
)
def test_game_accuracy_lila(
    cps: list[int], white: tuple[float, float], black: tuple[float, float]
) -> None:
    """Mêmes cas et mêmes tolérances que les tests de Lichess."""
    w, b = compute(cps)
    assert close(w, *white), w
    assert close(b, *black), b


@pytest.mark.parametrize(
    ("cps", "black", "white"),
    [
        ([15, 15], (100, 1), (100, 1)),
        ([900, 900], (10, 5), (100, 1)),
        ([15, -900], (100, 1), (10, 5)),
        ([900, 0], (10, 5), (10, 5)),
    ],
)
def test_game_accuracy_black_first(
    cps: list[int], black: tuple[float, float], white: tuple[float, float]
) -> None:
    """Partie commençant avec les noirs au trait (tests de lila)."""
    w, b = compute(cps, white_first=False)
    assert close(b, *black), b
    assert close(w, *white), w


# --- Matériel sacrifié ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fen", "san", "expected"),
    [
        (GREEK_GIFT, "Bxh7+", 2),  # fou (3) pris par le roi, contre un pion (1)
        (START, "e4", 0),
        # Dame non défendue jouée sur une case attaquée par un pion : 9 points perdus.
        ("rnbqkbnr/pppp1ppp/8/4p3/4P3/5Q2/PPPP1PPP/RNB1KBNR w KQkq - 0 3", "Qf6", 9),
        # Cavalier défendu attaqué par un cavalier : échange égal, rien de sacrifié.
        ("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/2N5/PPPP1PPP/R1BQKBNR w KQkq - 0 3", "Nd5", 0),
    ],
)
def test_material_sacrificed(fen: str, san: str, expected: int) -> None:
    board = chess.Board(fen)
    assert material_sacrificed(board, board.parse_san(san)) == expected


def test_pinned_attacker_does_not_count() -> None:
    """Une pièce clouée sur son roi ne peut pas prendre : pas de sacrifice."""
    # Le fou c3 va en e5, attaqué seulement par le cavalier d7.
    unpinned = chess.Board("4k3/3n4/8/8/8/2B5/8/4K3 w - - 0 1")
    assert material_sacrificed(unpinned, unpinned.parse_san("Be5")) == 3
    # Même chose, mais le cavalier d7 est cloué sur le roi e8 par le fou b5.
    pinned = chess.Board("4k3/3n4/8/1B6/8/2B5/8/4K3 w - - 0 1")
    assert material_sacrificed(pinned, pinned.parse_san("Be5")) == 0


# --- Catégories -------------------------------------------------------------------------


def test_forced_move() -> None:
    """Un seul coup légal : « forcé », quelle que soit l'évaluation."""
    category = evaluate(ONE_LEGAL_MOVE, "Kh7", [(Score(cp=900), "h8h7")], Score(cp=900))
    assert category is MoveCategory.FORCED


@pytest.mark.parametrize(
    ("after_cp", "expected"),
    [
        (0, MoveCategory.EXCELLENT),  # rien de perdu, mais pas le coup du moteur
        (-15, MoveCategory.EXCELLENT),  # ≈ 1,4 point
        (-40, MoveCategory.GOOD),  # ≈ 3,7 points
        (-60, MoveCategory.INACCURACY),  # ≈ 5,5 points
        (-120, MoveCategory.MISTAKE),  # ≈ 11 points
        (-200, MoveCategory.MISTAKE),  # ≈ 18 points : gaffe chez Lichess, pas chez Chess.com
        (-250, MoveCategory.BLUNDER),  # ≈ 21,5 points
    ],
)
def test_loss_thresholds(after_cp: int, expected: MoveCategory) -> None:
    """Catégories selon la perte de chances de gain (seuils de Chess.com : 5 / 10 / 20),
    pour un coup qui n'est pas celui du moteur."""
    category = evaluate(START, "a3", [(Score(cp=0), "e2e4")], Score(cp=after_cp))
    assert category is expected


def test_thresholds_are_adjustable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Les seuils sont des constantes modifiables (Chess.com : 5 / 10 / 20 points)."""
    assert (cl.INACCURACY_LOSS, cl.MISTAKE_LOSS, cl.BLUNDER_LOSS) == (5, 10, 20)
    monkeypatch.setattr(cl, "BLUNDER_LOSS", 50.0)
    category = evaluate(START, "a3", [(Score(cp=0), "e2e4")], Score(cp=-250))
    assert category is MoveCategory.MISTAKE


# --- Chances de gain selon l'Elo ----------------------------------------------------------

SLOPES = ((600, 0.0015), (1200, 0.0025), (cl.LICHESS_SLOPE_ELO, cl.LICHESS_SLOPE))


def test_win_slope_interpolation_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pente interpolée entre les points de la table, bornée en dehors ; Lichess sans Elo."""
    monkeypatch.setattr(cl, "WIN_SLOPES", SLOPES)
    assert cl.win_slope(None) == cl.LICHESS_SLOPE
    assert cl.win_slope(400) == 0.0015  # sous la table : premier point
    assert cl.win_slope(600) == 0.0015
    assert cl.win_slope(900) == pytest.approx(0.002)
    assert cl.win_slope(1750) == pytest.approx((0.0025 + cl.LICHESS_SLOPE) / 2)
    assert cl.win_slope(2300) == cl.LICHESS_SLOPE
    assert cl.win_slope(2900) == cl.LICHESS_SLOPE  # au-dessus : pente de Lichess


def test_table_is_anchored_on_lichess() -> None:
    """La table calée garde le point de Lichess à 2300 et une pente qui croît avec l'Elo."""
    table = sorted(cl.WIN_SLOPES)
    assert (cl.LICHESS_SLOPE_ELO, cl.LICHESS_SLOPE) in table
    slopes = [k for _, k in table]
    assert all(0 < k <= cl.LICHESS_SLOPE for k in slopes)
    assert slopes == sorted(slopes)


def test_expected_points_without_elo_is_lichess() -> None:
    """Sans Elo, les chances de gain sont celles de Lichess ; 50 % à égalité quel que soit l'Elo."""
    score = Score(cp=150)
    assert cl.expected_points(score, chess.WHITE) == win_percent(score, chess.WHITE)
    assert cl.expected_points(Score(cp=0), chess.BLACK, 600) == pytest.approx(50)


def test_same_loss_costs_less_for_a_beginner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Une même perte d'éval coûte moins à 600 qu'à 2300 : la catégorie est plus clémente."""
    monkeypatch.setattr(cl, "WIN_SLOPES", SLOPES)
    board, move, fen_after = after_fen(START, "a3")
    before = analysis(START, (Score(cp=0), "e2e4"))
    after = analysis(fen_after, (Score(cp=-200), "a1a1"))
    master = evaluate_move(board, move, before, after, elo=2300)
    beginner = evaluate_move(board, move, before, after, elo=600)
    assert master.category is MoveCategory.MISTAKE  # ≈ 17,6 points perdus
    assert beginner.category is MoveCategory.INACCURACY  # ≈ 7,4 points
    assert beginner.expected_before - beginner.expected_after < (
        master.expected_before - master.expected_after
    )


def test_accuracy_ignores_elo(monkeypatch: pytest.MonkeyPatch) -> None:
    """La précision, le graphique et la barre gardent le win % de Lichess (choix de Florian)."""
    monkeypatch.setattr(cl, "WIN_SLOPES", SLOPES)
    board, move, fen_after = after_fen(START, "a3")
    before = analysis(START, (Score(cp=0), "e2e4"))
    after = analysis(fen_after, (Score(cp=-200), "a1a1"))
    plain = evaluate_move(board, move, before, after)
    beginner = evaluate_move(board, move, before, after, elo=600)
    assert (beginner.win_before, beginner.win_after) == (plain.win_before, plain.win_after)
    assert beginner.accuracy == plain.accuracy
    assert beginner.ep_after != plain.ep_after
    assert plain.ep_after == plain.win_after  # sans Elo : mêmes valeurs


def test_best_is_the_engine_move_only() -> None:
    """« Meilleur » : le coup du moteur seulement, comme Chess.com. Un autre coup qui ne perd
    rien est « très bien » (avant : « meilleur » jusqu'à 1 point perdu, 26 par partie au lieu
    de 15)."""
    lines = [(Score(cp=20), "e2e4"), (Score(cp=20), "d2d4")]
    assert evaluate(START, "e4", lines, Score(cp=20)) is MoveCategory.BEST
    assert evaluate(START, "d4", lines, Score(cp=20)) is MoveCategory.EXCELLENT
    assert evaluate(START, "d4", lines, Score(cp=10)) is MoveCategory.EXCELLENT  # ≈ 0,9 point


def test_near_best_sacrifice_can_be_brilliant() -> None:
    """Un sacrifice qui n'est pas le coup du moteur reste brillant s'il perd ≤ 1 point."""
    lines = [(Score(cp=160), "c1d2"), (Score(cp=150), "d3h7")]
    assert evaluate(GREEK_GIFT, "Bxh7+", lines, Score(cp=150)) is MoveCategory.BRILLIANT
    assert evaluate(GREEK_GIFT, "Bxh7+", lines, Score(cp=140)) is MoveCategory.EXCELLENT  # 1,7 pt


def test_table_follows_chesscom() -> None:
    """Pente calée sur les bilans de Chess.com (06/12/2026) : de 0,0030 à 0,0033 entre 300
    et 800 Elo, ≈ 1,5 fois celle des résultats réels ; l'ancienne table (0,0020 à 0,0024)
    rendait les fautes trop légères (erreurs et gaffes prises pour des imprécisions)."""
    for elo in (200, 300, 500, 800):
        assert 0.0030 <= cl.win_slope(elo) <= 0.0033
    # Coup qui passe de 0 à -2 pions pour un joueur à 500 Elo : une erreur, plus une imprécision.
    board, move, fen_after = after_fen(START, "a3")
    before = analysis(START, (Score(cp=0), "e2e4"))
    after = analysis(fen_after, (Score(cp=-200), "a1a1"))
    assert evaluate_move(board, move, before, after, elo=500).category is MoveCategory.MISTAKE


def test_engine_move_is_never_a_mistake() -> None:
    """Le coup du moteur reste « meilleur » même si l'éval après baisse (bruit)."""
    category = evaluate(START, "e4", [(Score(cp=30), "e2e4")], Score(cp=-200))
    assert category is MoveCategory.BEST


def test_mate_lost_rules() -> None:
    """Mat forcé perdu (règles de Lichess) : gravité selon l'éval restante."""
    before = [(Score(mate=1), "h5f7")]
    assert evaluate(MATE_IN_ONE, "Qd1", before, Score(cp=1500)) is MoveCategory.INACCURACY
    assert evaluate(MATE_IN_ONE, "Qd1", before, Score(cp=800)) is MoveCategory.MISTAKE
    assert evaluate(MATE_IN_ONE, "Qd1", before, Score(cp=300)) is MoveCategory.BLUNDER
    assert evaluate(MATE_IN_ONE, "Qd1", before, Score(mate=-3)) is MoveCategory.BLUNDER


def test_mate_created_rules() -> None:
    """Mat adverse rendu inévitable : gravité selon l'éval d'avant."""
    before_lost = [(Score(cp=-1200), "e2e4")]
    assert evaluate(START, "a3", before_lost, Score(mate=-5)) is MoveCategory.INACCURACY
    before_bad = [(Score(cp=-800), "e2e4")]
    assert evaluate(START, "a3", before_bad, Score(mate=-5)) is MoveCategory.MISTAKE
    before_equal = [(Score(cp=0), "e2e4")]
    assert evaluate(START, "a3", before_equal, Score(mate=-5)) is MoveCategory.BLUNDER


def test_delivering_mate_is_best_not_great() -> None:
    """Donner le mat : meilleur coup, même si les autres coups étaient bien pires."""
    lines = [(Score(mate=1), "h5f7"), (Score(cp=-250), "h5d1")]
    assert evaluate(MATE_IN_ONE, "Qxf7#", lines, None) is MoveCategory.BEST


def test_great_move() -> None:
    """Très bon coup : le meilleur, alors que le 2e coup perdait beaucoup."""
    lines = [(Score(cp=20), "e2e4"), (Score(cp=-250), "d2d4")]
    assert evaluate(START, "e4", lines, Score(cp=20)) is MoveCategory.GREAT
    close_second = [(Score(cp=20), "e2e4"), (Score(cp=10), "d2d4")]
    assert evaluate(START, "e4", close_second, Score(cp=20)) is MoveCategory.BEST


def test_brilliant_sacrifice() -> None:
    """Brillant : meilleur coup + sacrifice, position ni perdue après, ni déjà gagnée avant."""
    lines = [(Score(cp=150), "d3h7")]
    assert evaluate(GREEK_GIFT, "Bxh7+", lines, Score(cp=150)) is MoveCategory.BRILLIANT


def test_winning_sacrifice_is_brilliant() -> None:
    """Le sacrifice qui gagne est brillant si les autres coups ne gagnaient pas.

    L'éval avant le coup (+7) inclut déjà le sacrifice : c'est le 2e coup qui compte.
    """
    lines = [(Score(cp=700), "d3h7"), (Score(cp=40), "c1d2")]
    assert evaluate(GREEK_GIFT, "Bxh7+", lines, Score(cp=700)) is MoveCategory.BRILLIANT


def test_sacrifice_when_already_winning_is_not_brilliant() -> None:
    """Un sacrifice dans une position déjà gagnante (même sans lui) n'est pas brillant."""
    lines = [(Score(cp=900), "d3h7"), (Score(cp=850), "c1d2")]
    assert evaluate(GREEK_GIFT, "Bxh7+", lines, Score(cp=900)) is MoveCategory.BEST


def test_losing_sacrifice_is_not_brilliant() -> None:
    """Un sacrifice qui laisse une position perdante n'est pas brillant."""
    lines = [(Score(cp=-200), "d3h7")]
    assert evaluate(GREEK_GIFT, "Bxh7+", lines, Score(cp=-200)) is MoveCategory.BEST


def test_stalemate_instead_of_mate_is_a_blunder() -> None:
    """Pater au lieu de mater : la partie finit nulle, c'est une gaffe."""
    # Blancs : Dg6 pat ; Dg7# mat. Roi noir h8, roi blanc f6, dame blanche g1.
    fen = "7k/8/5K2/8/8/8/8/6Q1 w - - 0 1"
    lines = [(Score(mate=1), "g1g7")]
    assert evaluate(fen, "Qg6", lines, None) is MoveCategory.BLUNDER


# --- MoveEval et rapport ----------------------------------------------------------------


def test_evaluate_move_fields() -> None:
    """Champs du `MoveEval` : numérotation, SAN, éval, chances de gain, précision."""
    board, move, _ = after_fen(START, "e4")
    board.push(move)
    board2, move2, fen_after2 = after_fen(board.fen(), "e5")
    m = evaluate_move(
        board2,
        move2,
        analysis(board2.fen(), (Score(cp=30), "c7c5")),
        analysis(fen_after2, (Score(cp=40), "g1f3")),
    )
    assert (m.ply, m.move_number, m.is_white) == (2, 1, False)
    assert (m.san, m.uci, m.best_move) == ("e5", "e7e5", "c7c5")
    assert m.win_before == pytest.approx(win_percent(Score(cp=30), chess.BLACK))
    assert m.win_after == pytest.approx(win_percent(Score(cp=40), chess.BLACK))
    assert m.win_loss == pytest.approx(m.win_before - m.win_after)
    assert m.accuracy == move_accuracy(m.win_before, m.win_after)


def test_checkmate_gives_full_win() -> None:
    """Après un mat : pas d'éval, 100 % de chances de gain pour le joueur."""
    board, move, fen_after = after_fen(MATE_IN_ONE, "Qxf7#")
    m = evaluate_move(
        board, move, analysis(MATE_IN_ONE, (Score(mate=1), "h5f7")), analysis(fen_after)
    )
    assert m.eval_after is None
    assert m.win_after == 100
    assert m.accuracy == 100


def test_evaluate_move_requires_analysis_before() -> None:
    """La position avant le coup doit avoir été analysée."""
    board, move, fen_after = after_fen(START, "e4")
    with pytest.raises(ValueError, match="analyse"):
        evaluate_move(board, move, analysis(START), analysis(fen_after))


def test_build_report() -> None:
    """Rapport : précision, ACPL et compteurs pour chaque camp."""
    board = chess.Board()
    moves = []
    plan = [
        ("e4", Score(cp=20), "e2e4", Score(cp=20)),  # blancs : meilleur coup
        ("f6", Score(cp=20), "e7e5", Score(cp=120)),  # noirs : perd 100 cp (imprécision)
        ("d4", Score(cp=120), "d2d4", Score(cp=120)),  # blancs : meilleur coup
        ("g5", Score(cp=120), "d7d5", Score(mate=1)),  # noirs : permettent le mat (gaffe)
    ]
    for san, before, best, after in plan:
        move = board.parse_san(san)
        fen_before = board.fen()
        board.push(move)
        moves.append(
            evaluate_move(
                chess.Board(fen_before),
                move,
                analysis(fen_before, (before, best)),
                analysis(board.fen(), (after, "a1a1")),
            )
        )

    report = build_report(moves, "Stockfish test", 20)
    assert report.moves == tuple(moves)
    assert (report.engine_name, report.depth) == ("Stockfish test", 20)
    assert report.white.count(MoveCategory.BEST) == 2
    assert report.white.acpl == 0
    assert report.white.accuracy == pytest.approx(100, abs=1)
    assert report.black.count(MoveCategory.INACCURACY) == 1
    assert report.black.count(MoveCategory.BLUNDER) == 1
    # Noirs : 100 cp perdus puis 880 (de -120 à -1000, plafond du mat).
    assert report.black.acpl == round((100 + 880) / 2)
    assert report.black.accuracy is not None and report.black.accuracy < 50
    assert report.black.count(MoveCategory.BRILLIANT) == 0


def test_empty_report() -> None:
    """Rapport d'une partie sans coup."""
    report = build_report([], "Stockfish test", 20)
    assert report.white.accuracy is None
    assert report.white.acpl is None
    assert report.black.counts == {}


def test_category_labels() -> None:
    """Chaque catégorie a un libellé français ; symboles PGN pour les principales."""
    assert {c.label for c in MoveCategory} >= {"Brillant", "Imprécision", "Erreur", "Gaffe"}
    assert MoveCategory.BRILLIANT.symbol == "!!"
    assert MoveCategory.BLUNDER.symbol == "??"
    assert MoveCategory.BEST.symbol == ""


# --- Vrai Stockfish ---------------------------------------------------------------------


@pytest.mark.engine
def test_cli_with_engine(capsys: pytest.CaptureFixture[str]) -> None:
    """Le CLI classe un coup réel : rater un mat en 1 est une gaffe."""
    from chess_analyzer.analysis.engine import find_stockfish

    if find_stockfish() is None:
        pytest.skip("Stockfish introuvable")
    assert cl.main([MATE_IN_ONE, "Qd1", "--depth", "10"]) == 0
    out = capsys.readouterr().out
    assert "Gaffe" in out
    assert "Qxf7#" in out


# --- Occasions manquées -----------------------------------------------------------------

# Cavalier noir en prise en e5 (non défendu), pris par le cavalier f3 ou le pion d4.
HANGING_KNIGHT = "rnbqkb1r/pppppppp/8/4n3/3P4/5N2/PPP1PPPP/RNBQKB1R w KQkq - 0 1"
# Pion noir en prise en e5 seulement.
HANGING_PAWN = "rnbqkbnr/pppp1ppp/8/4p3/8/5N2/PPPPPPPP/RNBQKB1R w KQkq - 0 1"


def move_eval(
    fen: str,
    san: str,
    best_uci: str,
    before_cp: int,
    after_cp: int,
    previous: MoveEval | None = None,
) -> MoveEval:
    board, move, fen_after = after_fen(fen, san)
    return evaluate_move(
        board,
        move,
        analysis(fen, (Score(cp=before_cp), best_uci)),
        analysis(fen_after, (Score(cp=after_cp), "a1a1")),
        previous,
    )


def test_material_won() -> None:
    """Gain matériel d'une prise, échange compris."""
    board = chess.Board(HANGING_KNIGHT)
    assert material_won(board, board.parse_san("Nxe5")) == 3
    assert material_won(board, board.parse_san("dxe5")) == 3
    assert material_won(board, board.parse_san("a3")) == 0
    pawn = chess.Board(HANGING_PAWN)
    assert material_won(pawn, pawn.parse_san("Nxe5")) == 1


def test_missed_capture() -> None:
    """Pièce en prise non prise, et le coup joué perd ≥ 5 points : « Manqué » (prise)."""
    m = move_eval(HANGING_KNIGHT, "a3", "f3e5", before_cp=300, after_cp=0)
    assert m.category is MoveCategory.MISS
    assert m.missed is MissKind.CAPTURE  # le pourquoi
    assert m.fault in (MoveCategory.MISTAKE, MoveCategory.BLUNDER)  # la gravité
    assert m.severity is m.fault


def test_miss_replaces_each_fault() -> None:
    """« Manqué » remplace l'imprécision, l'erreur et la gaffe, et garde la gravité."""
    faults = {
        after_cp: move_eval(HANGING_KNIGHT, "a3", "f3e5", before_cp=0, after_cp=after_cp)
        for after_cp in (-60, -120, -300)
    }
    assert {m.category for m in faults.values()} == {MoveCategory.MISS}
    assert [m.fault for m in faults.values()] == [
        MoveCategory.INACCURACY,
        MoveCategory.MISTAKE,
        MoveCategory.BLUNDER,
    ]
    good = move_eval(HANGING_KNIGHT, "a3", "f3e5", before_cp=0, after_cp=-40)
    assert (good.category, good.missed, good.fault) == (MoveCategory.GOOD, None, None)


def test_miss_category_label() -> None:
    """Libellés et titres façon Chess.com."""
    assert MoveCategory.MISS.label == "Manqué"
    assert MoveCategory.GREAT.label == "Excellent"
    assert MoveCategory.EXCELLENT.label == "Très bien"
    assert MoveCategory.BLUNDER.phrase == "est une gaffe"
    assert MoveCategory.BEST.phrase == "est le mieux"


def test_no_missed_capture_for_a_pawn() -> None:
    """Oublier de prendre un simple pion n'est pas une « prise manquée »."""
    m = move_eval(HANGING_PAWN, "a3", "f3e5", before_cp=120, after_cp=0)
    assert m.missed is None


def test_taking_with_another_piece_is_not_missed() -> None:
    """Prendre la même pièce autrement que le moteur n'est pas une prise manquée."""
    m = move_eval(HANGING_KNIGHT, "dxe5", "f3e5", before_cp=300, after_cp=200)
    assert m.missed is None


def test_small_loss_is_not_missed() -> None:
    """Sans perte d'au moins 5 points, aucune marque."""
    m = move_eval(HANGING_KNIGHT, "a3", "f3e5", before_cp=300, after_cp=290)
    assert m.missed is None


def test_missed_opportunity_after_opponent_blunder() -> None:
    """Après une gaffe adverse, ne pas la punir est une occasion manquée."""
    blunder = dataclasses.replace(
        move_eval(START, "e4", "e2e4", 0, 0), category=MoveCategory.BLUNDER
    )
    m = move_eval(START, "a3", "e2e4", before_cp=300, after_cp=0, previous=blunder)
    assert m.missed is MissKind.OPPORTUNITY
    assert m.category is MoveCategory.MISS
    good = dataclasses.replace(blunder, category=MoveCategory.BEST)
    assert move_eval(START, "a3", "e2e4", 300, 0, previous=good).missed is None
    # Après un « Manqué » adverse, Chess.com garde la gravité (« gaffe », vu 34. Ke4, 35. e6
    # de la revue) : pas d'occasion manquée en chaîne.
    missed_blunder = dataclasses.replace(
        blunder, category=MoveCategory.MISS, fault=MoveCategory.BLUNDER
    )
    m = move_eval(START, "a3", "e2e4", 300, 0, previous=missed_blunder)
    assert m.missed is None
    assert m.category is MoveCategory.BLUNDER


def test_no_missed_opportunity_when_still_losing() -> None:
    """Perdant malgré la faute adverse (moins de 40 % de chances) : la faute garde sa gravité
    (Chess.com : 18… Bf5 de la revue, à -2, « gaffe »)."""
    blunder = dataclasses.replace(
        move_eval(START, "e4", "e2e4", 0, 0), category=MoveCategory.BLUNDER
    )
    still_losing = move_eval(START, "a3", "e2e4", -200, -600, previous=blunder)  # 32 → 10 %
    assert still_losing.missed is None
    assert still_losing.category is MoveCategory.BLUNDER
    holding = move_eval(START, "a3", "e2e4", -100, -400, previous=blunder)  # 41 → 19 %
    assert holding.missed is MissKind.OPPORTUNITY
    assert holding.fault is MoveCategory.BLUNDER


def test_missed_capture_wins_over_opportunity() -> None:
    """Si les deux s'appliquent, on garde la prise manquée, plus précise."""
    blunder = dataclasses.replace(
        move_eval(START, "e4", "e2e4", 0, 0), category=MoveCategory.BLUNDER
    )
    m = move_eval(HANGING_KNIGHT, "a3", "f3e5", 300, 0, previous=blunder)
    assert m.missed is MissKind.CAPTURE


def test_best_move_is_never_missed() -> None:
    """Jouer le coup du moteur n'est jamais une occasion manquée."""
    m = move_eval(HANGING_KNIGHT, "Nxe5", "f3e5", before_cp=300, after_cp=-100)
    assert m.missed is None


def test_report_counts_missed() -> None:
    """Le rapport compte les occasions manquées par camp."""
    m = move_eval(HANGING_KNIGHT, "a3", "f3e5", before_cp=300, after_cp=0)
    report = build_report([m], "test", 14)
    assert report.white.count(MoveCategory.MISS) == 1
    assert report.white.count_missed(MissKind.CAPTURE) == 1
    assert report.white.count_missed(MissKind.OPPORTUNITY) == 0
    assert report.black.missed == {}


def test_chess960_castling_is_not_a_capture() -> None:
    """Roque du Chess960 (« roi sur la tour ») : sa propre tour comptait comme une prise, et
    roquer passait pour « gagner une tour » (prise manquée)."""
    board = chess.Board("4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1", chess960=True)
    castle = chess.Move.from_uci("e1h1")
    assert board.is_castling(castle)
    assert cl.material_won(board, castle) == 0
    assert cl.material_sacrificed(board, castle) == 0
