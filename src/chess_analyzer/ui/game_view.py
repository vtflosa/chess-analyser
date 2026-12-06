"""Préparation d'une partie pour l'affichage : toutes les positions calculées en Python.

Le JavaScript reçoit, pour chaque demi-coup, la FEN obtenue, le coup en SAN, les cases
du dernier coup et les cases atteignables par chaque pièce (`dests`, pour l'échiquier
d'analyse) : il n'a aucune règle d'échecs à connaître. Un coup joué à la main est validé
ici (`explore_move`).
"""

from typing import Any

import chess

from chess_analyzer.analysis.arrows import DEFAULT_ARROWS, best_move_arrows
from chess_analyzer.analysis.classify import (
    PIECE_VALUES,
    material_won,
    terminal_win_percent,
    win_percent,
)
from chess_analyzer.analysis.game_analyzer import read_pgn
from chess_analyzer.analysis.phases import phase_accuracy, phase_icon
from chess_analyzer.coach.ideas import text_for
from chess_analyzer.models import (
    Game,
    GameAnalysis,
    GameMeta,
    GamePhase,
    MoveCategory,
    PositionAnalysis,
)
from chess_analyzer.translate import termination_fr
from chess_analyzer.ui.serialize import meta_to_dict, side_to_dict

# Demi-coups de la meilleure suite donnés au JS (en UCI) pour les branches « Expliquer » et
# « Meilleur » de la liste des coups.
BEST_PV_PLIES = 6


# Raison d'une fin de partie dans une position (variante, échiquier libre). Depuis une FEN,
# l'historique n'est pas connu : la répétition n'y est jamais vue.
END_REASONS = {
    chess.Termination.CHECKMATE: "échec et mat",
    chess.Termination.STALEMATE: "pat (nulle)",
    chess.Termination.INSUFFICIENT_MATERIAL: "matériel insuffisant pour mater (nulle)",
    chess.Termination.SEVENTYFIVE_MOVES: "règle des 75 coups (nulle)",
    chess.Termination.FIVEFOLD_REPETITION: "position répétée 5 fois (nulle)",
}


def end_reason(board: chess.Board) -> str | None:
    """Pourquoi la partie est finie dans cette position (« pat (nulle) »), `None` sinon."""
    outcome = board.outcome(claim_draw=False)
    return None if outcome is None else END_REASONS.get(outcome.termination, "partie terminée")


def legal_dests(board: chess.Board) -> dict[str, list[str]]:
    """Cases d'arrivée légales de chaque pièce du camp au trait : `{"g1": ["f3", "h3"], …}`.

    Calculées par python-chess : une pièce clouée ou un coup qui laisse le roi en échec n'y
    figurent pas. Le roque est donné « roi de deux cases » (e1 → g1) et, hors Chess960, aussi
    « roi sur la tour » (e1 → h1), comme sur Lichess ; en Chess960, seulement « roi sur la tour ».
    """
    dests: dict[str, list[str]] = {}

    def add(origin: chess.Square, target: chess.Square) -> None:
        squares = dests.setdefault(chess.square_name(origin), [])
        if chess.square_name(target) not in squares:  # promotions : une case pour 4 pièces
            squares.append(chess.square_name(target))

    for move in board.legal_moves:
        add(move.from_square, move.to_square)
        if not board.chess960 and board.is_castling(move):
            rook_file = 7 if chess.square_file(move.to_square) == 6 else 0
            add(move.from_square, chess.square(rook_file, chess.square_rank(move.from_square)))
    return dests


def promotion_moves(board: chess.Board) -> list[str]:
    """Coups de promotion du camp au trait, sans la pièce (`["e7e8", "e7d8"]`) : l'échiquier
    d'analyse propose alors de choisir la pièce (dame, cavalier, tour, fou)."""
    return sorted({move.uci()[:4] for move in board.legal_moves if move.promotion})


# Pièces de chaque camp au départ (pour en déduire les pièces prises).
_START_COUNT = {chess.PAWN: 8, chess.KNIGHT: 2, chess.BISHOP: 2, chess.ROOK: 2, chess.QUEEN: 1}
# Ordre d'affichage des pièces prises, comme Chess.com : pions d'abord.
_CAPTURE_ORDER = (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)


def material(board: chess.Board) -> dict[str, Any]:
    """Pièces prises par chaque camp et différence de matériel, comme à côté des joueurs chez
    Chess.com : `{"white": {"captured": ["p", "n"], "diff": 2}, "black": {…}}` ; `captured` =
    pièces adverses prises (lettres python-chess), `diff` = avance en points (0 si en retard).

    Une pièce en trop par rapport au départ vient d'une promotion : elle compte comme un pion
    du camp (pas comme une pièce prise à l'adversaire).
    """
    values = {pt: PIECE_VALUES[pt] for pt in _CAPTURE_ORDER}
    missing: dict[chess.Color, list[str]] = {}
    points: dict[chess.Color, int] = {}
    for color in (chess.WHITE, chess.BLACK):
        count = {pt: len(board.pieces(pt, color)) for pt in _CAPTURE_ORDER}
        promoted = sum(max(0, count[pt] - _START_COUNT[pt]) for pt in _CAPTURE_ORDER[1:])
        lost: list[str] = []
        for pt in _CAPTURE_ORDER:
            start = _START_COUNT[pt] - (promoted if pt == chess.PAWN else 0)
            lost += [chess.piece_symbol(pt)] * max(0, start - count[pt])
        missing[color] = lost
        points[color] = sum(values[pt] * count[pt] for pt in _CAPTURE_ORDER)
    diff = points[chess.WHITE] - points[chess.BLACK]
    return {
        "white": {"captured": missing[chess.BLACK], "diff": max(0, diff)},
        "black": {"captured": missing[chess.WHITE], "diff": max(0, -diff)},
    }


def board_state(board: chess.Board) -> dict[str, Any]:
    """Position à afficher : FEN, échec, trait, cases atteignables (`legal_dests`), coups de
    promotion (`promotion_moves`) et matériel pris (`material`)."""
    return {
        "fen": board.fen(),
        "check": board.is_check(),
        "turn": "white" if board.turn == chess.WHITE else "black",
        "dests": legal_dests(board),
        "promotions": promotion_moves(board),
        "material": material(board),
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


def parse_move(board: chess.Board, uci: str) -> chess.Move:
    """Coup UCI légal sur `board` (roque « roi sur la tour » accepté), sinon `ValueError`.

    python-chess accepte deux entrées qui ne sont pas des coups : « 0000 » (coup nul de
    l'UCI : passer son tour) et une lettre de promotion sur un roque (« e1g1q », la lettre
    est oubliée). Les deux sont refusées ici.
    """
    requested = chess.Move.from_uci(uci)  # ValueError si mal formé
    move = board.parse_uci(uci)  # IllegalMoveError (une ValueError) si illégal
    if not move or move.promotion != requested.promotion:
        raise chess.IllegalMoveError(f"Coup impossible : {uci}")
    return move


def play_line(fen: str, ucis: list[str], chess960: bool = False) -> list[dict[str, Any]]:
    """Une suite de coups (UCI) jouée depuis `fen` : un `ply_dict` par demi-coup.

    Sert aux branches « Expliquer » / « Meilleur » (meilleure suite de Stockfish). Coup
    illégal : `ValueError` en français.
    """
    try:
        board = chess.Board(fen, chess960=chess960)
    except ValueError as exc:
        raise ValueError(f"Position invalide : {fen}") from exc
    plies = []
    for uci in ucis:
        try:
            move = parse_move(board, uci)
        except ValueError as exc:
            raise ValueError(f"Coup impossible dans la suite : {uci}") from exc
        plies.append(ply_dict(board, move, board.ply() + 1))
    return plies


def explore_move(fen: str, uci: str, chess960: bool = False) -> dict[str, Any]:
    """Coup joué à la main sur l'échiquier d'analyse : la position obtenue (`ply_dict`).

    Un pion qui atteint la dernière rangée sans pièce choisie devient une dame (l'interface
    propose le choix, voir `promotion_moves`). Coup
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
        move = parse_move(board, uci)  # accepte aussi le roque « roi sur la tour »
    except ValueError as exc:  # IllegalMoveError, InvalidMoveError
        raise ValueError(f"Coup impossible : {uci[:4]}") from exc
    return ply_dict(board, move, board.ply() + 1)


def position_view(
    position: PositionAnalysis, chess960: bool = False, arrows: int = DEFAULT_ARROWS
) -> dict[str, Any]:
    """Analyse d'une position prête à afficher.

    `win_white`, `eval`, `best_line` (SAN), `best_pv` (les `BEST_PV_PLIES` premiers demi-coups
    de la meilleure suite, en UCI), `arrows` (`arrows` flèches, 1 à 3), `lines` : chaque
    ligne du moteur `{eval, line}` (évaluation et 6 demi-coups en SAN), et `end` : pourquoi
    la partie est finie dans cette position (`end_reason`), `None` sinon.
    """
    board = chess.Board(position.fen, chess960=chess960)

    def san(pv: tuple[str, ...]) -> str:
        return board.variation_san([chess.Move.from_uci(u) for u in pv[:6]])

    if position.score is not None:
        win_white = win_percent(position.score, chess.WHITE)
        text = position.score.to_text()
        best_line = san(position.lines[0].pv)
        best_pv = list(position.lines[0].pv[:BEST_PV_PLIES])
    else:
        win_white = terminal_win_percent(board, chess.WHITE)
        text = board.result(claim_draw=False).replace("1/2-1/2", "½-½")
        best_line = ""
        best_pv = []
    return {
        "win_white": round(win_white, 2),
        "eval": text,
        "best_line": best_line,
        "best_pv": best_pv,
        "end": end_reason(board),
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


def start_clock(time_control: str) -> int | None:
    """Temps de départ de chaque joueur en secondes (« 600+5 » → 600), `None` sans pendule
    (correspondance « 1/86400 », « - »)."""
    base = time_control.partition("+")[0]
    return int(base) if base.isdigit() else None


def game_view(game: Game, username: str | None = None) -> dict[str, Any]:
    """Positions et coups d'une partie, prêts à afficher.

    `orientation` est la couleur jouée par `username` (blancs par défaut). La position
    de départ respecte les balises `FEN`/`SetUp` et le Chess960. Pendules : `clock` de chaque
    demi-coup (secondes restantes du camp qui a joué, `[%clk]` du PGN, `None` sans) et
    `clock_start` (temps de départ, d'après la cadence).
    """
    parsed = read_pgn(game.pgn)
    board = parsed.board()
    start = board_state(board)
    plies = []
    for ply, node in enumerate(parsed.mainline(), 1):
        entry = ply_dict(board, node.move, ply)
        clock = node.clock()  # [%clk] : temps restant du camp qui vient de jouer
        entry["clock"] = None if clock is None else round(clock, 1)
        plies.append(entry)
    color = game.meta.color_of(username) if username else None
    return {
        "meta": meta_to_dict(game.meta),
        "start": start,
        "clock_start": start_clock(game.meta.time_control),
        "plies": plies,
        "orientation": color or "white",
        "chess960": board.chess960,
        "termination": termination_fr(parsed.headers.get("Termination")),
    }


def _phases_dict(phases: dict[GamePhase, float | None]) -> dict[str, Any]:
    """Précision d'un camp par phase et l'icône qui la résume (`None` : aucun coup)."""
    result = {}
    for phase, accuracy in phases.items():
        icon = phase_icon(accuracy)
        result[str(phase)] = {
            "label": phase.label,
            "accuracy": None if accuracy is None else round(accuracy, 1),
            "category": str(icon) if icon else None,
            "category_label": icon.label if icon else None,
        }
    return result


def analysis_view(
    analysis: GameAnalysis, chess960: bool = False, meta: GameMeta | None = None
) -> dict[str, Any]:
    """Analyse d'une partie prête à afficher (graphique, barre, flèches, explications, bilan).

    - `positions[i]` (i = 0 à n) : `win_white` (0 à 100), `eval` (texte), `arrows`
      (`orig`, `dest`, `width`, `opacity`, `rank`), `best_line` (SAN), `best_pv` (UCI) ;
    - `moves[i]` : demi-coup i + 1 avec catégorie (et sa `phrase` façon Chess.com, la
      gravité `fault` d'un « Manqué »), précision, détail du manqué, meilleur coup en SAN,
      chances de gain avant/après (win % de Lichess) et selon l'Elo (`ep_*`), flèches de
      l'entraîneur (`coach_arrows` : `orange` idée du coup, `green` coup qu'il fallait jouer,
      `reply` réponse adverse après une faute), phrase du coup (`text` : `self` si le coup est
      celui du joueur qui regarde, `opponent` sinon, `coach/ideas.py`), `book_end` (dernier
      coup théorique) ;
    - `white` / `black` : bilan de chaque camp, précision par phase (`phases`) et classement
      de la partie (`game_rating`, d'après son ACPL, plafonné selon l'Elo de `meta`).
    """
    positions = [position_view(p, chess960) for p in analysis.positions]
    report_moves = analysis.report.moves
    book = [i for i, m in enumerate(report_moves) if m.category is MoveCategory.BOOK]
    book_end = book[-1] if book else None

    moves = []
    for i, m in enumerate(report_moves):
        board = chess.Board(m.fen_before, chess960=chess960)
        best = chess.Move.from_uci(m.best_move)
        text = text_for(analysis, i, chess960)
        arrows = text.arrows
        moves.append(
            {
                "ply": m.ply,
                "is_white": m.is_white,
                "category": str(m.category),
                "category_label": m.category.label,
                "phrase": m.category.phrase,
                "symbol": m.category.symbol,
                "fault": str(m.fault) if m.fault else None,
                "fault_label": m.fault.label if m.fault else None,
                "book_end": i == book_end,
                "coach_arrows": [
                    {"orig": a.orig, "dest": a.dest, "color": str(a.color)} for a in arrows
                ],
                "text": {"self": text.self_text, "opponent": text.opponent_text},
                "ep_before": round(m.expected_before, 1),
                "ep_after": round(m.expected_after, 1),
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
    phases = phase_accuracy(report.moves, chess960)

    def side(color: chess.Color) -> dict[str, Any]:
        name = "white" if color == chess.WHITE else "black"
        elo = getattr(meta, f"{name}_elo") if meta else None
        own = report.white if color == chess.WHITE else report.black
        return side_to_dict(own, elo) | {"phases": _phases_dict(phases[color])}

    return {
        "engine": report.engine_name,
        "depth": report.depth,
        "white": side(chess.WHITE),
        "black": side(chess.BLACK),
        "positions": positions,
        "moves": moves,
    }
