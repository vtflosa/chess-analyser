"""Flèches de l'entraîneur : ce que le coup permet ou risque, comme la revue de Chess.com.

Dessinées sur la position **après** le coup, en plus des flèches de Stockfish (meilleurs
coups). Couleurs de Chess.com (aide « What do the colored arrows in Game Review mean ») :

- **orange**, l'idée du coup :
  - les pièces adverses menacées par la pièce jouée (non défendues, ou qui valent plus
    qu'elle) : une fourchette donne deux flèches ;
  - les attaques à la découverte (une autre pièce qui menace grâce au coup) ;
  - à défaut, une ligne ouverte pour un fou, une tour ou une dame (au moins
    `LINE_MIN_GAIN` cases gagnées) : flèche jusqu'au bout de la ligne, comme e2-e3 qui
    ouvre f1-a6 au fou ; pas après une faute (Chess.com n'y montre que la réponse) ;
- **rouge**, le danger : une pièce laissée en prise, de l'attaquant le moins cher vers elle ;
- **bleu** : après une faute (imprécision, erreur, manqué, gaffe), la meilleure réponse de
  l'adversaire.

Au plus `MAX_ARROWS` flèches, par priorité : bleu, rouge, orange. Python pur (python-chess),
testé sans moteur.

Test manuel :

    python -m chess_analyzer.coach.arrows "<FEN avant le coup>" <coup> [--reply <UCI>]
"""

import argparse
import sys

import chess

from chess_analyzer.analysis.classify import PIECE_VALUES, material_sacrificed
from chess_analyzer.coach.tactics import threat
from chess_analyzer.models import (
    FAULT_CATEGORIES,
    CoachArrow,
    CoachArrowColor,
    MoveCategory,
)

MAX_ARROWS = 3
# Cases gagnées sur une ligne pour parler de « ligne ouverte » (e2-e3 : 5 pour le fou f1).
LINE_MIN_GAIN = 3
# Catégories après lesquelles on montre la meilleure réponse de l'adversaire.
REPLY_CATEGORIES = FAULT_CATEGORIES | {MoveCategory.MISS}

_DIRECTIONS = {
    chess.BISHOP: ((1, 1), (1, -1), (-1, 1), (-1, -1)),
    chess.ROOK: ((1, 0), (-1, 0), (0, 1), (0, -1)),
    chess.QUEEN: ((1, 1), (1, -1), (-1, 1), (-1, -1), (1, 0), (-1, 0), (0, 1), (0, -1)),
}


def _ray(board: chess.Board, square: chess.Square, step: tuple[int, int]) -> list[chess.Square]:
    """Cases atteintes depuis `square` dans une direction : vides, puis la première pièce
    adverse ; une pièce du même camp arrête la ligne avant elle."""
    piece = board.piece_at(square)
    assert piece is not None
    file, rank = chess.square_file(square), chess.square_rank(square)
    reached: list[chess.Square] = []
    while True:
        file, rank = file + step[0], rank + step[1]
        if not (0 <= file < 8 and 0 <= rank < 8):
            return reached
        target = chess.square(file, rank)
        occupant = board.piece_at(target)
        if occupant is None:
            reached.append(target)
            continue
        if occupant.color != piece.color:
            reached.append(target)
        return reached


def _threats_from(
    board: chess.Board, square: chess.Square, targets: chess.SquareSet
) -> list[tuple[int, CoachArrow]]:
    """Flèches orange de la pièce en `square` vers les pièces adverses menacées de `targets`."""
    mover = board.piece_at(square)
    if mover is None:
        return []
    found = []
    for target in targets:
        piece = board.piece_at(target)
        if piece is None or piece.color == mover.color or not threat(board, square, target):
            continue
        arrow = CoachArrow(
            chess.square_name(square), chess.square_name(target), CoachArrowColor.ORANGE
        )
        found.append((PIECE_VALUES[piece.piece_type], arrow))
    return found


def idea_arrows(before: chess.Board, move: chess.Move, open_lines: bool = True) -> list[CoachArrow]:
    """Flèches orange : menaces de la pièce jouée et à la découverte, sinon (`open_lines`)
    la ligne ouverte la plus longue."""
    after = before.copy(stack=False)
    after.push(move)
    color = before.turn
    threats = _threats_from(after, move.to_square, after.attacks(move.to_square))
    for square, piece in after.piece_map().items():
        if piece.color != color or square == move.to_square or piece.piece_type not in _DIRECTIONS:
            continue
        if before.piece_at(square) != piece:  # tour du roque : déplacée, pas découverte
            continue
        new_targets = after.attacks(square) - before.attacks(square)
        threats += _threats_from(after, square, new_targets)
    if threats:
        threats.sort(key=lambda item: -item[0])
        return [arrow for _, arrow in threats]
    if not open_lines:
        return []

    best: tuple[int, chess.Square, chess.Square] | None = None
    for square, piece in after.piece_map().items():
        if piece.color != color or square == move.to_square or piece.piece_type not in _DIRECTIONS:
            continue
        if before.piece_at(square) != piece:
            continue
        for step in _DIRECTIONS[piece.piece_type]:
            reached = _ray(after, square, step)
            gain = len(reached) - len(_ray(before, square, step))
            if gain >= LINE_MIN_GAIN and (best is None or gain > best[0]):
                best = (gain, square, reached[-1])
    if best is None:
        return []
    _, origin, end = best
    return [CoachArrow(chess.square_name(origin), chess.square_name(end), CoachArrowColor.ORANGE)]


def danger_arrow(before: chess.Board, move: chess.Move) -> CoachArrow | None:
    """Flèche rouge : la pièce la plus précieuse laissée en prise par le coup (prises légales,
    donc clouages respectés), depuis l'attaquant le moins cher. La pièce jouée ne compte que
    si l'échange lui fait perdre du matériel (un échange égal n'est pas un danger)."""
    after = before.copy(stack=False)
    after.push(move)
    color = before.turn
    sacrificed = material_sacrificed(before, move) > 0
    worst: tuple[int, chess.Square, chess.Square] | None = None
    for square, piece in after.piece_map().items():
        if piece.color != color or piece.piece_type == chess.KING:
            continue
        if square == move.to_square and not sacrificed:
            continue
        attackers = [m.from_square for m in after.legal_moves if m.to_square == square]
        if not attackers:
            continue
        cheapest = min(attackers, key=lambda s: PIECE_VALUES[after.piece_type_at(s) or chess.PAWN])
        value = PIECE_VALUES[piece.piece_type]
        cheapest_value = PIECE_VALUES[after.piece_type_at(cheapest) or chess.PAWN]
        if after.is_attacked_by(color, square) and cheapest_value >= value:
            continue  # défendue, et prise par une pièce qui vaut au moins autant
        if worst is None or value > worst[0]:
            worst = (value, cheapest, square)
    if worst is None:
        return None
    _, origin, target = worst
    return CoachArrow(chess.square_name(origin), chess.square_name(target), CoachArrowColor.RED)


def coach_arrows(
    before: chess.Board,
    move: chess.Move,
    category: MoveCategory | None = None,
    reply_uci: str | None = None,
) -> list[CoachArrow]:
    """Flèches de l'entraîneur du coup `move` joué dans `before` (au plus `MAX_ARROWS`).

    `category` : catégorie du coup ; après une faute, `reply_uci` (meilleure réponse de
    l'adversaire, 1er coup de la meilleure suite de la position d'après) donne la flèche bleue.
    """
    fault = category in REPLY_CATEGORIES
    arrows: list[CoachArrow] = []
    if fault and reply_uci and len(reply_uci) >= 4:
        arrows.append(CoachArrow(reply_uci[:2], reply_uci[2:4], CoachArrowColor.BLUE))
    danger = danger_arrow(before, move)
    if danger is not None:
        arrows.append(danger)
    arrows += idea_arrows(before, move, open_lines=not fault)
    unique: list[CoachArrow] = []
    for arrow in arrows:  # une même flèche (ex. réponse = prise de la pièce en prise) : la 1re
        if all((a.orig, a.dest) != (arrow.orig, arrow.dest) for a in unique):
            unique.append(arrow)
    return unique[:MAX_ARROWS]


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : flèches de l'entraîneur d'un coup."""
    parser = argparse.ArgumentParser(description="Flèches de l'entraîneur d'un coup.")
    parser.add_argument("fen", help="position avant le coup (FEN)")
    parser.add_argument("move", help="coup joué, en SAN (e3) ou UCI (e2e3)")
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
    category = MoveCategory.MISTAKE if args.reply else None
    arrows = coach_arrows(board, move, category, args.reply)
    for arrow in arrows:
        print(f"{arrow.color:<6} {arrow.orig} → {arrow.dest}")
    if not arrows:
        print("Aucune flèche.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
