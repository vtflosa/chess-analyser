"""Préparation d'une partie pour l'affichage : toutes les positions calculées en Python.

Le JavaScript reçoit, pour chaque demi-coup, la FEN obtenue, le coup en SAN et les cases
du dernier coup : il n'a aucune règle d'échecs à connaître.
"""

from typing import Any

import chess

from chess_analyzer.analysis.arrows import best_move_arrows
from chess_analyzer.analysis.classify import material_won, terminal_win_percent, win_percent
from chess_analyzer.analysis.game_analyzer import read_pgn
from chess_analyzer.models import Game, GameAnalysis
from chess_analyzer.ui.serialize import meta_to_dict, side_to_dict


def game_view(game: Game, username: str | None = None) -> dict[str, Any]:
    """Positions et coups d'une partie, prêts à afficher.

    `orientation` est la couleur jouée par `username` (blancs par défaut). La position
    de départ respecte les balises `FEN`/`SetUp` et le Chess960.
    """
    parsed = read_pgn(game.pgn)
    board = parsed.board()
    start = {
        "fen": board.fen(),
        "check": board.is_check(),
        "turn": "white" if board.turn == chess.WHITE else "black",
    }
    plies: list[dict[str, Any]] = []
    for move in parsed.mainline_moves():
        is_white = board.turn == chess.WHITE
        move_number = board.fullmove_number
        san = board.san(move)
        board.push(move)
        plies.append(
            {
                "ply": len(plies) + 1,
                "move_number": move_number,
                "is_white": is_white,
                "san": san,
                "uci": move.uci(),
                "fen": board.fen(),
                "last_move": [
                    chess.square_name(move.from_square),
                    chess.square_name(move.to_square),
                ],
                "check": board.is_check(),
                "turn": "white" if board.turn == chess.WHITE else "black",
            }
        )
    color = game.meta.color_of(username) if username else None
    return {
        "meta": meta_to_dict(game.meta),
        "start": start,
        "plies": plies,
        "orientation": color or "white",
        "chess960": board.chess960,
        "termination": _termination(parsed.headers.get("Termination")),
    }


# Balise PGN `Termination` de Lichess, traduite ; « Normal » n'apporte rien.
_LICHESS_TERMINATIONS = {
    "Normal": None,
    "Time forfeit": "Au temps",
    "Abandoned": "Abandon",
    "Rules infraction": "Infraction aux règles",
    "Unterminated": "Non terminée",
}


def _termination(value: str | None) -> str | None:
    """Fin de partie lisible : traduite pour Lichess, telle quelle pour Chess.com."""
    if value is None:
        return None
    return _LICHESS_TERMINATIONS.get(value, value)


def analysis_view(analysis: GameAnalysis, chess960: bool = False) -> dict[str, Any]:
    """Analyse d'une partie prête à afficher (graphique, barre, flèches, explications).

    - `positions[i]` (i = 0 à n) : `win_white` (0 à 100), `eval` (texte), `arrows`
      (`orig`, `dest`, `width`, `opacity`, `rank`), `best_line` (SAN) ;
    - `moves[i]` : demi-coup i + 1 avec catégorie, précision, occasion manquée,
      meilleur coup en SAN, chances de gain avant/après (du point de vue du joueur) ;
    - `white` / `black` : bilan de chaque camp.
    """
    positions = []
    for position in analysis.positions:
        board = chess.Board(position.fen, chess960=chess960)
        if position.score is not None:
            win_white = win_percent(position.score, chess.WHITE)
            text = position.score.to_text()
            best_line = board.variation_san(
                [chess.Move.from_uci(u) for u in position.lines[0].pv[:6]]
            )
        else:
            win_white = terminal_win_percent(board, chess.WHITE)
            text = board.result(claim_draw=False).replace("1/2-1/2", "½-½")
            best_line = ""
        positions.append(
            {
                "win_white": round(win_white, 2),
                "eval": text,
                "best_line": best_line,
                "arrows": [
                    {
                        "orig": arrow.uci[:2],
                        "dest": arrow.uci[2:4],
                        "width": arrow.width,
                        "opacity": arrow.opacity,
                        "rank": arrow.rank,
                    }
                    for arrow in best_move_arrows(position)
                ],
            }
        )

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
