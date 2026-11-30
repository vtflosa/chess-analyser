"""Règles des échecs pour les coups joués à la main sur l'échiquier d'analyse.

L'échiquier (chessground) n'autorise que les cases `dests` données par Python
(`legal_dests`), puis Python revalide le coup (`explore_move`). On vérifie ici, règle par
règle, ce qui doit passer et ce qui doit être refusé : pion qui recule, prise en passant,
roque, clouage, échec à la découverte, promotion, Chess960, mat et pat.
"""

import chess
import pytest

from chess_analyzer.ui.game_view import explore_move, legal_dests, play_line, promotion_moves

# nom : (FEN, chess960, coups acceptés {uci: SAN}, coups refusés)
CASES: dict[str, tuple[str, bool, dict[str, str], list[str]]] = {
    "pion : avance, double pas, prise ; jamais en arrière ni de côté": (
        "4k3/8/8/3p4/4P3/8/2P5/4K3 w - - 0 1",
        False,
        {"e4e5": "e5", "e4d5": "exd5", "c2c4": "c4", "c2c3": "c3"},
        ["e4e3", "e4f4", "e4e6", "e4f5", "c2c5", "c2b3", "c2c1", "d5d4"],
    ),
    "pion : bloqué devant lui, ne prend pas tout droit, ni en diagonale sur une case vide": (
        "4k3/8/8/8/8/2n5/2P1P3/4K3 w - - 0 1",
        False,
        {"e2e4": "e4", "e2e3": "e3"},
        ["c2c3", "c2c4", "c2d3", "c2b3"],
    ),
    "prise en passant juste après le double pas": (
        "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3",
        False,
        {"e5f6": "exf6", "e5e6": "e6"},
        ["e5d6"],  # d7-d5 n'était pas le dernier coup : trop tard
    ),
    "prise en passant interdite si elle découvre le roi (clouage sur la rangée)": (
        "8/8/8/K2pP2r/8/8/8/7k w - d6 0 1",
        False,
        {"e5e6": "e6"},
        ["e5d6"],
    ),
    "prise en passant pour parer l'échec du pion": (
        "8/8/8/2k5/3Pp3/8/8/4K3 b - d3 0 1",
        False,
        {"e4d3": "exd3"},
        ["e4e3"],  # laisse le roi en échec
    ),
    "roque des deux côtés, en deux cases ou roi sur la tour": (
        "r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 0 1",
        False,
        {"e1g1": "O-O", "e1h1": "O-O", "e1c1": "O-O-O", "e1a1": "O-O-O", "h1f1": "Rf1"},
        ["e1b1", "e1f2", "e1e3", "h1h2"],
    ),
    "pas de roque en traversant une case attaquée": (
        "r3k2r/8/8/8/8/8/5r2/R3K2R w KQkq - 0 1",
        False,
        {"e1c1": "O-O-O", "e1a1": "O-O-O"},
        ["e1g1", "e1h1", "e1f1"],
    ),
    "pas de roque en échec": (
        "r3k2r/8/8/8/8/8/4r3/R3K2R w KQkq - 0 1",
        False,
        {"e1f1": "Kf1", "e1d1": "Kd1"},
        ["e1g1", "e1h1", "e1c1", "e1a1"],
    ),
    "pas de roque si la case d'arrivée du roi est attaquée": (
        "r3k2r/8/8/8/8/8/6r1/R3K2R w KQkq - 0 1",
        False,
        {"e1c1": "O-O-O"},
        ["e1g1", "e1h1"],
    ),
    "grand roque permis quand b1 est attaquée (seul le roi compte)": (
        "r3k2r/8/8/8/8/8/1r6/R3K2R w KQkq - 0 1",
        False,
        {"e1c1": "O-O-O", "e1g1": "O-O"},
        [],
    ),
    "pas de roque avec une pièce entre le roi et la tour": (
        "r3k2r/8/8/8/8/8/8/RN2K2R w KQkq - 0 1",
        False,
        {"e1g1": "O-O"},
        ["e1c1", "e1a1"],
    ),
    "pas de roque sans le droit (roi ou tour déjà joués)": (
        "r3k2r/8/8/8/8/8/8/R3K2R w Kq - 0 1",
        False,
        {"e1g1": "O-O"},
        ["e1c1", "e1a1"],
    ),
    "pièce clouée : seulement le long du clouage": (
        "4k3/8/8/8/4r3/8/4R3/4K3 w - - 0 1",
        False,
        {"e2e3": "Re3", "e2e4": "Rxe4+"},
        ["e2d2", "e2f2", "e2a2"],
    ),
    "fou cloué en diagonale : il peut prendre le cloueur": (
        "4k3/8/8/b7/8/8/3B4/4K3 w - - 0 1",
        False,
        {"d2c3": "Bc3", "d2a5": "Bxa5"},
        ["d2e3", "d2c1", "d2e1"],
    ),
    "échec à la découverte sur le roi adverse : permis": (
        "4k3/8/8/4N3/8/8/4R3/4K3 w - - 0 1",
        False,
        {"e5d7": "Nd7+", "e5f7": "Nf7+"},
        [],
    ),
    "échec double : seul le roi bouge": (
        "4k3/8/8/8/8/5n2/3R4/r3K3 w - - 0 1",
        False,
        {"e1e2": "Ke2", "e1f2": "Kf2"},
        ["d2d1", "d2a2", "e1d1", "e1f1"],
    ),
    "en échec : parer ou prendre ; fuir dans l'axe de la tour est interdit": (
        "4k3/8/8/8/8/1N6/3PPP2/r3K3 w - - 0 1",
        False,
        {"b3a1": "Nxa1", "b3c1": "Nc1"},
        ["e2e4", "d2d4", "e1f1", "e1d1"],
    ),
    "les rois ne se touchent jamais": (
        "8/8/8/3k4/8/3K4/8/8 w - - 0 1",
        False,
        {"d3d2": "Kd2", "d3e3": "Ke3"},
        ["d3d4", "d3c4", "d3e4"],
    ),
    "promotion : dame par défaut, sous-promotion, prise en promotion": (
        "r3k2r/1P4P1/8/8/8/8/8/4K3 w kq - 0 1",
        False,
        {
            "b7b8": "b8=Q+",
            "b7b8q": "b8=Q+",
            "b7b8n": "b8=N",
            "b7b8r": "b8=R+",
            "b7b8b": "b8=B",
            "b7a8": "bxa8=Q+",
            "g7h8n": "gxh8=N",
            "g7g8": "g8=Q+",
        },
        ["b7b8k", "b7b8p", "b7c8", "e1e2q"],
    ),
    "promotion bloquée par une pièce": (
        "1n2k3/1P6/8/8/8/8/8/4K3 w - - 0 1",
        False,
        {"e1e2": "Ke2"},
        ["b7b8", "b7b8n", "b7a8", "b7c8"],
    ),
    "mat : plus aucun coup": (
        "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3",
        False,
        {},
        ["e2e3", "e1f2", "g1h3"],
    ),
    "pat : plus aucun coup": (
        "7k/5Q2/8/8/8/8/8/K7 b - - 0 1",
        False,
        {},
        ["h8g8", "h8h7", "h8g7"],
    ),
    "Chess960 : roque en posant le roi sur la tour ; b1-c1 reste un coup de roi": (
        "r4k1r/8/8/8/8/8/8/RK4R1 w GAha - 0 1",
        True,
        {"b1a1": "O-O-O", "b1g1": "O-O+", "b1c1": "Kc1"},
        ["b1d1", "b1e1"],
    ),
    "Chess960 : petit roque avec le roi déjà en g1 (seule la tour bouge)": (
        "1r4kr/8/8/8/8/8/8/1R4KR w HBhb - 0 1",
        True,
        {"g1h1": "O-O", "g1b1": "O-O-O"},
        ["g1e1"],
    ),
    "Chess960 : roque bloqué par une pièce sur le chemin du roi": (
        "r5kr/8/8/8/8/8/8/RK2N2R w HAha - 0 1",
        True,
        {"b1a1": "O-O-O"},
        ["b1h1", "b1g1"],
    ),
    "trait aux noirs : les pièces blanches ne bougent pas": (
        "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
        False,
        {"e7e5": "e5", "g8f6": "Nf6"},
        ["d2d4", "g1f3", "e4e5"],
    ),
}


def accepted_moves(board: chess.Board) -> dict[str, chess.Move]:
    """Ce que l'échiquier doit accepter : chaque coup légal (dame si la pièce manque) et,
    hors Chess960, le roque « roi sur la tour »."""
    accepted: dict[str, chess.Move] = {}
    for move in board.legal_moves:
        accepted[board.uci(move)] = move
        if move.promotion == chess.QUEEN:
            accepted[move.uci()[:4]] = move
        if not board.chess960 and board.is_castling(move):
            rook_file = 7 if chess.square_file(move.to_square) == 6 else 0
            rook = chess.square(rook_file, chess.square_rank(move.from_square))
            accepted[chess.square_name(move.from_square) + chess.square_name(rook)] = move
    return accepted


@pytest.mark.parametrize("name", list(CASES))
def test_rule(name: str) -> None:
    """Coups acceptés (avec leur SAN) et refusés, règle par règle."""
    fen, chess960, ok, refused = CASES[name]
    for uci, san in ok.items():
        assert explore_move(fen, uci, chess960)["san"] == san, uci
    for uci in refused:
        with pytest.raises(ValueError, match="Coup impossible"):
            explore_move(fen, uci, chess960)


@pytest.mark.parametrize("name", list(CASES))
def test_dests_are_exactly_the_legal_moves(name: str) -> None:
    """Cases proposées = coups légaux, ni plus ni moins ; toute autre case de départ ou
    d'arrivée est refusée, et la position obtenue est celle du coup légal."""
    fen, chess960, _, _ = CASES[name]
    board = chess.Board(fen, chess960=chess960)
    accepted = accepted_moves(board)
    want: dict[str, set[str]] = {}
    for uci in accepted:
        want.setdefault(uci[:2], set()).add(uci[2:4])
    assert {k: set(v) for k, v in legal_dests(board).items()} == want
    assert promotion_moves(board) == sorted({m.uci()[:4] for m in board.legal_moves if m.promotion})
    for origin in chess.SquareSet(board.occupied):
        for target in chess.SQUARES:
            uci = chess.square_name(origin) + chess.square_name(target)
            if uci in accepted:
                after = board.copy()
                after.push(accepted[uci])
                assert explore_move(fen, uci, chess960)["fen"] == after.fen(), uci
            else:
                with pytest.raises(ValueError):
                    explore_move(fen, uci, chess960)


def test_en_passant_removes_the_captured_pawn() -> None:
    """La prise en passant enlève le pion pris (qui n'est pas sur la case d'arrivée)."""
    ply = explore_move("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", "e5f6")
    board = chess.Board(ply["fen"])
    assert board.piece_at(chess.F6) == chess.Piece(chess.PAWN, chess.WHITE)
    assert board.piece_at(chess.F5) is None and board.piece_at(chess.E5) is None


def test_castling_moves_the_rook_and_removes_rights() -> None:
    """Le roque déplace aussi la tour ; ensuite, plus de roque pour ce camp."""
    fen = "r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 0 1"
    board = chess.Board(explore_move(fen, "e1a1")["fen"])
    assert board.piece_at(chess.C1) == chess.Piece(chess.KING, chess.WHITE)
    assert board.piece_at(chess.D1) == chess.Piece(chess.ROOK, chess.WHITE)
    assert not board.has_castling_rights(chess.WHITE) and board.has_castling_rights(chess.BLACK)
    # Une tour qui bouge fait perdre le roque de son côté seulement.
    board = chess.Board(explore_move(fen, "h1g1")["fen"])
    assert not board.has_kingside_castling_rights(chess.WHITE)
    assert board.has_queenside_castling_rights(chess.WHITE)


def test_null_move_and_garbage_are_refused() -> None:
    """« 0000 » (coup nul de l'UCI, passer son tour) et les entrées mal formées : refusés."""
    for uci in ("0000", "", "e2", "e2e4e", "z9z9", "a1a1"):
        with pytest.raises(ValueError, match="Coup impossible"):
            explore_move(chess.STARTING_FEN, uci)
    with pytest.raises(ValueError, match="Coup impossible"):
        play_line(chess.STARTING_FEN, ["e2e4", "0000"])


def test_castling_with_a_promotion_letter_is_refused() -> None:
    """Une lettre de promotion sur un roque (« e1g1q ») est refusée ; python-chess l'oublie
    et jouait le roque. Pareil en Chess960, roi en e1 comme au départ classique."""
    castle = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
    for uci in ("e1g1q", "e1g1n", "e1c1r", "e1h1b", "e1a1q", "e1g1k", "e1c1p"):
        with pytest.raises(ValueError, match="Coup impossible"):
            explore_move(castle, uci)
    with pytest.raises(ValueError, match="Coup impossible"):
        explore_move("rnbqkbnr/8/8/8/8/8/8/R3K2R w HAha - 0 1", "e1g1q", chess960=True)
    with pytest.raises(ValueError, match="Coup impossible"):
        play_line(castle, ["e1g1q"])
    assert explore_move(castle, "e1g1")["san"] == "O-O"
