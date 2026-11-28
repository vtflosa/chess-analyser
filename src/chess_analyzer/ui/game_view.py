"""Préparation d'une partie pour l'affichage : toutes les positions calculées en Python.

Le JavaScript reçoit, pour chaque demi-coup, la FEN obtenue, le coup en SAN, les cases
du dernier coup et les cases atteignables par chaque pièce (`dests`, pour l'échiquier
d'analyse) : il n'a aucune règle d'échecs à connaître. Un coup joué à la main est validé
ici (`explore_move`).
"""

from typing import Any

import chess

from chess_analyzer.analysis.arrows import DEFAULT_ARROWS, best_move_arrows
from chess_analyzer.analysis.classify import material_won, terminal_win_percent, win_percent
from chess_analyzer.analysis.game_analyzer import read_pgn
from chess_analyzer.models import Game, GameAnalysis, PositionAnalysis
from chess_analyzer.translate import termination_fr
from chess_analyzer.ui.serialize import meta_to_dict, side_to_dict


def legal_dests(board: chess.Board) -> dict[str, list[str]]:
    """Cases d'arrivée légales de chaque pièce du camp au trait : `{"g1": ["f3", "h3"], …}`.

    Calculées par python-chess : une pièce clouée ou un coup qui laisse le roi en échec n'y
    figurent pas. Le roque est donné « roi de deux cases » (e1 → g1) hors Chess960.
    """
    dests: dict[str, list[str]] = {}
    for move in board.legal_moves:
        target = chess.square_name(move.to_square)
        squares = dests.setdefault(chess.square_name(move.from_square), [])
        if target not in squares:  # promotions : une seule case pour les 4 pièces
            squares.append(target)
    return dests


def board_state(board: chess.Board) -> dict[str, Any]:
    """Position à afficher : FEN, échec, trait et cases atteignables (`legal_dests`)."""
    return {
        "fen": board.fen(),
        "check": board.is_check(),
        "turn": "white" if board.turn == chess.WHITE else "black",
        "dests": legal_dests(board),
    }


def ply_dict(board: chess.Board, move: chess.Move, ply: int) -> dict[str, Any]:
    """Joue `move` sur `board` et décrit le demi-coup n° `ply` et la position obtenue."""
    is_white = board.turn == chess.WHITE
    move_number = board.fullmove_number
    san = board.san(move)
    board.push(move)
    return {
        "ply": ply,
        "move_number": move_number,
        "is_white": is_white,
        "san": san,
        "uci": move.uci(),
        "last_move": [chess.square_name(move.from_square), chess.square_name(move.to_square)],
    } | board_state(board)


def explore_move(fen: str, uci: str, chess960: bool = False) -> dict[str, Any]:
    """Coup joué à la main sur l'échiquier d'analyse : la position obtenue (`ply_dict`).

    Un pion qui atteint la dernière rangée sans pièce choisie devient une dame. Coup
    illégal (règles, pièce clouée, roi laissé en échec) : `ValueError` en français.
    """
    try:
        board = chess.Board(fen, chess960=chess960)
    except ValueError as exc:
        raise ValueError(f"Position invalide : {fen}") from exc
    try:
        move = chess.Move.from_uci(uci)
    except ValueError as exc:
        raise ValueError(f"Coup impossible : {uci}") from exc
    piece = board.piece_at(move.from_square)
    last_rank = chess.square_rank(move.to_square) in (0, 7)
    if piece and piece.piece_type == chess.PAWN and last_rank and not move.promotion:
        uci += "q"
    try:
        move = board.parse_uci(uci)  # accepte aussi le roque « roi sur la tour »
    except ValueError as exc:  # IllegalMoveError, InvalidMoveError
        raise ValueError(f"Coup impossible : {uci[:4]}") from exc
    return ply_dict(board, move, board.ply() + 1)


def position_view(
    position: PositionAnalysis, chess960: bool = False, arrows: int = DEFAULT_ARROWS
) -> dict[str, Any]:
    """Analyse d'une position prête à afficher.

    `win_white`, `eval`, `best_line` (SAN), `arrows` (`arrows` flèches, 1 à 3) et `lines` :
    chaque ligne du moteur `{eval, line}` (évaluation et 6 demi-coups en SAN).
    """
    board = chess.Board(position.fen, chess960=chess960)

    def san(pv: tuple[str, ...]) -> str:
        return board.variation_san([chess.Move.from_uci(u) for u in pv[:6]])

    if position.score is not None:
        win_white = win_percent(position.score, chess.WHITE)
        text = position.score.to_text()
        best_line = san(position.lines[0].pv)
    else:
        win_white = terminal_win_percent(board, chess.WHITE)
        text = board.result(claim_draw=False).replace("1/2-1/2", "½-½")
        best_line = ""
    return {
        "win_white": round(win_white, 2),
        "eval": text,
        "best_line": best_line,
        "lines": [{"eval": line.score.to_text(), "line": san(line.pv)} for line in position.lines],
        "arrows": [
            {
                "orig": arrow.uci[:2],
                "dest": arrow.uci[2:4],
                "width": arrow.width,
                "opacity": arrow.opacity,
                "rank": arrow.rank,
            }
            for arrow in best_move_arrows(position, arrows)
        ],
    }


def game_view(game: Game, username: str | None = None) -> dict[str, Any]:
    """Positions et coups d'une partie, prêts à afficher.

    `orientation` est la couleur jouée par `username` (blancs par défaut). La position
    de départ respecte les balises `FEN`/`SetUp` et le Chess960.
    """
    parsed = read_pgn(game.pgn)
    board = parsed.board()
    start = board_state(board)
    plies = [ply_dict(board, move, ply) for ply, move in enumerate(parsed.mainline_moves(), 1)]
    color = game.meta.color_of(username) if username else None
    return {
        "meta": meta_to_dict(game.meta),
        "start": start,
        "plies": plies,
        "orientation": color or "white",
        "chess960": board.chess960,
        "termination": termination_fr(parsed.headers.get("Termination")),
    }


def analysis_view(analysis: GameAnalysis, chess960: bool = False) -> dict[str, Any]:
    """Analyse d'une partie prête à afficher (graphique, barre, flèches, explications).

    - `positions[i]` (i = 0 à n) : `win_white` (0 à 100), `eval` (texte), `arrows`
      (`orig`, `dest`, `width`, `opacity`, `rank`), `best_line` (SAN) ;
    - `moves[i]` : demi-coup i + 1 avec catégorie, précision, occasion manquée,
      meilleur coup en SAN, chances de gain avant/après (du point de vue du joueur) ;
    - `white` / `black` : bilan de chaque camp.
    """
    positions = [position_view(p, chess960) for p in analysis.positions]

    moves = []
    for m in analysis.report.moves:
        board = chess.Board(m.fen_before, chess960=chess960)
        best = chess.Move.from_uci(m.best_move)
        moves.append(
            {
                "ply": m.ply,
                "is_white": m.is_white,
                "category": str(m.category),
                "category_label": m.category.label,
                "symbol": m.category.symbol,
                "missed": str(m.missed) if m.missed else None,
                "missed_label": m.missed.label if m.missed else None,
                "accuracy": round(m.accuracy, 1),
                "win_before": round(m.win_before, 1),
                "win_after": round(m.win_after, 1),
                "win_loss": round(m.win_loss, 1),
                "best_move_san": board.san(best),
                "best_gain": material_won(board, best),
            }
        )

    report = analysis.report
    return {
        "engine": report.engine_name,
        "depth": report.depth,
        "white": side_to_dict(report.white),
        "black": side_to_dict(report.black),
        "positions": positions,
        "moves": moves,
    }
