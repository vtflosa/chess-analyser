"""Faits tactiques calculés pour le coach : pièces menacées, pièces en prise, bilan matériel.

Les petits LLM paraphrasent les faits du moteur sans voir la tactique (comparaison du
27/11/2026 : seul Claude expliquait la fourchette e4-e5 sur un fou et un cavalier). On leur
donne donc, en clair et calculés par python-chess, les faits qui expliquent un coup :

- `threats_text` : ce qu'une pièce attaque juste après son coup (pièces non défendues ou qui
  valent plus que l'attaquant) ; « attaque double » si deux pièces sont menacées à la fois ;
- `hanging_text` : les pièces d'un camp laissées en prise (non défendues, ou attaquées par une
  pièce de moindre valeur) ;
- `material_text` : le bilan des prises le long d'une suite du moteur (« les noirs prennent une
  tour ; les blancs prennent un fou et un pion : +1 pour les noirs »).

Valeurs : pion 1, cavalier et fou 3, tour 5, dame 9 (`classify.PIECE_VALUES`). Le roi n'est
jamais compté comme menacé (l'échec est déjà dit par `describe_move`).
"""

from collections import Counter
from collections.abc import Sequence

import chess

from chess_analyzer.analysis.classify import PIECE_VALUES

# Longueur des suites résumées (comme `prompt.BEST_LINE_PLIES`), prolongée tant que le
# dernier coup est une prise (sinon on couperait un échange au milieu), jusqu'à `MAX_PLIES`.
LINE_PLIES = 6
MAX_PLIES = 10

_NAMES = {
    chess.PAWN: ("pion", "m"),
    chess.KNIGHT: ("cavalier", "m"),
    chess.BISHOP: ("fou", "m"),
    chess.ROOK: ("tour", "f"),
    chess.QUEEN: ("dame", "f"),
    chess.KING: ("roi", "m"),
}
_NUMBERS = {2: "deux", 3: "trois", 4: "quatre", 5: "cinq", 6: "six", 7: "sept", 8: "huit"}


def _side(color: chess.Color) -> str:
    return "les blancs" if color == chess.WHITE else "les noirs"


def _piece_on(piece: chess.Piece, square: chess.Square) -> str:
    """« le fou noir en d6 », « la tour blanche en e8 »."""
    name, gender = _NAMES[piece.piece_type]
    white = piece.color == chess.WHITE
    color = ("blanche" if white else "noire") if gender == "f" else ("blanc" if white else "noir")
    article = "la" if gender == "f" else "le"
    return f"{article} {name} {color} en {chess.square_name(square)}"


def _count(piece_type: chess.PieceType, n: int) -> str:
    """« une tour », « deux pions »."""
    name, gender = _NAMES[piece_type]
    if n == 1:
        return f"{'une' if gender == 'f' else 'un'} {name}"
    return f"{_NUMBERS.get(n, str(n))} {name}s"


def _join(items: Sequence[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " et " + items[-1]


def _of(piece_type: chess.PieceType) -> str:
    """« le pion », « la tour »."""
    name, gender = _NAMES[piece_type]
    return f"{'la' if gender == 'f' else 'le'} {name}"


def _undefended(piece_type: chess.PieceType) -> str:
    return "non défendue" if _NAMES[piece_type][1] == "f" else "non défendu"


def _threat(board: chess.Board, attacker: chess.Square, target: chess.Square) -> str | None:
    """Pourquoi la pièce en `target` est menacée par celle en `attacker` (ou `None`)."""
    piece = board.piece_at(target)
    by = board.piece_at(attacker)
    if piece is None or by is None or piece.piece_type == chess.KING:
        return None
    if not board.is_attacked_by(piece.color, target):
        return _undefended(piece.piece_type)
    if PIECE_VALUES[piece.piece_type] > PIECE_VALUES[by.piece_type]:
        return f"vaut plus que {_of(by.piece_type)}"
    return None


def threats_text(board: chess.Board, move: chess.Move) -> str:
    """Pièces adverses menacées par la pièce qui vient de jouer `move` (position avant).

    Ex. « le pion blanc en e5 attaque le fou noir en d6 (vaut plus que le pion) et le cavalier
    noir en f6 (vaut plus que le pion) : attaque double ». Vide si rien n'est menacé.
    """
    after = board.copy(stack=False)
    after.push(move)
    square = move.to_square
    mover = after.piece_at(square)
    if mover is None:
        return ""
    threatened = []
    for target in after.attacks(square):
        piece = after.piece_at(target)
        if piece is None or piece.color == mover.color:
            continue
        reason = _threat(after, square, target)
        if reason:
            label = f"{_piece_on(piece, target)} ({reason})"
            threatened.append((PIECE_VALUES[piece.piece_type], label))
    if not threatened:
        return ""
    threatened.sort(reverse=True)
    text = f"{_piece_on(mover, square)} attaque {_join([t for _, t in threatened])}"
    if len(threatened) >= 2:
        text += " : attaque double, deux pièces menacées à la fois"
    return text


def hanging_text(board: chess.Board, color: chess.Color) -> str:
    """Pièces de `color` en prise dans `board` : attaquées et non défendues, ou attaquées par une
    pièce de moindre valeur (prises légales seulement, donc clouages respectés si c'est au camp
    adverse de jouer). Vide si aucune."""
    hanging = []
    for square, piece in board.piece_map().items():
        if piece.color != color or piece.piece_type == chess.KING:
            continue
        attackers = [board.piece_at(a) for a in board.attackers(not color, square)]
        if board.turn != color:  # au camp adverse de jouer : prises légales seulement (clouages)
            legal = {m.from_square for m in board.legal_moves if m.to_square == square}
            attackers = [board.piece_at(a) for a in legal]
        values = [PIECE_VALUES[a.piece_type] for a in attackers if a is not None]
        if not values:
            continue
        if not board.is_attacked_by(color, square):
            reason = _undefended(piece.piece_type)
        elif min(values) < PIECE_VALUES[piece.piece_type]:
            feminine = _NAMES[piece.piece_type][1] == "f"
            reason = f"attaqué{'e' if feminine else ''} par une pièce de moindre valeur"
        else:
            continue
        hanging.append((PIECE_VALUES[piece.piece_type], f"{_piece_on(piece, square)} ({reason})"))
    hanging.sort(reverse=True)
    return _join([t for _, t in hanging]) if hanging else ""


def line_moves(board: chess.Board, pv: Sequence[str]) -> list[chess.Move]:
    """Suite à résumer : `LINE_PLIES` demi-coups, puis seulement les reprises (une prise qui
    répond à une prise), pour ne pas couper un échange au milieu ; au plus `MAX_PLIES`."""
    moves: list[chess.Move] = []
    current = board.copy(stack=False)
    last_capture = False
    for uci in pv[:MAX_PLIES]:
        move = chess.Move.from_uci(uci)
        if move not in current.legal_moves:
            break
        capture = current.is_capture(move)
        if len(moves) >= LINE_PLIES and not (last_capture and capture):
            break
        last_capture = capture
        moves.append(move)
        current.push(move)
    return moves


def material_text(board: chess.Board, pv: Sequence[str]) -> str:
    """Bilan des prises le long de la suite `pv` (UCI) jouée depuis `board`.

    Ex. « les noirs prennent une tour ; les blancs prennent un fou et un pion : +1 pour les
    noirs ». Vide si la suite ne prend rien.
    """
    taken: dict[chess.Color, Counter[chess.PieceType]] = {
        chess.WHITE: Counter(),
        chess.BLACK: Counter(),
    }
    promoted: dict[chess.Color, list[chess.PieceType]] = {chess.WHITE: [], chess.BLACK: []}
    current = board.copy(stack=False)
    for move in line_moves(board, pv):
        mover = current.turn
        if current.is_en_passant(move):
            taken[mover][chess.PAWN] += 1
        elif (captured := current.piece_at(move.to_square)) is not None and captured.color != mover:
            taken[mover][captured.piece_type] += 1
        if move.promotion:
            promoted[mover].append(move.promotion)
        current.push(move)
    if not any(taken.values()) and not any(promoted.values()):
        return ""
    parts = []
    gain = {}
    for color in (board.turn, not board.turn):  # le camp au trait d'abord
        pieces = sorted(taken[color].items(), key=lambda item: -PIECE_VALUES[item[0]])
        if pieces:
            parts.append(f"{_side(color)} prennent {_join([_count(t, n) for t, n in pieces])}")
        for piece_type in promoted[color]:
            parts.append(f"un pion {'blanc' if color else 'noir'} devient {_count(piece_type, 1)}")
        gain[color] = sum(PIECE_VALUES[t] * n for t, n in taken[color].items()) + sum(
            PIECE_VALUES[t] - 1 for t in promoted[color]
        )
    net = gain[chess.WHITE] - gain[chess.BLACK]
    verdict = (
        "matériel égal au bout de la suite"
        if net == 0
        else f"+{abs(net)} pour {_side(chess.WHITE if net > 0 else chess.BLACK)}"
    )
    return f"{' ; '.join(parts)} : {verdict}"
