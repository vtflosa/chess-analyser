"""Préparation d'une partie pour l'affichage : toutes les positions calculées en Python.

Le JavaScript reçoit, pour chaque demi-coup, la FEN obtenue, le coup en SAN et les cases
du dernier coup : il n'a aucune règle d'échecs à connaître.
"""

from typing import Any

import chess

from chess_analyzer.analysis.game_analyzer import read_pgn
from chess_analyzer.models import Game
from chess_analyzer.ui.serialize import meta_to_dict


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
