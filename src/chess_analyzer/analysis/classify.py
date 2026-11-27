"""Chances de gain, précision et catégories des coups.

Formules reprises du code source de Lichess (lila et scalachess) :

- **win %** = `50 + 50 * (2 / (1 + exp(-0.00368208 * cp)) - 1)`, du point de vue du
  joueur concerné, avec `cp` borné à ±1000 ; un mat compte comme ±1000 ;
- **précision d'un coup** = `103.1668 * exp(-0.04354 * (win_avant - win_après)) - 3.1669`
  + 1 (« bonus d'incertitude » de Lichess), bornée à [0, 100], et 100 si le coup ne
  perd rien ;
- **précision de la partie** = moyenne de deux moyennes des précisions : l'une pondérée
  par la volatilité (écart type des win % sur une fenêtre glissante), l'autre harmonique ;
- **imprécision / erreur / gaffe** : perte de win % d'au moins 5 / 10 / 15 points
  (Lichess : 0,1 / 0,2 / 0,3 de « winning chances » entre -1 et 1), et règles
  particulières pour les mats (mat forcé perdu, mat adverse rendu inévitable).

Les catégories positives sont propres à Chess.com, dont l'algorithme n'est pas public :
heuristiques maison, réglables par les constantes ci-dessous.

Test manuel (analyse un coup avec Stockfish) :

    python -m chess_analyzer.analysis.classify "<FEN>" <coup en SAN ou UCI> [--depth 16]
"""

import argparse
import math
import statistics
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace

import chess

from chess_analyzer.models import (
    EngineLine,
    GameReport,
    MissKind,
    MoveCategory,
    MoveEval,
    PositionAnalysis,
    Score,
    SideReport,
)

# --- Constantes réglables ---------------------------------------------------------------

CP_CEILING = 1000  # évaluation maximale prise en compte (centipions)
WIN_MULTIPLIER = -0.00368208

INACCURACY_LOSS = 5.0  # pertes de win % (points) à partir desquelles le coup est…
MISTAKE_LOSS = 10.0
BLUNDER_LOSS = 15.0
BEST_MAX_LOSS = 1.0  # …« meilleur coup » s'il ne perd pas plus (bruit du moteur)
EXCELLENT_MAX_LOSS = 2.0
# Entre EXCELLENT_MAX_LOSS et INACCURACY_LOSS : « bon ».

# Mats (règles de Lichess) : selon l'éval en centipions de l'autre côté de la séquence.
MATE_INACCURACY_CP = 999
MATE_MISTAKE_CP = 700

# Brillant : meilleur coup + sacrifice d'au moins N points de matériel, dans une position
# pas déjà gagnante, et qui ne mène pas à une position perdante. « Pas déjà gagnante » se
# juge sur le 2e meilleur coup : l'éval avant le coup inclut déjà le sacrifice gagnant.
BRILLIANT_MIN_SACRIFICE = 2
BRILLIANT_MAX_WIN_BEFORE = 90.0
BRILLIANT_MIN_WIN_AFTER = 50.0

# Occasions manquées (marques en plus de la catégorie), si le coup perd au moins
# MISSED_MIN_LOSS points de win % :
# - prise manquée : le meilleur coup gagnait au moins MISSED_CAPTURE_MIN_GAIN points
#   de matériel (une pièce, pas un simple pion) ;
# - occasion manquée : le coup adverse précédent était une erreur ou une gaffe.
# Si les deux s'appliquent, on garde « prise manquée », la plus précise.
MISSED_MIN_LOSS = INACCURACY_LOSS
MISSED_CAPTURE_MIN_GAIN = 2

# Très bon coup : meilleur coup, alors que le 2e meilleur perdait au moins N points
# (sauf pour conclure un mat forcé, qui reste « meilleur coup »).
GREAT_MIN_GAP = 10.0

PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 0,
}


# --- Chances de gain et précision -------------------------------------------------------


def score_to_cp(score: Score, color: chess.Color = chess.WHITE) -> int:
    """Centipions du point de vue de `color`, bornés à ±`CP_CEILING` (mat = ±plafond)."""
    if score.mate is not None:
        cp = CP_CEILING if score.mate > 0 else -CP_CEILING
    else:
        assert score.cp is not None
        cp = max(-CP_CEILING, min(CP_CEILING, score.cp))
    return cp if color == chess.WHITE else -cp


def win_percent_from_cp(cp: float) -> float:
    """Chances de gain (0 à 100) pour une éval en centipions, bornée à ±`CP_CEILING`."""
    cp = max(-CP_CEILING, min(CP_CEILING, cp))
    return 50 + 50 * (2 / (1 + math.exp(WIN_MULTIPLIER * cp)) - 1)


def win_percent(score: Score, color: chess.Color) -> float:
    """Chances de gain (0 à 100) de `color` pour un score (point de vue des blancs)."""
    return win_percent_from_cp(score_to_cp(score, color))


def move_accuracy(win_before: float, win_after: float) -> float:
    """Précision d'un coup (0 à 100) d'après les win % avant et après, même camp."""
    if win_after >= win_before:
        return 100.0
    raw = 103.1668100711649 * math.exp(-0.04354415386753951 * (win_before - win_after))
    raw += -3.166924740191411 + 1  # + 1 : bonus d'incertitude de Lichess
    return max(0.0, min(100.0, raw))


def terminal_win_percent(board: chess.Board, color: chess.Color) -> float:
    """Win % de `color` dans une position où la partie est finie (mat : 0 ou 100, sinon 50)."""
    if board.is_checkmate():
        return 0.0 if board.turn == color else 100.0
    return 50.0


def game_accuracy(
    win_percents: Sequence[float], white_first: bool = True
) -> tuple[float | None, float | None]:
    """Précision de la partie pour les blancs et les noirs, méthode Lichess.

    `win_percents` : win % **des blancs** de la position initiale puis après chaque
    demi-coup (n coups → n + 1 valeurs). `white_first` vaut `False` si la partie
    commence avec les noirs au trait. Un camp sans coup a une précision `None`.
    """
    n_moves = len(win_percents) - 1
    if n_moves < 1:
        return None, None
    window = max(2, min(8, n_moves // 10))
    windows = [list(win_percents[:window])] * (min(window, len(win_percents)) - 2)
    windows += [list(win_percents[i : i + window]) for i in range(len(win_percents) - window + 1)]
    weights = [max(0.5, min(12.0, statistics.pstdev(w))) for w in windows]

    by_color: dict[bool, list[tuple[float, float]]] = {True: [], False: []}
    for i in range(n_moves):
        prev, nxt = win_percents[i], win_percents[i + 1]
        is_white = (i % 2 == 0) == white_first
        accuracy = move_accuracy(prev, nxt) if is_white else move_accuracy(100 - prev, 100 - nxt)
        by_color[is_white].append((accuracy, weights[i]))

    def color_accuracy(items: list[tuple[float, float]]) -> float | None:
        if not items:
            return None
        weighted = sum(a * w for a, w in items) / sum(w for _, w in items)
        accuracies = [a for a, _ in items]
        harmonic = statistics.harmonic_mean(accuracies)  # vaut 0 si une précision est nulle
        return (weighted + harmonic) / 2

    return color_accuracy(by_color[True]), color_accuracy(by_color[False])


# --- Catégories ---------------------------------------------------------------------------


def _exchange(board: chess.Board, move: chess.Move) -> tuple[int, int]:
    """(matériel capturé par `move`, matériel perdu ensuite sur la case), en points.

    Échange simple : après le coup, si l'adversaire peut prendre la pièce jouée et y
    gagne (pièce non défendue, ou prise par une pièce de moindre valeur), on compte la
    perte. Seules les captures légales comptent (pièces clouées exclues).
    """
    piece = board.piece_at(move.from_square)
    if piece is None:
        return 0, 0
    captured = board.piece_at(move.to_square)
    gained = (
        PIECE_VALUES[captured.piece_type] if captured else (1 if board.is_en_passant(move) else 0)
    )
    moved_value = PIECE_VALUES[move.promotion or piece.piece_type]

    after = board.copy(stack=False)
    after.push(move)
    captures = [m for m in after.legal_moves if m.to_square == move.to_square]
    if not captures:
        return gained, 0
    cheapest = min(PIECE_VALUES[after.piece_type_at(m.from_square) or chess.PAWN] for m in captures)
    defended = after.is_attacked_by(piece.color, move.to_square)
    if not defended:
        lost = moved_value
    elif cheapest < moved_value:
        lost = moved_value - cheapest
    else:
        lost = 0
    return gained, lost


def material_sacrificed(board: chess.Board, move: chess.Move) -> int:
    """Matériel donné par `move` (en points) ; 0 si le coup ne donne rien."""
    gained, lost = _exchange(board, move)
    return max(0, lost - gained)


def material_won(board: chess.Board, move: chess.Move) -> int:
    """Matériel gagné par `move` (en points) une fois l'échange joué ; 0 sinon."""
    gained, lost = _exchange(board, move)
    return max(0, gained - lost)


def _mate_judgement(before: Score, after: Score | None, color: chess.Color) -> MoveCategory | None:
    """Règles de Lichess sur les mats, du point de vue du joueur `color`."""
    before_mate = before.mate * (1 if color == chess.WHITE else -1) if before.mate else None
    if after is None:
        after_mate = None
        after_cp = 0
    else:
        after_mate = after.mate * (1 if color == chess.WHITE else -1) if after.mate else None
        after_cp = 0 if after.cp is None else (after.cp if color == chess.WHITE else -after.cp)
    before_cp = 0 if before.cp is None else (before.cp if color == chess.WHITE else -before.cp)

    if before_mate is None and after_mate is not None and after_mate < 0:
        # Mat adverse devenu inévitable.
        if before_cp < -MATE_INACCURACY_CP:
            return MoveCategory.INACCURACY
        if before_cp < -MATE_MISTAKE_CP:
            return MoveCategory.MISTAKE
        return MoveCategory.BLUNDER
    if before_mate is not None and before_mate > 0 and (after_mate is None or after_mate < 0):
        if after is None:
            return None  # partie finie : soit mat donné, soit pat (traité par la perte de win %)
        # Mat forcé perdu.
        if after_cp > MATE_INACCURACY_CP:
            return MoveCategory.INACCURACY
        if after_cp > MATE_MISTAKE_CP:
            return MoveCategory.MISTAKE
        return MoveCategory.BLUNDER
    return None


def _line_win(line: EngineLine, color: chess.Color) -> float:
    return win_percent(line.score, color)


def classify(
    board: chess.Board,
    move: chess.Move,
    before: PositionAnalysis,
    win_before: float,
    win_after: float,
    eval_after: Score | None,
) -> MoveCategory:
    """Catégorie du coup `move` joué dans `board` (position avant le coup).

    `before` : analyse de la position avant le coup (MultiPV) ; `win_before` /
    `win_after` : win % du joueur avant et après ; `eval_after` : score après le coup
    (`None` si la partie est finie).
    """
    color = board.turn
    if board.legal_moves.count() == 1:
        return MoveCategory.FORCED
    assert before.score is not None

    played_best = move.uci() == before.best_move
    loss = max(0.0, win_before - win_after)
    if played_best:
        # Le coup du moteur n'est jamais une faute : un écart vient du bruit entre profondeurs.
        loss = 0.0
    else:
        mate_category = _mate_judgement(before.score, eval_after, color)
        if mate_category is not None:
            return mate_category

    if loss >= BLUNDER_LOSS:
        return MoveCategory.BLUNDER
    if loss >= MISTAKE_LOSS:
        return MoveCategory.MISTAKE
    if loss >= INACCURACY_LOSS:
        return MoveCategory.INACCURACY

    if not (played_best or loss <= BEST_MAX_LOSS):
        return MoveCategory.EXCELLENT if loss <= EXCELLENT_MAX_LOSS else MoveCategory.GOOD

    # Chances de gain sans le sacrifice : celles du 2e meilleur coup s'il est connu.
    win_without = _line_win(before.lines[1], color) if len(before.lines) >= 2 else win_before
    if (
        material_sacrificed(board, move) >= BRILLIANT_MIN_SACRIFICE
        and win_without <= BRILLIANT_MAX_WIN_BEFORE
        and win_after >= BRILLIANT_MIN_WIN_AFTER
    ):
        return MoveCategory.BRILLIANT
    mating = before.score.mate is not None and (before.score.mate > 0) == (color == chess.WHITE)
    if (
        played_best
        and not mating  # conclure un mat forcé est simplement le meilleur coup
        and len(before.lines) >= 2
        and _line_win(before.lines[0], color) - _line_win(before.lines[1], color) >= GREAT_MIN_GAP
    ):
        return MoveCategory.GREAT
    return MoveCategory.BEST


def missed_kind(
    board: chess.Board,
    move: chess.Move,
    best_move: str,
    loss: float,
    previous: MoveEval | None,
) -> MissKind | None:
    """Occasion manquée par `move` (voir `MISSED_*`), ou `None`."""
    if move.uci() == best_move or loss < MISSED_MIN_LOSS:
        return None
    best = chess.Move.from_uci(best_move)
    took_same = board.is_capture(move) and move.to_square == best.to_square
    if not took_same and material_won(board, best) >= MISSED_CAPTURE_MIN_GAIN:
        return MissKind.CAPTURE
    if previous is not None and previous.category in (MoveCategory.MISTAKE, MoveCategory.BLUNDER):
        return MissKind.OPPORTUNITY
    return None


def evaluate_move(
    board: chess.Board,
    move: chess.Move,
    before: PositionAnalysis,
    after: PositionAnalysis,
    previous: MoveEval | None = None,
) -> MoveEval:
    """Construit le `MoveEval` du coup `move` joué dans `board`.

    `before` et `after` sont les analyses des positions avant et après le coup ;
    `previous` est le coup précédent (de l'adversaire), pour les occasions manquées.
    La position avant ne doit pas être une fin de partie.
    """
    if before.score is None or before.best_move is None:
        raise ValueError("La position avant le coup doit avoir une analyse (partie non finie)")
    color = board.turn
    win_before = win_percent(before.score, color)

    board_after = board.copy(stack=False)
    board_after.push(move)
    eval_after = after.score
    win_after = (
        win_percent(eval_after, color)
        if eval_after is not None
        else terminal_win_percent(board_after, color)
    )

    return MoveEval(
        ply=board.ply() + 1,
        san=board.san(move),
        uci=move.uci(),
        fen_before=board.fen(),
        eval_before=before.score,
        eval_after=eval_after,
        best_move=before.best_move,
        pv=before.lines[0].pv,
        win_before=win_before,
        win_after=win_after,
        accuracy=move_accuracy(win_before, win_after),
        category=classify(board, move, before, win_before, win_after, eval_after),
        missed=missed_kind(
            board, move, before.best_move, max(0.0, win_before - win_after), previous
        ),
    )


# Catégories remplacées par « coup théorique » dans le livre d'ouverture. Une erreur ou
# une gaffe reste signalée même si la ligne a un nom (gambits douteux du livre).
BOOK_REPLACES = frozenset(
    {
        MoveCategory.GREAT,
        MoveCategory.BEST,
        MoveCategory.EXCELLENT,
        MoveCategory.GOOD,
        MoveCategory.FORCED,
        MoveCategory.INACCURACY,
    }
)


def mark_book_moves(moves: Sequence[MoveEval], book_plies: int) -> list[MoveEval]:
    """Classe « coup théorique » les `book_plies` premiers coups (voir `BOOK_REPLACES`).

    La précision du coup ne change pas (formule de Lichess) ; la marque d'occasion
    manquée est retirée, puisque le coup suit la théorie.
    """
    return [
        replace(m, category=MoveCategory.BOOK, missed=None)
        if i < book_plies and m.category in BOOK_REPLACES
        else m
        for i, m in enumerate(moves)
    ]


# --- Rapport de partie ------------------------------------------------------------------


def _white_win_after(m: MoveEval) -> float:
    return m.win_after if m.is_white else 100 - m.win_after


def _cp_loss(m: MoveEval) -> int:
    """Perte en centipions (bornée) du point de vue du joueur, pour l'ACPL."""
    color = chess.WHITE if m.is_white else chess.BLACK
    before = score_to_cp(m.eval_before, color)
    if m.eval_after is not None:
        after = score_to_cp(m.eval_after, color)
    else:  # partie finie après le coup : mat donné ou nulle
        after = CP_CEILING if m.win_after == 100 else 0
    return max(0, before - after)


def build_report(moves: Sequence[MoveEval], engine_name: str, depth: int) -> GameReport:
    """Assemble le rapport : précision de la partie, ACPL et compteurs, par camp."""
    moves = tuple(moves)
    white_accuracy = black_accuracy = None
    if moves:
        first = moves[0]
        start = first.win_before if first.is_white else 100 - first.win_before
        white_accuracy, black_accuracy = game_accuracy(
            [start, *(_white_win_after(m) for m in moves)], white_first=first.is_white
        )

    def side(is_white: bool, accuracy: float | None) -> SideReport:
        own = [m for m in moves if m.is_white == is_white]
        acpl = round(statistics.fmean(_cp_loss(m) for m in own)) if own else None
        counts = dict(Counter(m.category for m in own))
        missed = dict(Counter(m.missed for m in own if m.missed is not None))
        return SideReport(accuracy, acpl, counts, missed)

    return GameReport(
        moves=moves,
        white=side(True, white_accuracy),
        black=side(False, black_accuracy),
        engine_name=engine_name,
        depth=depth,
    )


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : analyse un coup avec Stockfish et affiche sa catégorie."""
    # Import ici : le reste du module n'a pas besoin du moteur.
    from chess_analyzer.analysis.engine import EngineError, open_engine

    parser = argparse.ArgumentParser(description="Catégorie d'un coup, d'après Stockfish.")
    parser.add_argument("fen", help="position avant le coup (FEN)")
    parser.add_argument("move", help="coup joué, en SAN (Nf3) ou UCI (g1f3)")
    parser.add_argument("--depth", type=int, default=16, help="profondeur (16)")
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

    after_board = board.copy(stack=False)
    after_board.push(move)
    try:
        with open_engine() as engine:
            before = engine.analyse(board.fen(), depth=args.depth)
            after = engine.analyse(after_board.fen(), depth=args.depth)
    except (EngineError, ValueError) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    if before.score is None:
        print("Erreur : la partie est déjà finie dans cette position", file=sys.stderr)
        return 1

    m = evaluate_move(board, move, before, after)
    best = board.san(chess.Move.from_uci(m.best_move))
    after_text = m.eval_after.to_text() if m.eval_after else "fin de partie"
    print(f"{m.san}{m.category.symbol}  {m.category.label}")
    print(f"  éval : {m.eval_before.to_text()} → {after_text} (point de vue des blancs)")
    print(f"  chances de gain : {m.win_before:.1f} % → {m.win_after:.1f} %")
    print(f"  précision : {m.accuracy:.1f} %")
    print(f"  meilleur coup : {best}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
