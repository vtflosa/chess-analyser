"""Idée d'un coup, façon revue de Chess.com : une phrase et les flèches orange qui la montrent.

Chess.com accompagne chaque coup d'une phrase courte (« Ce coup permet à votre fou d'entrer en
jeu ») et de flèches jaunes qui montrent **ce que le coup permet ensuite au camp qui l'a joué**
(f1→d3). Les deux viennent de la même idée reconnue dans le coup. On fait pareil, en Python pur
(python-chess), sans moteur ni LLM : `move_ideas` reconnaît les idées par priorité (mat, prise,
fourchette, coup suivant gagnant, clouage, menace, défense, pion passé, avant-poste, colonne
ouverte, pièce libérée, développement…) ; `move_text` compose la phrase d'un coup, y compris
pour une faute (« Ton meilleur coup était de … Tu as permis à ton adversaire de … »).

Deux voix (le programme tutoie le joueur) : `text_self` quand le coup est celui du joueur à qui
l'on parle, `text_opponent` quand c'est celui de son adversaire. Les flèches partent toujours
d'une pièce du camp qui a joué : jamais un coup adverse (choix de Florian, 30/11/2026). Une
reprise ou un échange n'a donc pas de flèche (Chess.com y dessine la reprise adverse).

Essai sur une partie :

    python -m chess_analyzer.coach.ideas "1. d4 d5 2. Bf4 f5 3. Nf3 h6 …"
"""

import argparse
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

import chess
import chess.pgn

from chess_analyzer.analysis.classify import (
    PIECE_VALUES,
    material_sacrificed,
    material_won,
    win_percent,
)
from chess_analyzer.coach.tactics import threat
from chess_analyzer.models import (
    FAULT_CATEGORIES,
    CoachArrow,
    CoachArrowColor,
    GameAnalysis,
    IdeaKind,
    MissKind,
    MoveCategory,
    MoveIdea,
    Score,
)

# Flèches orange au plus, et idées dites dans la phrase au plus.
MAX_ARROWS = 3
MAX_IDEAS = 2
# Gain (en points) d'un coup suivant pour le montrer : un pion gratuit n'est pas une idée.
FOLLOW_UP_MIN_GAIN = 2
# Cases d'une colonne ouverte à parcourir pour la montrer.
OPEN_FILE_MIN_SQUARES = 3

# Idées tirées de l'analyse Stockfish (`EngineFacts`) : chances de gain de celui qui joue.
TURNING_BEFORE_MAX = 65.0  # tournant : chances au plus là avant le coup…
TURNING_AFTER_MIN = 85.0  # … au moins là après
TURNING_MIN_GAIN = 20.0
ONLY_MOVE_GAP = 20.0  # « seul bon coup » : la 2e ligne perd au moins autant
MISSED_WIN_MIN_GAIN = 3  # « tu avais un fou à gagner » : points de matériel en plus
MISSED_WIN_STILL_WINNING = 70.0  # … et la position reste gagnante
BETTER_SQUARE_MIN_GAIN = 4  # « meilleure case » : cases de mobilité gagnées

CENTER = chess.SquareSet([chess.D4, chess.E4, chess.D5, chess.E5])
FAULTS = FAULT_CATEGORIES | {MoveCategory.MISS}

_NAMES = {
    chess.PAWN: ("pion", "m"),
    chess.KNIGHT: ("cavalier", "m"),
    chess.BISHOP: ("fou", "m"),
    chess.ROOK: ("tour", "f"),
    chess.QUEEN: ("dame", "f"),
    chess.KING: ("roi", "m"),
}
_DIRECTIONS = {
    chess.BISHOP: ((1, 1), (1, -1), (-1, 1), (-1, -1)),
    chess.ROOK: ((1, 0), (-1, 0), (0, 1), (0, -1)),
    chess.QUEEN: ((1, 1), (1, -1), (-1, 1), (-1, -1), (1, 0), (-1, 0), (0, 1), (0, -1)),
}


# --- Mots ---------------------------------------------------------------------------------


def _fem(piece_type: chess.PieceType) -> bool:
    return _NAMES[piece_type][1] == "f"


def _name(piece_type: chess.PieceType) -> str:
    return _NAMES[piece_type][0]


def a(piece_type: chess.PieceType) -> str:
    """« un pion », « une tour »."""
    return f"{'une' if _fem(piece_type) else 'un'} {_name(piece_type)}"


def the(piece_type: chess.PieceType) -> str:
    """« le pion », « la tour »."""
    return f"{'la' if _fem(piece_type) else 'le'} {_name(piece_type)}"


def of_the(piece_type: chess.PieceType) -> str:
    """« du fou », « de la tour »."""
    return f"de la {_name(piece_type)}" if _fem(piece_type) else f"du {_name(piece_type)}"


def de(infinitive: str) -> str:
    """« de préparer », « d'échanger », « d'attaquer » (élision devant une voyelle)."""
    return f"d'{infinitive}" if infinitive[:1].lower() in "aeéèêiîoôuh" else f"de {infinitive}"


def free(piece_type: chess.PieceType) -> str:
    return "gratuite" if _fem(piece_type) else "gratuit"


def _squares(squares: Iterable[chess.Square]) -> str:
    names = sorted(chess.square_name(s) for s in squares)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " et " + names[-1]


@dataclass(frozen=True, slots=True)
class Voice:
    """Qui parle de qui : `me` vrai si le coup est celui du joueur à qui l'on parle."""

    me: bool

    def mine(self, piece_type: chess.PieceType) -> str:
        """Une pièce du camp qui a joué : « ton fou » / « son fou »."""
        if self.me:
            return f"{'ta' if _fem(piece_type) else 'ton'} {_name(piece_type)}"
        return f"{'sa' if _fem(piece_type) else 'son'} {_name(piece_type)}"

    def theirs(self, piece_type: chess.PieceType) -> str:
        """Une pièce de l'autre camp : « le fou adverse » / « ton fou »."""
        if self.me:
            return f"{the(piece_type)} adverse"
        return f"{'ta' if _fem(piece_type) else 'ton'} {_name(piece_type)}"


SELF, OPPONENT = Voice(True), Voice(False)
Build = Callable[[Voice], str]


def _idea(
    kind: IdeaKind, build: Build, infinitive: str, arrows: Iterable[CoachArrow] = ()
) -> MoveIdea:
    return MoveIdea(kind, build(SELF), build(OPPONENT), infinitive, tuple(arrows))


def _arrow(origin: chess.Square, target: chess.Square) -> CoachArrow:
    return CoachArrow(chess.square_name(origin), chess.square_name(target), CoachArrowColor.ORANGE)


# --- Échiquier ------------------------------------------------------------------------------


def _value(board: chess.Board, square: chess.Square) -> int:
    piece_type = board.piece_type_at(square)
    return PIECE_VALUES[piece_type] if piece_type else 0


def _ray(board: chess.Board, square: chess.Square, step: tuple[int, int]) -> list[chess.Square]:
    """Cases atteintes depuis `square` dans une direction : vides, puis la première pièce."""
    file, rank = chess.square_file(square), chess.square_rank(square)
    reached: list[chess.Square] = []
    while True:
        file, rank = file + step[0], rank + step[1]
        if not (0 <= file < 8 and 0 <= rank < 8):
            return reached
        target = chess.square(file, rank)
        reached.append(target)
        if board.piece_at(target) is not None:
            return reached


def hanging(board: chess.Board, square: chess.Square) -> bool:
    """La pièce en `square` peut-elle être prise avec profit : attaquée et non défendue, ou
    attaquée par une pièce qui vaut moins qu'elle ?"""
    piece = board.piece_at(square)
    if piece is None or piece.piece_type == chess.KING:
        return False
    attackers = board.attackers(not piece.color, square)
    if not attackers:
        return False
    if not board.is_attacked_by(piece.color, square):
        return True
    return min(_value(board, s) for s in attackers) < PIECE_VALUES[piece.piece_type]


def _targets(board: chess.Board, square: chess.Square) -> list[chess.Square]:
    """Pièces adverses menacées par la pièce en `square` (roi compris : échec), de la plus
    précieuse à la moins précieuse."""
    piece = board.piece_at(square)
    if piece is None:
        return []
    found = []
    for target in board.attacks(square):
        other = board.piece_at(target)
        if other is None or other.color == piece.color:
            continue
        if other.piece_type == chess.KING:
            found.append(target)
        elif piece.piece_type == chess.KING:
            if not board.is_attacked_by(other.color, target):  # le roi ne prend que sans risque
                found.append(target)
        elif threat(board, square, target):
            found.append(target)
    return sorted(found, key=lambda t: -(_value(board, t) or 100))


def _own_pawn_ahead(board: chess.Board, square: chess.Square, color: chess.Color) -> bool:
    """Un pion du même camp devant lui sur la colonne (pion doublé, celui de derrière)."""
    file, rank = chess.square_file(square), chess.square_rank(square)
    for own in board.pieces(chess.PAWN, color):
        own_rank = chess.square_rank(own)
        ahead = own_rank > rank if color == chess.WHITE else own_rank < rank
        if chess.square_file(own) == file and ahead:
            return True
    return False


def _passed(board: chess.Board, square: chess.Square, color: chess.Color) -> bool:
    """Pion passé : aucun pion adverse devant lui, sur sa colonne ou les deux voisines."""
    file, rank = chess.square_file(square), chess.square_rank(square)
    for other in board.pieces(chess.PAWN, not color):
        if abs(chess.square_file(other) - file) > 1:
            continue
        other_rank = chess.square_rank(other)
        if (color == chess.WHITE and other_rank > rank) or (
            color == chess.BLACK and other_rank < rank
        ):
            return False
    return True


def _back_rank(color: chess.Color) -> int:
    return 0 if color == chess.WHITE else 7


def _null_move(board: chess.Board) -> chess.Board | None:
    """Même position, même camp au trait (l'adversaire « passe ») ; `None` s'il est en échec."""
    if board.is_check() or board.is_game_over():
        return None
    probe = board.copy(stack=False)
    probe.push(chess.Move.null())
    return probe


# --- Idées ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Move:
    """Un coup et ses deux positions."""

    before: chess.Board
    move: chess.Move
    after: chess.Board
    color: chess.Color
    piece_type: chess.PieceType  # pièce jouée (avant une promotion)

    @classmethod
    def of(cls, before: chess.Board, move: chess.Move) -> "_Move":
        after = before.copy(stack=False)
        after.push(move)
        piece_type = before.piece_type_at(move.from_square) or chess.PAWN
        return cls(before, move, after, before.turn, piece_type)


def _cheapest_capture(board: chess.Board, square: chess.Square) -> chess.Move | None:
    """La prise légale sur `square` par la pièce la moins chère du camp au trait."""
    captures = list(board.generate_legal_moves(to_mask=chess.BB_SQUARES[square]))
    if not captures:
        return None
    return min(captures, key=lambda mv: _value(board, mv.from_square) or 100)


def exchange_arrows(m: "_Move") -> list[CoachArrow]:
    """Suite d'échanges sur la case d'une prise, comme Chess.com : la reprise adverse la moins
    chère, puis la tienne (au plus 2 flèches)."""
    board = m.after.copy(stack=False)
    arrows: list[CoachArrow] = []
    for _ in range(2):
        capture = _cheapest_capture(board, m.move.to_square)
        if capture is None:
            break
        arrows.append(_arrow(capture.from_square, capture.to_square))
        board.push(capture)
    return arrows


def _capture(m: _Move, recapture_square: chess.Square | None) -> MoveIdea | None:
    """Reprise (sans flèche), gain de matériel ou échange de même valeur (avec la suite
    d'échanges sur la case, `exchange_arrows`)."""
    if not m.before.is_capture(m.move):
        return None
    captured = m.before.piece_type_at(m.move.to_square) or chess.PAWN  # en passant : un pion
    won = material_won(m.before, m.move)
    if m.move.to_square == recapture_square and won <= PIECE_VALUES[captured]:
        return _idea(IdeaKind.RECAPTURE, lambda v: "Une reprise évidente.", "reprendre")
    exchange = exchange_arrows(m)
    if won > 0:
        defended = bool(m.before.attackers(not m.color, m.move.to_square))
        if not defended:
            return _idea(
                IdeaKind.CAPTURE,
                lambda v: (
                    f"Tu prends {v.theirs(captured)}, {free(captured)} !"
                    if v.me
                    else f"Ton adversaire prend {v.theirs(captured)}, laissé{'e' if _fem(captured) else ''} en prise."
                ),
                f"capturer {a(captured)} {free(captured)}",
            )
        return _idea(
            IdeaKind.CAPTURE,
            lambda v: (
                f"Tu gagnes du matériel en prenant {v.theirs(captured)}."
                if v.me
                else f"Ton adversaire gagne du matériel en prenant {v.theirs(captured)}."
            ),
            f"gagner {a(captured)}",
            exchange,
        )
    if material_sacrificed(m.before, m.move) == 0:
        return _idea(
            IdeaKind.EXCHANGE,
            lambda v: "C'est un échange de même valeur.",
            "échanger les pièces",
            exchange,
        )
    return None


def _pawn_weaknesses(board: chess.Board, color: chess.Color) -> tuple[int, int]:
    """(pions doublés, pions isolés) du camp `color`."""
    files = [chess.square_file(p) for p in board.pieces(chess.PAWN, color)]
    doubled = sum(files.count(f) - 1 for f in set(files))
    isolated = sum(1 for f in files if (f - 1) not in files and (f + 1) not in files)
    return doubled, isolated


def _weak_pawns(m: _Move) -> MoveIdea | None:
    """Prise dont la reprise adverse la moins chère se fait avec un pion qui se retrouve
    doublé (ou isolé) : « Tu forces ton adversaire à doubler ses pions »."""
    if not m.before.is_capture(m.move):
        return None
    recapture = _cheapest_capture(m.after, m.move.to_square)
    if recapture is None or m.after.piece_type_at(recapture.from_square) != chess.PAWN:
        return None
    board = m.after.copy(stack=False)
    board.push(recapture)
    doubled_before, isolated_before = _pawn_weaknesses(m.after, not m.color)
    doubled, isolated = _pawn_weaknesses(board, not m.color)
    if doubled > doubled_before:
        return _idea(
            IdeaKind.WEAK_PAWNS,
            lambda v: (
                "Tu forces ton adversaire à doubler ses pions."
                if v.me
                else "Ton adversaire te force à doubler tes pions."
            ),
            "imposer des pions doublés",
            [_arrow(recapture.from_square, recapture.to_square)],
        )
    if isolated > isolated_before:
        return _idea(
            IdeaKind.WEAK_PAWNS,
            lambda v: (
                "Tu forces ton adversaire à isoler un pion."
                if v.me
                else "Ton adversaire te force à isoler un pion."
            ),
            "isoler un pion adverse",
            [_arrow(recapture.from_square, recapture.to_square)],
        )
    return None


def _passed_created(m: _Move) -> MoveIdea | None:
    """Un pion du camp devient passé grâce au coup (bloqueur pris, pion qui dépasse…)."""
    for pawn in m.after.pieces(chess.PAWN, m.color):
        if not _passed(m.after, pawn, m.color) or _own_pawn_ahead(m.after, pawn, m.color):
            continue
        origin = m.move.from_square if pawn == m.move.to_square else pawn
        was = m.before.piece_at(origin) == chess.Piece(chess.PAWN, m.color) and _passed(
            m.before, origin, m.color
        )
        if was:
            continue
        end = chess.square(chess.square_file(pawn), 7 - _back_rank(m.color))
        return _idea(
            IdeaKind.PASSED_CREATED,
            lambda v: (
                "Ce coup te donne un pion passé."
                if v.me
                else "Ton adversaire obtient un pion passé."
            ),
            "créer un pion passé",
            [_arrow(pawn, end)] if pawn != end else [],
        )
    return None


def _better_square(m: _Move) -> MoveIdea | None:
    """Fou, tour ou dame qui gagne beaucoup de mobilité (sans prise ni développement)."""
    if m.piece_type not in _DIRECTIONS or m.before.is_capture(m.move):
        return None
    if chess.square_rank(m.move.from_square) == _back_rank(m.color):
        return None  # développement : déjà dit
    own_before = m.before.occupied_co[m.color]
    own_after = m.after.occupied_co[m.color]
    before = len(m.before.attacks(m.move.from_square) & ~own_before)
    after = len(m.after.attacks(m.move.to_square) & ~own_after)
    if after - before < BETTER_SQUARE_MIN_GAIN:
        return None
    rays = sorted(
        (_ray(m.after, m.move.to_square, step) for step in _DIRECTIONS[m.piece_type]),
        key=len,
        reverse=True,
    )
    arrows = []
    for ray in rays[:2]:
        last = m.after.piece_at(ray[-1]) if ray else None
        if last is not None and last.color == m.color:
            ray = ray[:-1]
        if len(ray) >= 3:
            arrows.append(_arrow(m.move.to_square, ray[-1]))
    piece = m.piece_type
    return _idea(
        IdeaKind.BETTER_SQUARE,
        lambda v: f"{v.mine(piece).capitalize()} se place sur une meilleure case.",
        f"améliorer {a(piece)}",
        arrows,
    )


def _check_escape(m: _Move) -> MoveIdea | None:
    if not m.before.is_check():
        return None
    checkers = list(m.before.checkers())
    checker = m.before.piece_type_at(checkers[0]) if checkers else None
    if m.piece_type == chess.KING and checker is not None:
        return _idea(
            IdeaKind.CHECK_ESCAPE,
            lambda v: (
                f"Tu écartes ton roi {of_the(checker)} qui le mettait en échec."
                if v.me
                else f"Le roi adverse se soustrait à l'échec de {v.theirs(checker)}."
            ),
            "mettre le roi à l'abri",
        )
    return _idea(
        IdeaKind.CHECK_ESCAPE,
        lambda v: "Ce coup pare l'échec." if v.me else "Ton adversaire pare l'échec.",
        "parer l'échec",
    )


def _fork_and_threat(m: _Move) -> list[MoveIdea]:
    """Fourchette (≥ 2 pièces menacées par la pièce jouée) ou menace simple. Rien si la pièce
    jouée peut être prise avec profit (la menace tomberait d'elle-même)."""
    if hanging(m.after, m.move.to_square):
        return []
    targets = _targets(m.after, m.move.to_square)
    pieces = [t for t in targets if m.after.piece_type_at(t) != chess.KING]
    mover = m.after.piece_type_at(m.move.to_square) or m.piece_type
    if len(targets) >= 2 and pieces:
        names = [m.after.piece_type_at(t) or chess.PAWN for t in targets[:2]]
        return [
            _idea(
                IdeaKind.FORK,
                lambda v: (
                    f"Fourchette ! {v.mine(mover).capitalize()} attaque "
                    f"{v.theirs(names[0])} et {v.theirs(names[1])} à la fois."
                ),
                f"faire une fourchette avec {a(mover)}",
                [_arrow(m.move.to_square, t) for t in targets[:MAX_ARROWS]],
            )
        ]
    if len(pieces) == 1:
        target = pieces[0]
        victim = m.after.piece_type_at(target) or chess.PAWN
        if mover == chess.PAWN:
            return [
                _idea(
                    IdeaKind.THREAT,
                    lambda v: (
                        f"{v.mine(chess.PAWN).capitalize()} attaque {v.theirs(victim)}, "
                        f"qui doit s'écarter ou tomber."
                    ),
                    f"repousser {a(victim)}",
                    [_arrow(m.move.to_square, target)],
                )
            ]
        return [
            _idea(
                IdeaKind.THREAT,
                lambda v: f"{v.mine(mover).capitalize()} attaque {v.theirs(victim)}.",
                f"attaquer {a(victim)}",
                [_arrow(m.move.to_square, target)],
            )
        ]
    return []


def _discovered(m: _Move) -> MoveIdea | None:
    """Une autre pièce longue portée du camp attaque grâce au coup (échec ou pièce)."""
    for square, piece in m.after.piece_map().items():
        if piece.color != m.color or square == m.move.to_square:
            continue
        if piece.piece_type not in _DIRECTIONS or m.before.piece_at(square) != piece:
            continue
        new = m.after.attacks(square) & ~m.before.attacks(square)
        for target in new:
            other = m.after.piece_at(target)
            if other is None or other.color == m.color:
                continue
            attacker = piece.piece_type
            if other.piece_type == chess.KING:
                return _idea(
                    IdeaKind.DISCOVERED,
                    lambda v, attacker=attacker: (
                        f"Échec à la découverte de {v.mine(attacker)} !"
                        if v.me
                        else f"Ton adversaire a révélé un échec de {v.mine(attacker)} contre ton roi."
                    ),
                    "découvrir un échec",
                    [_arrow(square, target)],
                )
            if threat(m.after, square, target):
                victim = other.piece_type
                return _idea(
                    IdeaKind.DISCOVERED,
                    lambda v, attacker=attacker, victim=victim: (
                        f"Ce coup découvre une attaque de {v.mine(attacker)} sur {v.theirs(victim)}."
                    ),
                    f"découvrir une attaque sur {a(victim)}",
                    [_arrow(square, target)],
                )
    return None


def _pin(m: _Move) -> MoveIdea | None:
    """La pièce jouée cloue une pièce adverse devant une pièce plus précieuse (ou le roi)."""
    mover = m.after.piece_type_at(m.move.to_square)
    if mover not in _DIRECTIONS:
        return None
    for step in _DIRECTIONS[mover]:
        ray = _ray(m.after, m.move.to_square, step)
        if not ray:
            continue
        first = m.after.piece_at(ray[-1])
        if first is None or first.color == m.color or first.piece_type == chess.KING:
            continue
        behind = _ray(m.after, ray[-1], step)
        if not behind:
            continue
        second = m.after.piece_at(behind[-1])
        if second is None or second.color == m.color:
            continue
        if (
            second.piece_type != chess.KING
            and PIECE_VALUES[second.piece_type] <= PIECE_VALUES[first.piece_type]
        ):
            continue
        if m.move.to_square in m.after.attacks(ray[-1]):
            continue  # la pièce « clouée » peut prendre la pièce qui cloue
        behind_defended = m.after.is_attacked_by(not m.color, behind[-1])
        if (
            second.piece_type != chess.KING
            and behind_defended
            and PIECE_VALUES[second.piece_type] <= PIECE_VALUES[mover]
        ):
            continue  # prendre la pièce de derrière ne rapporterait rien
        pinned, back = first.piece_type, second.piece_type
        return _idea(
            IdeaKind.PIN,
            lambda v, pinned=pinned, back=back: (
                f"{v.mine(mover).capitalize()} cloue {v.theirs(pinned)} sur {v.theirs(back)}."
            ),
            f"clouer {a(pinned)}",
            [_arrow(m.move.to_square, behind[-1])],
        )
    return None


def _defence(m: _Move) -> MoveIdea | None:
    """La pièce jouée défend une pièce du camp qui était en prise."""
    for square in m.after.attacks(m.move.to_square):
        piece = m.after.piece_at(square)
        if piece is None or piece.color != m.color or square == m.move.to_square:
            continue
        if m.before.piece_at(square) != piece:
            continue
        if hanging(m.before, square) and not hanging(m.after, square):
            defended = piece.piece_type
            return _idea(
                IdeaKind.DEFENCE,
                lambda v, defended=defended: (
                    f"Ce coup défend {v.mine(defended)}, qui était en prise."
                ),
                f"défendre {a(defended)} attaqué{'e' if _fem(defended) else ''}",
                [_arrow(m.move.to_square, square)],
            )
    return None


def _safety(m: _Move) -> MoveIdea | None:
    """La pièce jouée était en prise et se met sur une case sûre."""
    if m.piece_type in (chess.KING, chess.PAWN) or m.before.is_capture(m.move):
        return None
    if hanging(m.before, m.move.from_square) and not hanging(m.after, m.move.to_square):
        mover = m.piece_type
        return _idea(
            IdeaKind.SAFETY,
            lambda v: f"{v.mine(mover).capitalize()} se met sur une case plus sûre.",
            f"mettre {a(mover)} à l'abri",
        )
    return None


def _passed_pawn(m: _Move) -> MoveIdea | None:
    if m.piece_type != chess.PAWN or m.move.promotion:
        return None
    if not _passed(m.after, m.move.to_square, m.color):
        return None
    if not _passed(m.before, m.move.from_square, m.color):
        return None  # il devient passé : `_passed_created` le dit
    if _own_pawn_ahead(m.after, m.move.to_square, m.color):
        return None  # pion doublé : c'est celui de devant qui est passé
    file = chess.square_file(m.move.to_square)
    end = chess.square(file, 7 - _back_rank(m.color))
    return _idea(
        IdeaKind.PASSED_PAWN,
        lambda v: (
            "Les pions passés doivent être poussés !"
            if v.me
            else "Ton adversaire pousse son pion passé vers la promotion."
        ),
        "pousser un pion passé",
        [_arrow(m.move.to_square, end)],
    )


def _outpost(m: _Move) -> MoveIdea | None:
    """Cavalier dans le camp adverse, hors d'atteinte des pions adverses, soutenu par un pion."""
    if m.piece_type != chess.KNIGHT:
        return None
    square = m.move.to_square
    file, rank = chess.square_file(square), chess.square_rank(square)
    in_enemy_half = rank >= 4 if m.color == chess.WHITE else rank <= 3
    if not in_enemy_half:
        return None
    for pawn in m.after.pieces(chess.PAWN, not m.color):
        if abs(chess.square_file(pawn) - file) != 1:
            continue
        pawn_rank = chess.square_rank(pawn)
        if (m.color == chess.WHITE and pawn_rank > rank) or (
            m.color == chess.BLACK and pawn_rank < rank
        ):
            return None  # un pion adverse peut encore venir le chasser
    supports = m.after.attackers(m.color, square) & m.after.pieces(chess.PAWN, m.color)
    if not supports:
        return None
    name = chess.square_name(square)
    return _idea(
        IdeaKind.OUTPOST,
        lambda v: (
            f"Bonne idée de prendre l'avant-poste en {name}."
            if v.me
            else f"Son cavalier s'installe sur un avant-poste en {name}."
        ),
        "prendre un avant-poste avec un cavalier",
        [_arrow(next(iter(supports)), square)],
    )


def _open_file(m: _Move) -> MoveIdea | None:
    """Tour qui arrive sur une colonne sans pion de son camp."""
    if m.piece_type != chess.ROOK or m.before.is_capture(m.move):
        return None
    if chess.square_file(m.move.from_square) == chess.square_file(m.move.to_square):
        return None
    file = chess.square_file(m.move.to_square)
    own = [p for p in m.after.pieces(chess.PAWN, m.color) if chess.square_file(p) == file]
    if own:
        return None
    step = (0, 1) if m.color == chess.WHITE else (0, -1)
    ray = _ray(m.after, m.move.to_square, step)
    last = m.after.piece_at(ray[-1]) if ray else None
    if last is not None and last.color == m.color:
        ray = ray[:-1]  # la flèche s'arrête avant une pièce de son camp
    if len(ray) < OPEN_FILE_MIN_SQUARES:
        return None
    enemy = [p for p in m.after.pieces(chess.PAWN, not m.color) if chess.square_file(p) == file]
    kind = "semi-ouverte" if enemy else "ouverte"
    return _idea(
        IdeaKind.OPEN_FILE,
        lambda v: f"{v.mine(chess.ROOK).capitalize()} se place sur une colonne {kind}.",
        f"placer une tour sur une colonne {kind}",
        [_arrow(m.move.to_square, ray[-1])],
    )


def _castle(m: _Move) -> MoveIdea | None:
    if not m.before.is_castling(m.move):
        return None
    return _idea(
        IdeaKind.CASTLE,
        lambda v: (
            "Tu mets ton roi à l'abri en roquant."
            if v.me
            else "Ton adversaire met son roi à l'abri en roquant."
        ),
        "roquer",
    )


def _development_square(
    board: chess.Board, square: chess.Square, color: chess.Color
) -> chess.Square | None:
    """Meilleure case de développement d'une pièce encore chez elle, parmi celles qu'elle
    peut atteindre : sûre (pas attaquée par un pion adverse, pas perdue sans défense), qui
    contrôle le plus le centre, sans bloquer un pion central encore chez lui, puis la plus
    mobile, puis la plus proche."""
    piece = board.piece_at(square)
    if piece is None:
        return None
    best: tuple[tuple[int, int, int, int], chess.Square] | None = None
    for target in board.attacks(square):
        occupant = board.piece_at(target)
        if occupant is not None:
            continue
        test = board.copy(stack=False)
        test.remove_piece_at(square)
        test.set_piece_at(target, piece)
        enemy_pawns = test.attackers(not color, target) & test.pieces(chess.PAWN, not color)
        if enemy_pawns:
            continue
        if test.is_attacked_by(not color, target) and not test.is_attacked_by(color, target):
            continue
        behind = target - 8 if color == chess.WHITE else target + 8
        start_rank = 1 if color == chess.WHITE else 6
        blocks = (
            0 <= behind < 64
            and chess.square_file(target) in (3, 4)
            and chess.square_rank(behind) == start_rank
            and test.piece_at(behind) == chess.Piece(chess.PAWN, color)
        )
        attacks = test.attacks(target)
        score = (
            0 if blocks else 1,
            len(attacks & CENTER),
            len(attacks),
            -chess.square_distance(square, target),
        )
        if best is None or score > best[0]:
            best = (score, target)
    return None if best is None else best[1]


def _freed_piece(m: _Move) -> MoveIdea | None:
    """Le coup ouvre une ligne à un fou encore sur sa première rangée : flèche vers sa
    meilleure case de développement (e3 → f1-d3 dans le système de Londres)."""
    rank = _back_rank(m.color)
    for square in m.after.pieces(chess.BISHOP, m.color):
        if chess.square_rank(square) != rank or square == m.move.to_square:
            continue
        before = m.before.attacks(square) & ~m.before.occupied
        after = m.after.attacks(square) & ~m.after.occupied
        if not (after & ~before):
            continue
        target = _development_square(m.after, square, m.color)
        if target is None:
            continue
        return _idea(
            IdeaKind.FREED_PIECE,
            lambda v: f"Ce coup permet à {v.mine(chess.BISHOP)} d'entrer en jeu.",
            "préparer le développement d'un fou",
            [_arrow(square, target)],
        )
    return None


def _castling_ready(m: _Move) -> MoveIdea | None:
    """Le roque devient possible grâce au coup (pièces écartées du chemin)."""
    if m.before.is_castling(m.move):
        return None
    probe = _null_move(m.after)
    if probe is None:
        return None
    before = {mv for mv in m.before.generate_castling_moves()}
    for castle in probe.generate_castling_moves():
        if castle in before:
            continue
        king = castle.from_square
        side = 6 if chess.square_file(castle.to_square) > chess.square_file(king) else 2
        target = chess.square(side, chess.square_rank(king))
        return _idea(
            IdeaKind.CASTLING_READY,
            lambda v: "Ce coup prépare le roque." if v.me else "Ton adversaire prépare son roque.",
            "préparer le roque",
            [_arrow(king, target)],
        )
    return None


def _development(m: _Move) -> MoveIdea | None:
    """Cavalier, fou ou dame qui quitte sa première rangée (vers le centre)."""
    if chess.square_rank(m.move.from_square) != _back_rank(m.color):
        return None
    if m.piece_type == chess.QUEEN:
        return _idea(
            IdeaKind.DEVELOPMENT,
            lambda v: (
                "Ta dame sort de sa case de départ."
                if v.me
                else "Ton adversaire développe sa dame en la faisant sortir de sa case de départ."
            ),
            "développer la dame",
        )
    if m.piece_type not in (chess.KNIGHT, chess.BISHOP) or m.before.is_capture(m.move):
        return None
    center = m.after.attacks(m.move.to_square) & CENTER
    piece = m.piece_type
    if piece == chess.KNIGHT:

        def build(v: Voice) -> str:
            who = v.mine(chess.KNIGHT).capitalize()
            if not center:
                return f"{who} entre en jeu."
            return f"{who} entre en jeu, avec vue sur le centre."

    else:

        def build(v: Voice) -> str:
            who = v.mine(chess.BISHOP).capitalize()
            return f"{who} entre en jeu et vise le centre." if center else f"{who} entre en jeu."

    arrows = [_arrow(m.move.to_square, s) for s in sorted(center)][:2]
    return _idea(IdeaKind.DEVELOPMENT, build, f"développer {a(piece)}", arrows)


def _center_pawn(m: _Move) -> MoveIdea | None:
    """Pion d ou e qui quitte sa case de départ : les cases qu'il contrôle."""
    if m.piece_type != chess.PAWN or chess.square_file(m.move.from_square) not in (3, 4):
        return None
    if chess.square_rank(m.move.from_square) != (1 if m.color == chess.WHITE else 6):
        return None
    if m.move.to_square not in CENTER:
        return None
    controlled = m.after.attacks(m.move.to_square)
    text = _squares(controlled)
    return _idea(
        IdeaKind.CENTER_PAWN,
        lambda v: (
            f"{v.mine(chess.PAWN).capitalize()} prend le centre et contrôle les cases {text}."
        ),
        "prendre le centre",
    )


def _follow_up(m: _Move, shown: set[tuple[str, str]]) -> MoveIdea | None:
    """Ce que le coup permet au même camp au coup suivant (si l'adversaire « passait ») : un
    mat, une fourchette ou une prise qui rapporte, **nouveau** grâce au coup."""
    probe = _null_move(m.after)
    if probe is None:
        return None
    best: tuple[int, str, chess.Move, chess.PieceType | None] | None = None
    for follow in probe.legal_moves:
        if (chess.square_name(follow.from_square), chess.square_name(follow.to_square)) in shown:
            continue
        if hanging(m.after, follow.from_square):
            continue  # l'adversaire prendrait d'abord la pièce qui menace
        test = probe.copy(stack=False)
        test.push(follow)
        if test.is_checkmate():
            candidate = (100, "mate", follow, None)
        elif probe.is_capture(follow):
            gain = material_won(probe, follow)
            if gain < FOLLOW_UP_MIN_GAIN or _gain_before(m.before, follow) >= gain:
                continue
            candidate = (gain, "win", follow, probe.piece_type_at(follow.to_square))
        else:
            if material_sacrificed(probe, follow) > 0:
                continue
            targets = _targets(test, follow.to_square)
            if len(targets) < 2:
                continue
            values = sorted((_value(test, t) or 100 for t in targets), reverse=True)
            gain = values[1]
            if gain < FOLLOW_UP_MIN_GAIN or _fork_before(m.before, follow):
                continue
            candidate = (gain, "fork", follow, None)
        if best is None or candidate[0] > best[0]:
            best = candidate
    if best is None:
        return None
    _, kind, follow, victim = best
    name = chess.square_name(follow.to_square)
    arrows = [_arrow(follow.from_square, follow.to_square)]
    if kind == "mate":
        return _idea(
            IdeaKind.MATE_THREAT,
            lambda v: (
                f"Ce coup menace le mat en {name}."
                if v.me
                else f"Ton adversaire menace le mat en {name}."
            ),
            "menacer le mat",
            arrows,
        )
    if kind == "fork":
        return _idea(
            IdeaKind.FOLLOW_UP,
            lambda v: (
                f"Ce coup prépare une fourchette en {name}."
                if v.me
                else f"Ton adversaire prépare une fourchette en {name}."
            ),
            "préparer une fourchette",
            arrows,
        )
    assert victim is not None
    return _idea(
        IdeaKind.FOLLOW_UP,
        lambda v: (
            f"Ce coup menace de prendre {v.theirs(victim)} en {name}."
            if v.me
            else f"Ton adversaire menace de prendre {v.theirs(victim)} en {name}."
        ),
        f"menacer de gagner {a(victim)}",
        arrows,
    )


def _gain_before(before: chess.Board, follow: chess.Move) -> int:
    """Gain du même coup avant le coup joué (0 s'il n'était pas possible)."""
    if follow not in before.legal_moves or not before.is_capture(follow):
        return 0
    return material_won(before, follow)


def _fork_before(before: chess.Board, follow: chess.Move) -> bool:
    if follow not in before.legal_moves:
        return False
    test = before.copy(stack=False)
    test.push(follow)
    return len(_targets(test, follow.to_square)) >= 2


def _check(m: _Move) -> MoveIdea | None:
    if not m.after.is_check():
        return None
    return _idea(
        IdeaKind.CHECK,
        lambda v: "Échec au roi adverse !" if v.me else "Ton adversaire te met en échec.",
        "donner un échec",
    )


def move_ideas(
    before: chess.Board, move: chess.Move, recapture_square: chess.Square | None = None
) -> list[MoveIdea]:
    """Idées du coup `move` joué dans `before`, de la plus importante à la moins importante.

    `recapture_square` : case de la prise adverse qui précède (une prise sur cette case est
    une reprise). Vide si rien n'est reconnu.
    """
    m = _Move.of(before, move)
    if m.after.is_checkmate():
        return [
            _idea(
                IdeaKind.MATE,
                lambda v: "Échec et mat !" if v.me else "Ton adversaire fait échec et mat.",
                "faire échec et mat",
            )
        ]
    ideas: list[MoveIdea | None] = [_capture(m, recapture_square), _weak_pawns(m)]
    if move.promotion:
        promoted = move.promotion
        ideas.append(
            _idea(
                IdeaKind.PROMOTION,
                lambda v: f"{v.mine(chess.PAWN).capitalize()} devient {a(promoted)} !",
                "promouvoir un pion",
            )
        )
    ideas += [_passed_created(m), _check_escape(m)]
    direct = _fork_and_threat(m)
    ideas += [i for i in direct if i.kind is IdeaKind.FORK]
    shown = {(arrow.orig, arrow.dest) for idea in direct for arrow in idea.arrows}
    follow = _follow_up(m, shown)
    if follow is not None and follow.kind is IdeaKind.MATE_THREAT:
        ideas.append(follow)
    ideas += [_discovered(m), _pin(m)]
    ideas += [i for i in direct if i.kind is IdeaKind.THREAT]
    if follow is not None and follow.kind is IdeaKind.FOLLOW_UP:
        ideas.append(follow)
    ideas += [
        _defence(m),
        _passed_pawn(m),
        _outpost(m),
        _safety(m),
        _open_file(m),
        _castle(m),
        _center_pawn(m),
        _development(m),
        _freed_piece(m),
        _castling_ready(m),
        _better_square(m),
    ]
    found = [i for i in ideas if i is not None]
    if not any(i.kind in (IdeaKind.DISCOVERED, IdeaKind.FORK) for i in found):
        check = _check(m)
        if check is not None:
            found.append(check)
    return found


# Idées tactiques (prises, menaces, échecs…) ; les autres sont des idées de position
# (développement, pion passé, colonne ouverte…). Une phrase ne mélange pas les deux.
TACTICAL = frozenset(
    {
        IdeaKind.MATE,
        IdeaKind.RECAPTURE,
        IdeaKind.CAPTURE,
        IdeaKind.EXCHANGE,
        IdeaKind.WEAK_PAWNS,
        IdeaKind.PASSED_CREATED,
        IdeaKind.PROMOTION,
        IdeaKind.CHECK_ESCAPE,
        IdeaKind.FORK,
        IdeaKind.MATE_THREAT,
        IdeaKind.DISCOVERED,
        IdeaKind.PIN,
        IdeaKind.THREAT,
        IdeaKind.FOLLOW_UP,
        IdeaKind.DEFENCE,
        IdeaKind.CHECK,
    }
)


def said(ideas: Sequence[MoveIdea]) -> list[MoveIdea]:
    """Les idées dites dans la phrase : la 1re, et la suivante du même genre (`TACTICAL` ou
    non), au plus `MAX_IDEAS`."""
    if not ideas:
        return []
    first = ideas[0]
    group = first.kind in TACTICAL
    same = [i for i in ideas[1:] if (i.kind in TACTICAL) == group]
    return [first, *same[: MAX_IDEAS - 1]]


# Idées dont les flèches priment sur la suite d'échanges d'une prise (Chess.com ne montre
# alors que la fourchette, la menace…).
_STRONG = frozenset(
    {
        IdeaKind.FORK,
        IdeaKind.THREAT,
        IdeaKind.PIN,
        IdeaKind.DISCOVERED,
        IdeaKind.MATE_THREAT,
        IdeaKind.FOLLOW_UP,
    }
)


def idea_arrows(ideas: Sequence[MoveIdea]) -> list[CoachArrow]:
    """Flèches orange des idées dites dans la phrase (`said`), sans doublon. La suite
    d'échanges d'une prise s'efface devant une fourchette, une menace, un clouage…"""
    arrows: list[CoachArrow] = []
    chosen = said(ideas)
    strong = any(i.kind in _STRONG for i in chosen)
    for idea in chosen:
        if strong and idea.kind in (IdeaKind.CAPTURE, IdeaKind.EXCHANGE):
            continue
        for arrow in idea.arrows:
            if all((a.orig, a.dest) != (arrow.orig, arrow.dest) for a in arrows):
                arrows.append(arrow)
    return arrows[:MAX_ARROWS]


# --- Phrase d'un coup ---------------------------------------------------------------------

# Phrases générales, quand aucune idée n'est reconnue (fixes : leur audio est pré-généré).
GENERAL: dict[MoveCategory, tuple[tuple[str, ...], tuple[str, ...]]] = {
    MoveCategory.BEST: (
        (
            "Bien joué ! J'aurais fait la même chose.",
            "Très bien ! C'est clairement le coup qui convient.",
            "Oui ! Bonne initiative.",
        ),
        (
            "Ton adversaire a joué l'un des meilleurs coups possibles.",
            "Son choix me plaît !",
            "Ton adversaire trouve le meilleur coup.",
        ),
    ),
    MoveCategory.EXCELLENT: (
        (
            "Très bien joué, c'est presque le meilleur coup.",
            "Bon choix : l'écart avec le meilleur coup est minime.",
            "Très bien, tu restes au plus près du meilleur coup.",
        ),
        (
            "Ton adversaire joue très bien.",
            "Très bien joué de sa part.",
            "Ton adversaire reste au plus près du meilleur coup.",
        ),
    ),
    MoveCategory.GOOD: (
        (
            "Un bon coup, il y avait juste un peu mieux.",
            "Correct : il y avait légèrement mieux.",
            "Bon coup, tu ne perds presque rien.",
        ),
        (
            "Un bon coup de ton adversaire, il y avait un peu mieux.",
            "Ton adversaire joue correctement.",
            "Bon coup de ton adversaire, il ne perd presque rien.",
        ),
    ),
    MoveCategory.BOOK: (
        (
            "Un coup de théorie.",
            "Tu suis la théorie de l'ouverture.",
            "C'est un coup théorique.",
        ),
        (
            "Ton adversaire suit la théorie.",
            "Un coup de théorie de ton adversaire.",
            "Ton adversaire connaît son ouverture.",
        ),
    ),
    MoveCategory.FORCED: (
        ("C'était le seul coup possible.",),
        ("C'était son seul coup possible.",),
    ),
}


def general_texts() -> list[str]:
    """Toutes les phrases générales (pour pré-générer leur audio)."""
    return [t for both in GENERAL.values() for side in both for t in side]


def _general(category: MoveCategory, me: bool, ply: int) -> str:
    both = GENERAL.get(category, GENERAL[MoveCategory.GOOD])
    options = both[0] if me else both[1]
    return options[ply % len(options)]  # sans hasard : la même phrase à chaque affichage


def _sentence(ideas: Sequence[MoveIdea], me: bool) -> str:
    return " ".join(i.text_self if me else i.text_opponent for i in said(ideas))


def _first_infinitive(ideas: Sequence[MoveIdea]) -> str | None:
    for idea in ideas:
        if idea.kind is not IdeaKind.CHECK:
            return idea.infinitive
    return ideas[0].infinitive if ideas else None


@dataclass(frozen=True, slots=True)
class MoveText:
    """La phrase d'un coup dans les deux voix, et les flèches de l'entraîneur."""

    self_text: str
    opponent_text: str
    arrows: tuple[CoachArrow, ...]


@dataclass(frozen=True, slots=True)
class EngineFacts:
    """Ce que l'analyse Stockfish dit d'un coup, pour les idées que l'échiquier seul ne voit
    pas. Chances de gain (win % de Lichess) **du point de vue de celui qui joue**."""

    win_before: float | None = None
    win_after: float | None = None
    mate_against_before: bool = False  # l'adversaire avait un mat forcé avant le coup
    mate_against_after: bool = False  # … et après
    only_move: bool = False  # le meilleur coup était le seul bon (2e ligne bien moins bonne)


def _mate_for(score: Score | None, color: chess.Color) -> bool:
    return (
        score is not None and score.mate is not None and (score.mate > 0) == (color == chess.WHITE)
    )


def engine_facts(analysis: GameAnalysis, index: int) -> EngineFacts:
    """`EngineFacts` du coup n° `index` (0 = premier coup) d'une partie analysée."""
    move = analysis.report.moves[index]
    color = chess.WHITE if move.is_white else chess.BLACK
    positions = analysis.positions
    before = positions[index] if index < len(positions) else None
    after = positions[index + 1] if index + 1 < len(positions) else None
    only = False
    if before is not None and len(before.lines) >= 2:
        first = win_percent(before.lines[0].score, color)
        second = win_percent(before.lines[1].score, color)
        only = first - second >= ONLY_MOVE_GAP
    return EngineFacts(
        win_before=move.win_before,
        win_after=move.win_after,
        mate_against_before=_mate_for(before.score if before else None, not color),
        mate_against_after=_mate_for(after.score if after else None, not color),
        only_move=only,
    )


def _move_gain(board: chess.Board, move: chess.Move) -> tuple[int, chess.PieceType]:
    """Matériel qu'un coup gagne : prise (échange simple) ou fourchette (la pièce qui ne
    pourra pas être sauvée), et la pièce gagnée."""
    if board.is_capture(move):
        return material_won(board, move), board.piece_type_at(move.to_square) or chess.PAWN
    if material_sacrificed(board, move) > 0:
        return 0, chess.PAWN
    after = board.copy(stack=False)
    after.push(move)
    targets = _targets(after, move.to_square)
    pieces = [t for t in targets if after.piece_type_at(t) != chess.KING]
    if len(targets) < 2 or not pieces:
        return 0, chess.PAWN
    # Avec un échec, le roi doit bouger : la plus précieuse tombe ; sinon la moins précieuse.
    victim = pieces[0] if len(pieces) < len(targets) else pieces[1]
    return _value(after, victim), after.piece_type_at(victim) or chess.PAWN


def _engine_ideas(
    before: chess.Board,
    move: chess.Move,
    best_uci: str | None,
    facts: EngineFacts,
) -> list[MoveIdea]:
    """Idées d'un coup sans faute tirées du moteur : mat empêché, tournant de la partie, gain
    manqué alors qu'on reste gagnant."""
    ideas: list[MoveIdea] = []
    if facts.mate_against_before and not facts.mate_against_after:
        ideas.append(
            _idea(
                IdeaKind.PREVENTED_MATE,
                lambda v: (
                    "Tu évites le mat que ton adversaire préparait."
                    if v.me
                    else "Ton adversaire t'a empêché de mater."
                ),
                "éviter le mat",
            )
        )
    win_before, win_after = facts.win_before, facts.win_after
    if (
        win_before is not None
        and win_after is not None
        and win_before <= TURNING_BEFORE_MAX
        and win_after >= TURNING_AFTER_MIN
        and win_after - win_before >= TURNING_MIN_GAIN
    ):
        ideas.append(
            _idea(
                IdeaKind.TURNING_POINT,
                lambda v: (
                    "Ce coup change le cours de la partie !"
                    if v.me
                    else "Ce coup de ton adversaire change le cours de la partie."
                ),
                "changer le cours de la partie",
            )
        )
    if best_uci and win_after is not None and win_after >= MISSED_WIN_STILL_WINNING:
        best = chess.Move.from_uci(best_uci)
        gain, victim = (
            _move_gain(before, best)
            if best != move and best in before.legal_moves
            else (0, chess.PAWN)
        )
        if gain - _move_gain(before, move)[0] >= MISSED_WIN_MIN_GAIN:
            ideas.append(
                _idea(
                    IdeaKind.MISSED_WIN,
                    lambda v: (
                        f"Tu avais {a(victim)} à gagner, mais tu restes gagnant."
                        if v.me
                        else f"Ton adversaire avait {a(victim)} à gagner."
                    ),
                    f"gagner {a(victim)}",
                )
            )
    return ideas


def _fault_text(
    me: bool,
    category: MoveCategory,
    missed: MissKind | None,
    best: Sequence[MoveIdea],
    best_san: str,
    reply: Sequence[MoveIdea],
    reply_captured: chess.PieceType | None,
    played_infinitive: str | None = None,
    only_move: bool = False,
) -> str:
    """« Ton meilleur coup était de … Tu as permis à ton adversaire de … » (et l'inverse)."""
    parts: list[str] = []
    best_inf = _first_infinitive(best)
    if best_inf is not None and best_inf == played_infinitive:
        best_inf = None  # même idée que le coup joué (« reprendre ») : on nomme le coup
    if only_move and best_san:
        parts.append(
            f"Tu as manqué le seul coup qui tenait : {best_san}."
            if me
            else "Ton adversaire n'avait qu'un seul bon coup et il lui a échappé."
        )
    elif category is MoveCategory.MISS and missed is MissKind.CAPTURE and best_inf:
        parts.append(
            f"Tu as laissé passer une occasion {de(best_inf)}."
            if me
            else f"Ton adversaire a manqué une occasion {de(best_inf)}."
        )
    elif category is MoveCategory.MISS and missed is MissKind.OPPORTUNITY:
        parts.append(
            "Tu n'as pas puni la faute de ton adversaire."
            if me
            else "Ton adversaire n'a pas puni ta faute."
        )
        if best_inf:
            parts.append(f"{'Ton' if me else 'Son'} meilleur coup était {de(best_inf)}.")
    elif best_inf:
        parts.append(f"{'Ton' if me else 'Son'} meilleur coup était {de(best_inf)}.")
    else:
        parts.append(f"Il y avait mieux : {best_san}." if best_san else "Il y avait mieux.")
    reply_inf = _first_infinitive(reply)
    if me and reply_captured is not None:
        hang = reply_captured
        prefix = "Aïe ! " if category is MoveCategory.BLUNDER else ""
        parts.append(f"{prefix}Tu as laissé {SELF.mine(hang)} en prise.")
    elif me and reply_inf:
        parts.append(f"Tu as permis à ton adversaire {de(reply_inf)}.")
    elif not me and reply_inf:
        parts.append(f"Tu as une chance {de(reply_inf)}.")
    return " ".join(parts)


def move_text(
    before: chess.Board,
    move: chess.Move,
    category: MoveCategory,
    best_uci: str | None = None,
    reply_uci: str | None = None,
    missed: MissKind | None = None,
    recapture_square: chess.Square | None = None,
    ply: int = 0,
    facts: EngineFacts | None = None,
) -> MoveText:
    """Phrase et flèches de l'entraîneur d'un coup de partie analysée.

    Coup sans faute : la phrase des idées du coup (précédée d'une idée du moteur, `facts` :
    mat empêché, tournant, gain manqué), sinon une phrase générale, et leurs flèches orange.
    Faute : ce qu'il fallait jouer (flèche verte) et la meilleure réponse adverse (flèche
    `REPLY`, rouge ou bleue selon qui regarde). `ply` choisit, sans hasard, la phrase générale.
    """
    facts = facts or EngineFacts()
    ideas = move_ideas(before, move, recapture_square)
    if category not in FAULTS:
        engine = _engine_ideas(before, move, best_uci, facts)[:1]
        board_ideas = said(ideas)[: MAX_IDEAS - len(engine)]
        shown = [*engine, *board_ideas]
        if shown:
            self_text = " ".join(i.text_self for i in shown)
            opponent_text = " ".join(i.text_opponent for i in shown)
        else:
            self_text = _general(category, True, ply)
            opponent_text = _general(category, False, ply)
        if category is MoveCategory.GREAT:
            self_text = "Le seul bon coup ! " + self_text
            opponent_text = "Ton adversaire trouve le seul bon coup. " + opponent_text
        elif category is MoveCategory.BRILLIANT:
            self_text = "Brillant ! " + self_text
            opponent_text = "Coup brillant de ton adversaire ! " + opponent_text
        return MoveText(self_text, opponent_text, tuple(idea_arrows(board_ideas)))

    best_ideas: list[MoveIdea] = []
    best_san = ""
    arrows: list[CoachArrow] = []
    if best_uci:
        best = chess.Move.from_uci(best_uci)
        if best in before.legal_moves:
            best_ideas = move_ideas(before, best, recapture_square)
            best_san = before.san(best)
            arrows.append(CoachArrow(best_uci[:2], best_uci[2:4], CoachArrowColor.GREEN))
    reply_ideas: list[MoveIdea] = []
    captured: chess.PieceType | None = None
    if reply_uci:
        after = before.copy(stack=False)
        after.push(move)
        reply = chess.Move.from_uci(reply_uci)
        if reply in after.legal_moves:
            recapture = move.to_square if before.is_capture(move) else None
            reply_ideas = move_ideas(after, reply, recapture)
            if after.is_capture(reply) and material_won(after, reply) > 0:
                captured = after.piece_type_at(reply.to_square) or chess.PAWN
            if all((a.orig, a.dest) != (reply_uci[:2], reply_uci[2:4]) for a in arrows):
                arrows.append(CoachArrow(reply_uci[:2], reply_uci[2:4], CoachArrowColor.REPLY))
    played = _first_infinitive(ideas)
    only = facts.only_move and bool(best_uci) and best_uci != move.uci()
    return MoveText(
        _fault_text(
            True, category, missed, best_ideas, best_san, reply_ideas, captured, played, only
        ),
        _fault_text(
            False, category, missed, best_ideas, best_san, reply_ideas, captured, played, only
        ),
        tuple(arrows),
    )


def text_for(analysis: GameAnalysis, index: int, chess960: bool = False) -> MoveText:
    """`move_text` du coup n° `index` (0 = premier coup) d'une partie analysée : position,
    reprise (prise précédente), meilleur coup, réponse adverse, manqué et faits du moteur."""
    moves = analysis.report.moves
    move = moves[index]
    board = chess.Board(move.fen_before, chess960=chess960)
    recapture: chess.Square | None = None
    if index > 0:
        previous = moves[index - 1]
        previous_move = chess.Move.from_uci(previous.uci)
        if chess.Board(previous.fen_before, chess960=chess960).is_capture(previous_move):
            recapture = previous_move.to_square
    positions = analysis.positions
    reply = positions[index + 1].best_move if index + 1 < len(positions) else None
    return move_text(
        board,
        chess.Move.from_uci(move.uci),
        move.category,
        move.best_move,
        reply,
        move.missed,
        recapture,
        ply=move.ply,
        facts=engine_facts(analysis, index),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI : idées, flèches et phrase de chaque coup d'une partie (coups en SAN)."""
    parser = argparse.ArgumentParser(description="Idée de chaque coup d'une partie.")
    parser.add_argument("moves", help="coups en SAN, ex. « 1. d4 d5 2. Bf4 »")
    args = parser.parse_args(argv)
    board = chess.Board()
    recapture: chess.Square | None = None
    tokens = [t for t in args.moves.split() if not t.rstrip(".").isdigit() and "." not in t]
    for ply, san in enumerate(tokens, 1):
        try:
            move = board.parse_san(san)
        except ValueError:
            print(f"Coup illisible : {san}", file=sys.stderr)
            return 1
        ideas = move_ideas(board, move, recapture)
        number = f"{(ply + 1) // 2}{'.' if ply % 2 else '…'}"
        arrows = " ".join(f"{a.orig}→{a.dest}" for a in idea_arrows(ideas))
        print(f"{number}{san:<8} {arrows:<22} {_sentence(ideas, True) or '—'}")
        recapture = move.to_square if board.is_capture(move) else None
        board.push(move)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
