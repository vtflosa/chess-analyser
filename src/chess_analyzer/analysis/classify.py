"""Chances de gain, précision et catégories des coups.

Formules reprises du code source de Lichess (lila et scalachess) :

- **win %** = `50 + 50 * (2 / (1 + exp(-0.00368208 * cp)) - 1)`, du point de vue du
  joueur concerné, avec `cp` borné à ±1000 ; un mat compte comme ±1000 ;
- **précision d'un coup** = `103.1668 * exp(-0.04354 * (win_avant - win_après)) - 3.1669`
  + 1 (« bonus d'incertitude » de Lichess), bornée à [0, 100], et 100 si le coup ne
  perd rien ;
- **précision de la partie** = moyenne de deux moyennes des précisions : l'une pondérée
  par la volatilité (écart type des win % sur une fenêtre glissante), l'autre harmonique.

La précision, le graphique et la barre d'évaluation gardent le win % de Lichess. Les
**catégories** suivent Chess.com (« Classification V2 », points attendus selon l'Elo,
choix de Florian) :

- **chances de gain selon l'Elo** (`expected_points`) : la formule de Lichess avec une pente
  `k(elo)` (`WIN_SLOPES`), calée sur les bilans de Chess.com ; une même perte d'évaluation
  coûte un peu moins à un débutant. Sans Elo : la pente de Lichess (joueurs à 2300) ;
- **meilleur** : le coup du moteur seulement (un autre coup qui ne perd rien est « très
  bien », comme chez Chess.com) ;
- **imprécision / erreur / gaffe** : perte d'au moins 5 / 10 / 20 points (seuils de
  Chess.com : 0,05 / 0,10 / 0,20 point attendu), et règles de Lichess pour les mats (mat
  forcé perdu, mat adverse rendu inévitable) ;
- **manqué** : une faute (imprécision, erreur ou gaffe) qui laisse passer une prise ou la
  punition d'une faute adverse ; sa gravité est gardée (`MoveEval.fault`).

Les catégories positives (brillant, excellent, très bien) ne sont pas publiées par
Chess.com : heuristiques maison, réglables par les constantes ci-dessous.

Test manuel (analyse un coup avec Stockfish) :

    python -m chess_analyzer.analysis.classify "<FEN>" <coup en SAN ou UCI> [--depth 16] [--elo 600]
"""

import argparse
import itertools
import math
import statistics
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace

import chess

from chess_analyzer.models import (
    FAULT_CATEGORIES,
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

# Version des règles de classement : un résumé en base d'une version inférieure est remis
# dans la file de l'analyse d'arrière-plan (1 : seuils de Lichess ; 2 : Chess.com, Elo,
# « Manqué » ; 3 : calage sur les bilans de Chess.com — courbe plus raide, « Meilleur » =
# coup du moteur, « Manqué » resserré).
CLASSIFICATION_VERSION = 3

# Pente de la courbe des chances de gain (`100 / (1 + exp(-k × cp))`) selon l'Elo du joueur
# au trait, pour les catégories. Lichess cale k sur des joueurs à 2300. En dessous, la table
# est calée sur les bilans de Chess.com (06/12/2026) : 27 parties de Florian (Elo 200 à 800,
# 54 camps, dont 34 où toutes les catégories se lisent) et une revue coup par coup. La pente
# qui retrouve le mieux ses catégories est ≈ 1,5 fois celle des résultats réels des parties
# (`tools/calibrate_win_curve.py` : 300 → 0,002008, 500 → 0,002109) : Chess.com n'est guère
# plus indulgent avec les débutants que Lichess. De 0,0030 à 0,0033, l'écart change peu ;
# au-delà de 800 Elo, rien n'a été relevé : on rejoint Lichess à 2300. Pente du premier /
# dernier point en dehors de la table.
LICHESS_SLOPE = -WIN_MULTIPLIER
LICHESS_SLOPE_ELO = 2300
WIN_SLOPES: tuple[tuple[int, float], ...] = (
    (300, 0.003012),
    (500, 0.003164),
    (LICHESS_SLOPE_ELO, LICHESS_SLOPE),
)

INACCURACY_LOSS = 5.0  # pertes de chances de gain (points) à partir desquelles le coup est…
MISTAKE_LOSS = 10.0
BLUNDER_LOSS = 20.0  # seuils de Chess.com (Lichess : 5 / 10 / 15)
EXCELLENT_MAX_LOSS = 2.0  # …« très bien » s'il ne perd pas plus (sauf le coup du moteur)
# Entre EXCELLENT_MAX_LOSS et INACCURACY_LOSS : « bon ». « Meilleur » : le coup du moteur
# seulement (comme Chess.com ; avant le 06/12/2026, aussi tout coup perdant ≤ 1 point, d'où
# 26 « meilleurs » par partie au lieu de 15).

# Mats (règles de Lichess) : selon l'éval en centipions de l'autre côté de la séquence.
MATE_INACCURACY_CP = 999
MATE_MISTAKE_CP = 700

# Brillant : meilleur coup + sacrifice d'au moins N points de matériel, dans une position
# pas déjà gagnante, et qui ne mène pas à une position perdante. « Pas déjà gagnante » se
# juge sur le 2e meilleur coup : l'éval avant le coup inclut déjà le sacrifice gagnant.
BRILLIANT_MIN_SACRIFICE = 2
BRILLIANT_MAX_WIN_BEFORE = 90.0
BRILLIANT_MIN_WIN_AFTER = 50.0
BRILLIANT_MAX_LOSS = 1.0  # un sacrifice autre que le coup du moteur, s'il ne perd pas plus

# « Manqué » : une faute (perte d'au moins MISSED_MIN_LOSS points) qui laisse passer :
# - une prise : le meilleur coup gagnait au moins MISSED_CAPTURE_MIN_GAIN points de
#   matériel (une pièce, pas un simple pion) ;
# - une occasion : le coup adverse précédent était une erreur ou une gaffe (pas un
#   « Manqué » : Chess.com garde alors la gravité, « gaffe » après « manqué »), et le joueur
#   avait encore au moins MISSED_MIN_WIN % de chances avant son coup (perdant malgré la
#   faute adverse : sa faute garde sa gravité).
# Si les deux s'appliquent, on garde « prise manquée », la plus précise.
MISSED_MIN_LOSS = INACCURACY_LOSS
MISSED_CAPTURE_MIN_GAIN = 2
MISSED_MIN_WIN = 40.0

# Excellent (« Great » de Chess.com, seul bon coup) : meilleur coup, alors que le 2e
# meilleur perdait au moins N points (sauf pour conclure un mat forcé, « meilleur »).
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


def win_slope(elo: int | None) -> float:
    """Pente `k` de la courbe des chances de gain pour un joueur de cet Elo (`WIN_SLOPES`).

    Sans Elo : la pente de Lichess. Interpolation linéaire entre les points de la table,
    pente du premier ou du dernier point en dehors.
    """
    if elo is None or not WIN_SLOPES:
        return LICHESS_SLOPE
    table = sorted(WIN_SLOPES)
    if elo <= table[0][0]:
        return table[0][1]
    if elo >= table[-1][0]:
        return table[-1][1]
    for (elo_a, k_a), (elo_b, k_b) in itertools.pairwise(table):
        if elo_a <= elo <= elo_b:
            return k_a + (k_b - k_a) * (elo - elo_a) / (elo_b - elo_a)
    return LICHESS_SLOPE  # pragma: no cover — table triée : un intervalle convient toujours


def expected_points(score: Score, color: chess.Color, elo: int | None = None) -> float:
    """Chances de gain (0 à 100) de `color` **selon son Elo**, pour décider de la catégorie.

    Formule de Lichess avec la pente `win_slope(elo)` ; sans Elo, c'est `win_percent`.
    """
    if elo is None:
        return win_percent(score, color)
    cp = score_to_cp(score, color)
    return 100 / (1 + math.exp(-win_slope(elo) * cp))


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
    if piece is None or board.is_castling(move):
        return 0, 0  # roque du Chess960 (« roi sur la tour ») : sa tour n'est pas une prise
    captured = board.piece_at(move.to_square)
    gained = (
        PIECE_VALUES[captured.piece_type] if captured else (1 if board.is_en_passant(move) else 0)
    )
    moved_value = PIECE_VALUES[move.promotion or piece.piece_type]

    after = board.copy(stack=False)
    after.push(move)
    captures = list(after.generate_legal_moves(to_mask=chess.BB_SQUARES[move.to_square]))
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


def _line_win(line: EngineLine, color: chess.Color, elo: int | None = None) -> float:
    return expected_points(line.score, color, elo)


def classify(
    board: chess.Board,
    move: chess.Move,
    before: PositionAnalysis,
    win_before: float,
    win_after: float,
    eval_after: Score | None,
    elo: int | None = None,
) -> MoveCategory:
    """Catégorie du coup `move` joué dans `board` (position avant le coup), sans « Manqué ».

    `before` : analyse de la position avant le coup (MultiPV) ; `win_before` /
    `win_after` : chances de gain du joueur avant et après, **selon son Elo**
    (`expected_points` avec `elo`) ; `eval_after` : score après le coup (`None` si la partie
    est finie) ; `elo` : Elo du joueur au trait, pour les autres lignes du moteur.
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

    if not (played_best or loss <= BRILLIANT_MAX_LOSS):
        return MoveCategory.EXCELLENT if loss <= EXCELLENT_MAX_LOSS else MoveCategory.GOOD

    # Chances de gain sans le sacrifice : celles du 2e meilleur coup s'il est connu.
    win_without = _line_win(before.lines[1], color, elo) if len(before.lines) >= 2 else win_before
    if (
        material_sacrificed(board, move) >= BRILLIANT_MIN_SACRIFICE
        and win_without <= BRILLIANT_MAX_WIN_BEFORE
        and win_after >= BRILLIANT_MIN_WIN_AFTER
    ):
        return MoveCategory.BRILLIANT
    if not played_best:
        return MoveCategory.EXCELLENT  # « Meilleur » : le coup du moteur seulement
    mating = before.score.mate is not None and (before.score.mate > 0) == (color == chess.WHITE)
    if (
        not mating  # conclure un mat forcé est simplement le meilleur coup
        and len(before.lines) >= 2
        and _line_win(before.lines[0], color, elo) - _line_win(before.lines[1], color, elo)
        >= GREAT_MIN_GAP
    ):
        return MoveCategory.GREAT
    return MoveCategory.BEST


def missed_kind(
    board: chess.Board,
    move: chess.Move,
    best_move: str,
    loss: float,
    previous: MoveEval | None,
    win_before: float = 100.0,
) -> MissKind | None:
    """Pourquoi `move` est « Manqué » (voir `MISSED_*`), ou `None`.

    `loss` : perte de chances de gain du coup (selon l'Elo) ; `previous` : coup adverse
    précédent (une erreur ou une gaffe, pas un « Manqué ») ; `win_before` : chances de gain
    du joueur avant son coup (selon l'Elo).
    """
    if move.uci() == best_move or loss < MISSED_MIN_LOSS:
        return None
    best = chess.Move.from_uci(best_move)
    took_same = board.is_capture(move) and move.to_square == best.to_square
    if not took_same and material_won(board, best) >= MISSED_CAPTURE_MIN_GAIN:
        return MissKind.CAPTURE
    if (
        previous is not None
        and previous.category in (MoveCategory.MISTAKE, MoveCategory.BLUNDER)
        and win_before >= MISSED_MIN_WIN
    ):
        return MissKind.OPPORTUNITY
    return None


def evaluate_move(
    board: chess.Board,
    move: chess.Move,
    before: PositionAnalysis,
    after: PositionAnalysis,
    previous: MoveEval | None = None,
    ply: int | None = None,
    elo: int | None = None,
) -> MoveEval:
    """Construit le `MoveEval` du coup `move` joué dans `board`.

    `before` et `after` sont les analyses des positions avant et après le coup ;
    `previous` est le coup précédent (de l'adversaire), pour les occasions manquées ;
    `ply` : rang du coup dans la partie (1 = premier coup joué). Sans `ply`, il est déduit
    de la FEN, ce qui ne vaut que pour une partie partie de la position initiale.
    `elo` : Elo du joueur qui joue le coup (catégorie selon son niveau, `expected_points`).
    La position avant ne doit pas être une fin de partie.

    Une faute (imprécision, erreur, gaffe) qui laisse passer une prise ou une occasion
    devient « Manqué » ; sa gravité est gardée dans `fault`.
    """
    if before.score is None or before.best_move is None:
        raise ValueError("La position avant le coup doit avoir une analyse (partie non finie)")
    color = board.turn
    win_before = win_percent(before.score, color)
    ep_before = expected_points(before.score, color, elo)

    board_after = board.copy(stack=False)
    board_after.push(move)
    eval_after = after.score
    if eval_after is not None:
        win_after = win_percent(eval_after, color)
        ep_after = expected_points(eval_after, color, elo)
    else:
        win_after = ep_after = terminal_win_percent(board_after, color)

    category = classify(board, move, before, ep_before, ep_after, eval_after, elo)
    loss = max(0.0, ep_before - ep_after)
    missed = missed_kind(board, move, before.best_move, loss, previous, ep_before)
    fault = None
    if missed is not None and category in FAULT_CATEGORIES:
        category, fault = MoveCategory.MISS, category
    elif missed is not None:
        missed = None  # « Manqué » ne s'applique qu'à une faute

    return MoveEval(
        ply=ply if ply is not None else board.ply() + 1,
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
        category=category,
        missed=missed,
        fault=fault,
        ep_before=ep_before,
        ep_after=ep_after,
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

    La précision du coup ne change pas (formule de Lichess) ; un « Manqué » dont la gravité
    est remplacée le devient aussi (le coup suit la théorie), un « Manqué » sur une erreur
    ou une gaffe reste signalé.
    """
    return [
        replace(m, category=MoveCategory.BOOK, missed=None, fault=None)
        if i < book_plies and m.severity in BOOK_REPLACES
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
    parser.add_argument(
        "--elo", type=int, help="Elo du joueur au trait (catégorie selon son niveau)"
    )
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

    m = evaluate_move(board, move, before, after, elo=args.elo)
    best = board.san(chess.Move.from_uci(m.best_move))
    after_text = m.eval_after.to_text() if m.eval_after else "fin de partie"
    fault = f" ({m.fault.label.lower()})" if m.fault else ""
    print(f"{m.san}{m.category.symbol}  {m.category.label}{fault}")
    print(f"  éval : {m.eval_before.to_text()} → {after_text} (point de vue des blancs)")
    print(f"  chances de gain : {m.win_before:.1f} % → {m.win_after:.1f} %")
    if args.elo:
        print(
            f"  à {args.elo} Elo : {m.expected_before:.1f} % → {m.expected_after:.1f} % "
            f"(décide de la catégorie)"
        )
    print(f"  précision : {m.accuracy:.1f} %")
    print(f"  meilleur coup : {best}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
