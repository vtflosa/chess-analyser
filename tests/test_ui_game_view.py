"""Tests de la préparation d'une partie pour l'affichage."""

import json
from pathlib import Path

import chess
from conftest import GameFactory

from chess_analyzer.ui.game_view import game_view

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
    assert view["start"] == {"fen": chess.STARTING_FEN, "check": False, "turn": "white"}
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
            self, f: str, depth: int | None = None, time_s: float | None = None, multipv: int = 2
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
    assert move["symbol"] in ("?", "??")
    assert view["white"]["missed"]["missed_capture"] == 1
    json.dumps(view)
