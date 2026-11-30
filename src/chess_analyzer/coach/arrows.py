"""Flèches de l'entraîneur d'un coup, comme la revue de Chess.com.

Dessinées sur la position **après** le coup :

- coup sans faute : **orange**, l'idée du coup, c'est-à-dire ce qu'il permet ensuite au camp
  qui l'a joué (fourchette, coup suivant gagnant, pièce libérée vers sa case de
  développement, pion passé vers la promotion, colonne ouverte…), calculée par
  `coach/ideas.py` avec la phrase qui l'explique ; jamais un coup adverse ;
- faute (imprécision, erreur, manqué, gaffe) : **verte**, le coup qu'il fallait jouer, et
  **réponse** (`REPLY`), la meilleure réponse adverse, dessinée en rouge si la faute est celle
  du joueur qui regarde, en bleu si c'est celle de son adversaire (choix de l'affichage).

Python pur (python-chess), testé sans moteur.

Test manuel :

    python -m chess_analyzer.coach.arrows "<FEN avant le coup>" <coup> [--best <UCI>] [--reply <UCI>]
"""

import argparse
import sys

import chess

from chess_analyzer.coach.ideas import MAX_ARROWS, move_text
from chess_analyzer.models import CoachArrow, MoveCategory

__all__ = ["MAX_ARROWS", "coach_arrows", "main"]


def coach_arrows(
    before: chess.Board,
    move: chess.Move,
    category: MoveCategory | None = None,
    reply_uci: str | None = None,
    best_uci: str | None = None,
    recapture_square: chess.Square | None = None,
) -> list[CoachArrow]:
    """Flèches de l'entraîneur du coup `move` joué dans `before` (au plus `MAX_ARROWS` orange).

    `category` : catégorie du coup (`None` : pas une faute) ; après une faute, `best_uci`
    (meilleur coup de la position d'avant) donne la flèche verte et `reply_uci` (meilleure
    réponse adverse) la flèche de réponse.
    """
    return list(
        move_text(
            before,
            move,
            category or MoveCategory.BEST,
            best_uci,
            reply_uci,
            recapture_square=recapture_square,
        ).arrows
    )


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : flèches de l'entraîneur d'un coup."""
    parser = argparse.ArgumentParser(description="Flèches de l'entraîneur d'un coup.")
    parser.add_argument("fen", help="position avant le coup (FEN)")
    parser.add_argument("move", help="coup joué, en SAN (e3) ou UCI (e2e3)")
    parser.add_argument("--best", help="meilleur coup de la position d'avant (UCI) : une faute")
    parser.add_argument("--reply", help="meilleure réponse de l'adversaire (UCI), après une faute")
    args = parser.parse_args(argv)
    try:
        board = chess.Board(args.fen)
        try:
            move = board.parse_san(args.move)
        except ValueError:
            move = board.parse_uci(args.move)
    except ValueError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    category = MoveCategory.MISTAKE if args.best or args.reply else None
    arrows = coach_arrows(board, move, category, args.reply, args.best)
    for arrow in arrows:
        print(f"{arrow.color:<6} {arrow.orig} → {arrow.dest}")
    if not arrows:
        print("Aucune flèche.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
