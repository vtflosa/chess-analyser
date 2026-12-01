"""Tests de la préparation d'une partie pour l'affichage."""

import json
from pathlib import Path

import chess
import pytest
from conftest import GameFactory

from chess_analyzer.models import EngineLine, PositionAnalysis, Score
from chess_analyzer.ui.game_view import (
    end_reason,
    explore_move,
    game_view,
    legal_dests,
    material,
    position_view,
    start_clock,
)

SCHOLAR = '[Result "1-0"]\n\n1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'
CHESSCOM = Path(__file__).parent / "fixtures" / "chesscom" / "games_2026_11.json"


def test_scholars_mate(make_game: GameFactory) -> None:
    """7 demi-coups : SAN, numéros, dernier coup, échec et FEN finale."""
    view = game_view(make_game(pgn=SCHOLAR))
    plies = view["plies"]
    assert [p["san"] for p in plies] == ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"]
    assert [p["ply"] for p in plies] == list(range(1, 8))
    assert [p["move_number"] for p in plies] == [1, 1, 2, 2, 3, 3, 4]
    assert [p["is_white"] for p in plies][:2] == [True, False]
    assert plies[-1]["last_move"] == ["h5", "f7"]
    assert plies[-1]["check"] is True
    assert plies[0]["check"] is False
    assert [p["turn"] for p in plies][:2] == ["black", "white"]  # trait après le coup
    assert chess.Board(plies[-1]["fen"]).is_checkmate()
    start = view["start"]
    assert (start["fen"], start["check"], start["turn"]) == (chess.STARTING_FEN, False, "white")
    assert sum(len(d) for d in start["dests"].values()) == 20
    assert start["dests"]["g1"] == ["h3", "f3"]
    assert plies[-1]["dests"] == {}  # mat : plus aucun coup
    assert view["chess960"] is False


def test_orientation_follows_account(make_game: GameFactory) -> None:
    """L'échiquier est tourné du côté du compte ; blancs par défaut."""
    game = make_game(pgn=SCHOLAR, white="alice", black="Pionnier")
    assert game_view(game, "pionnier")["orientation"] == "black"
    assert game_view(game, "alice")["orientation"] == "white"
    assert game_view(game)["orientation"] == "white"
    assert game_view(game, "inconnu")["orientation"] == "white"


def test_custom_start_position(make_game: GameFactory) -> None:
    """Partie depuis une position : la FEN de départ est respectée, noirs au trait."""
    fen = "7k/8/5K2/8/8/8/8/6q1 b - - 0 1"
    pgn = f'[SetUp "1"]\n[FEN "{fen}"]\n[Result "0-1"]\n\n1... Qg7+ 0-1\n'
    view = game_view(make_game(pgn=pgn))
    assert view["start"]["fen"] == fen
    assert view["start"]["turn"] == "black"
    assert view["plies"][0]["is_white"] is False
    assert view["plies"][0]["san"] == "Qg7+"
    assert view["plies"][0]["check"] is True


def test_chesscom_pgn_with_clocks(make_game: GameFactory) -> None:
    """Un vrai PGN Chess.com (pendules en commentaires) est lu entièrement."""
    data = json.loads(CHESSCOM.read_text(encoding="utf-8"))["games"][0]
    view = game_view(make_game(pgn=data["pgn"]))
    assert view["plies"][0]["san"] == "e4"
    assert len(view["plies"]) > 40
    assert view["termination"] == "pionnier gagne par abandon"  # traduit
    # Pendules : temps restant du camp qui vient de jouer ([%clk]), départ d'après la cadence.
    assert view["clock_start"] == 600
    assert view["plies"][0]["clock"] == 598.7  # 1. e4 {[%clk 0:09:58.7]}
    assert all(isinstance(p["clock"], float) for p in view["plies"])


def test_no_clock_without_clk(make_game: GameFactory) -> None:
    view = game_view(make_game(pgn=SCHOLAR))
    assert all(p["clock"] is None for p in view["plies"])


def test_start_clock() -> None:
    assert start_clock("600") == 600
    assert start_clock("180+2") == 180
    assert start_clock("1/86400") is None
    assert start_clock("-") is None


def test_material() -> None:
    """Pièces prises par chaque camp et avance en points ; une promotion n'est pas une prise."""
    start = material(chess.Board())
    assert start == {"white": {"captured": [], "diff": 0}, "black": {"captured": [], "diff": 0}}
    # Les blancs ont pris un cavalier et deux pions, les noirs un fou et un pion : +1 blancs.
    board = chess.Board("r1bqkbnr/ppp2ppp/8/8/8/8/PPPP1PPP/RNBQK1NR w KQkq - 0 1")
    result = material(board)
    assert result["white"] == {"captured": ["p", "p", "n"], "diff": 1}
    assert result["black"] == {"captured": ["p", "b"], "diff": 0}
    # Pion blanc promu en dame : deux dames, sept pions ; ce n'est pas une dame prise.
    promoted = chess.Board("rnbqkbnr/pppppppp/8/8/8/8/1PPPPPPP/RNBQKBNQ w Qkq - 0 1")
    assert promoted.pieces(chess.QUEEN, chess.WHITE) and material(promoted)["black"][
        "captured"
    ] == ["r"]
    assert explore_move(chess.STARTING_FEN, "e2e4")["material"] == start


def test_view_is_json_serializable(make_game: GameFactory) -> None:
    """Tout passe en JSON (c'est ce que reçoit le JavaScript)."""
    json.dumps(game_view(make_game(pgn=SCHOLAR)))


def test_lichess_termination_is_translated(make_game: GameFactory) -> None:
    """« Normal » disparaît, « Time forfeit » est traduit, le reste est gardé tel quel."""
    for tag, expected in (("Normal", None), ("Time forfeit", "Au temps"), ("Autre", "Autre")):
        pgn = f'[Termination "{tag}"]\n[Result "1-0"]\n\n1. e4 1-0\n'
        assert game_view(make_game(pgn=pgn))["termination"] == expected


def test_analysis_view_arrows_and_markers() -> None:
    """Flèches en cases, chances de gain, catégories et prise manquée."""
    from chess_analyzer.analysis.game_analyzer import GameAnalyzer
    from chess_analyzer.models import EngineLine, PositionAnalysis, Score
    from chess_analyzer.ui.game_view import analysis_view

    # Cavalier noir en prise en e5 ; les blancs jouent a3 au lieu de Nxe5.
    fen = "rnbqkb1r/pppppppp/8/4n3/3P4/5N2/PPP1PPPP/RNBQKB1R w KQkq - 0 1"
    after = "rnbqkb1r/pppppppp/8/4n3/3P4/P4N2/1PP1PPPP/RNBQKB1R b KQkq - 0 1"
    pgn = f'[SetUp "1"]\n[FEN "{fen}"]\n[Result "*"]\n\n1. a3 *\n'

    class Engine:
        name = "test"

        def analyse(
            self,
            f: str,
            depth: int | None = None,
            time_s: float | None = None,
            multipv: int = 2,
            chess960: bool = False,
        ) -> PositionAnalysis:
            lines = {
                fen: (
                    EngineLine(1, Score(cp=300), ("f3e5",), 10),
                    EngineLine(2, Score(cp=40), ("d4e5",), 10),
                ),
                after: (EngineLine(1, Score(cp=0), ("e5f3",), 10),),
            }[f]
            return PositionAnalysis(f, 10, "test", lines)

    view = analysis_view(GameAnalyzer(Engine()).analyse_pgn_detailed(pgn))
    first = view["positions"][0]
    assert [(a["orig"], a["dest"], a["rank"]) for a in first["arrows"]] == [
        ("f3", "e5", 1),
        ("d4", "e5", 2),
    ]
    assert first["arrows"][0]["width"] == 1.0
    assert first["arrows"][1]["width"] < 1.0 and first["arrows"][1]["opacity"] < 1.0
    assert first["best_line"].startswith("1. Nxe5")
    assert first["win_white"] > 70
    move = view["moves"][0]
    assert move["missed"] == "missed_capture" and move["missed_label"] == "Prise manquée"
    assert move["best_move_san"] == "Nxe5" and move["best_gain"] == 3
    assert move["category"] == "miss" and move["symbol"] == "✗"  # Manqué, gravité gardée
    assert move["fault"] in ("mistake", "blunder")
    assert view["white"]["missed"]["missed_capture"] == 1
    json.dumps(view)


# --- Échiquier d'analyse -------------------------------------------------------------------

# Cavalier blanc d3 cloué par la tour noire d8 sur le roi d1.
PINNED = "3r3k/8/8/8/8/3N4/8/3K4 w - - 0 1"


def test_pinned_piece_has_no_destination() -> None:
    """Pièce clouée : aucune case ; le roi ne peut pas aller sur une case attaquée."""
    dests = legal_dests(chess.Board(PINNED))
    assert "d3" not in dests
    assert sorted(dests["d1"]) == ["c1", "c2", "d2", "e1", "e2"]  # d2 couvert par le cavalier


def test_only_moves_that_parry_check() -> None:
    """Roi en échec (tour a1) : seules les parades, le cavalier qui prend ou s'interpose."""
    dests = legal_dests(chess.Board("7k/8/8/8/8/1N6/3PPP2/r3K3 w - - 0 1"))
    assert {sq: sorted(d) for sq, d in dests.items()} == {"b3": ["a1", "c1"]}


def test_explore_move_legal_and_illegal() -> None:
    """Coup légal : nouvelle position ; illégal ou pièce clouée : refusé en français."""
    ply = explore_move(chess.STARTING_FEN, "e2e4")
    assert (ply["san"], ply["ply"], ply["move_number"], ply["is_white"]) == ("e4", 1, 1, True)
    assert ply["turn"] == "black" and ply["last_move"] == ["e2", "e4"]
    assert ply["fen"].startswith("rnbqkbnr/pppppppp/8/8/4P3/")
    assert "e7" in ply["dests"]
    with pytest.raises(ValueError, match="Coup impossible"):
        explore_move(chess.STARTING_FEN, "e2e5")
    with pytest.raises(ValueError, match="Coup impossible"):
        explore_move(PINNED, "d3e5")
    with pytest.raises(ValueError, match="Coup impossible"):
        explore_move(chess.STARTING_FEN, "zz")
    with pytest.raises(ValueError, match="Position invalide"):
        explore_move("pas une fen", "e2e4")


def test_explore_move_promotion_and_castling() -> None:
    """Promotion en dame par défaut ; roque « deux cases » ou « roi sur la tour »."""
    ply = explore_move("8/4P2k/8/8/8/8/8/K7 w - - 0 1", "e7e8")
    assert ply["san"] == "e8=Q" and ply["uci"] == "e7e8q"
    assert explore_move("8/4P2k/8/8/8/8/8/K7 w - - 0 1", "e7e8n")["san"] == "e8=N"
    castle = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
    for uci in ("e1g1", "e1h1"):
        ply = explore_move(castle, uci)
        assert ply["san"] == "O-O"
        assert ply["fen"].startswith("r3k2r/8/8/8/8/8/8/R4RK1 b")
    dests = legal_dests(chess.Board(castle))
    assert "g1" in dests["e1"] and "c1" in dests["e1"]
    assert dests["e1"].count("g1") == 1
    # roque aussi en posant le roi sur la tour (comme Lichess)
    assert "h1" in dests["e1"] and "a1" in dests["e1"]
    assert explore_move(castle, "e1a1")["san"] == "O-O-O"
    # sans droit de roque, la case de la tour n'est pas proposée
    assert "h1" not in legal_dests(chess.Board("r3k2r/8/8/8/8/8/8/R3K2R w - - 0 1"))["e1"]


def test_promotion_moves_are_listed() -> None:
    """Coups de promotion (sans la pièce) pour proposer le choix ; prise en promotion comprise."""
    ply = explore_move("3r3k/4P3/8/8/8/8/8/K7 b - - 0 1", "h8g8")
    assert ply["promotions"] == ["e7d8", "e7e8"]
    assert explore_move("3r3k/4P3/8/8/8/8/8/K7 w - - 0 1", "e7d8r")["san"] == "exd8=R+"
    assert explore_move(chess.STARTING_FEN, "e2e4")["promotions"] == []


def test_explore_move_number_from_fen() -> None:
    """Numéro de coup et demi-coup déduits de la FEN (coup 12 des noirs : 24e demi-coup)."""
    fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 12"
    ply = explore_move(fen, "e7e5")
    assert (ply["move_number"], ply["is_white"], ply["ply"]) == (12, False, 24)


def test_position_view() -> None:
    """Flèches et meilleure suite d'une position ; position matée : résultat, sans flèche."""
    line = EngineLine(1, Score(cp=30), ("e2e4", "e7e5"), 16)
    view = position_view(PositionAnalysis(chess.STARTING_FEN, 16, "test", (line,)))
    assert view["eval"] == "+0.30" and view["best_line"] == "1. e4 e5"
    assert view["lines"] == [{"eval": "+0.30", "line": "1. e4 e5"}]
    assert view["arrows"][0]["orig"] == "e2" and view["arrows"][0]["dest"] == "e4"
    mate = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"
    view = position_view(PositionAnalysis(mate, 0, "test", ()))
    assert (view["eval"], view["arrows"], view["win_white"]) == ("0-1", [], 0.0)
    assert view["lines"] == [] and view["end"] == "échec et mat"
    stalemate = position_view(PositionAnalysis("7k/5Q2/8/8/8/8/8/K7 b - - 0 1", 0, "test", ()))
    assert (stalemate["eval"], stalemate["end"]) == ("½-½", "pat (nulle)")


def test_end_reason() -> None:
    """Fin de partie dite en français ; `None` tant que la partie continue."""
    assert end_reason(chess.Board()) is None
    assert end_reason(chess.Board("8/8/8/3k4/8/3K4/8/8 w - - 0 1")).startswith("matériel")
    assert end_reason(chess.Board("8/8/8/3k4/8/3KB3/8/8 w - - 0 1")).startswith("matériel")
    assert end_reason(chess.Board("8/8/8/3k4/8/3KR3/8/8 w - - 150 90")) == (
        "règle des 75 coups (nulle)"
    )
