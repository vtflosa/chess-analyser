"""Commentaires standards, sans LLM, pour les coups qui n'ont rien à expliquer.

Coup théorique (livre d'ouverture), meilleur coup, excellent ou bon coup : un texte
préparé est renvoyé tout de suite (pas d'appel réseau, pas de quota). Les autres coups
(brillant, très bon, imprécision, erreur, gaffe, forcé) passent par le coach LLM.

Plusieurs formulations par catégorie, choisies selon le demi-coup (même texte à chaque
fois pour un même coup). Le style suit celui du coach : `coach` et `detailed` tutoient,
`short` est neutre et impersonnel. La notation est convertie en français oral
(`Nf3` → « cavalier f3 ») comme dans les commentaires du LLM.
"""

import re

import chess

from chess_analyzer.analysis.book import load_book
from chess_analyzer.models import CoachStyle, GameAnalysis, MoveCategory, MoveEval
from chess_analyzer.speech.text import speakable
from chess_analyzer.translate import opening_fr

STANDARD_PROVIDER = "standard"
_PAWN_START = re.compile(r"[a-h](?:[1-8]| prend)")
STANDARD_LABEL = "Commentaire standard"

_COACH = {
    MoveCategory.BOOK: (
        "{move} est un coup théorique{opening} : tu suis les lignes connues de l'ouverture.",
        "Coup de théorie{opening}. C'est la suite classique, rien à signaler.",
        "{move} fait partie de la théorie{opening} : tu connais bien ton ouverture.",
    ),
    MoveCategory.BEST: (
        (
            "{move} : c'est le meilleur coup, celui que choisit Stockfish. "
            "Tes chances de gain restent à {after} %."
        ),
        "Bien vu, {move} est exactement le coup du moteur. Rien à redire.",
        "{move}, c'est le meilleur coup de la position. Continue comme ça !",
    ),
    MoveCategory.EXCELLENT: (
        "{move} est un excellent coup, presque aussi fort que {best}, le choix de Stockfish.",
        "Excellent, {move} : la différence avec le meilleur coup, {best}, est minime.",
    ),
    MoveCategory.GOOD: (
        (
            "{move} est un bon coup. Stockfish préférait {best}, mais l'écart est faible : "
            "tu passes de {before} à {after} % de chances de gain."
        ),
        "Bon coup. {best} était un peu plus précis, mais {move} garde l'essentiel de ta position.",
        "{move} tient la route : tu ne perds presque rien par rapport au meilleur coup, {best}.",
    ),
}

_SHORT = {
    MoveCategory.BOOK: ("Coup théorique{opening}.",),
    MoveCategory.BEST: ("Meilleur coup : {move}, celui recommandé par Stockfish.",),
    MoveCategory.EXCELLENT: ("Excellent coup, presque aussi fort que {best}.",),
    MoveCategory.GOOD: ("Bon coup ; {best} était légèrement plus précis.",),
}

# Phrase ajoutée en style détaillé.
_DETAILED = {
    MoveCategory.BOOK: (
        " Dans l'ouverture, suivre la théorie permet de développer ses pièces et de se battre "
        "pour le centre sans perdre de temps."
    ),
    MoveCategory.BEST: (
        " Trouver le coup du moteur, c'est garder toute la valeur de ta position : "
        "tes chances de gain passent de {before} à {after} %."
    ),
    MoveCategory.EXCELLENT: (
        " Un si petit écart n'a pas d'importance en pratique : "
        "tes chances de gain passent de {before} à {after} %."
    ),
    MoveCategory.GOOD: (
        " Ce genre de petite imprécision compte peu : l'essentiel est de garder une position "
        "saine et de ne pas laisser de faiblesse à l'adversaire."
    ),
}


def standard_comment(
    move: MoveEval,
    best_san: str,
    style: CoachStyle = CoachStyle.COACH,
    opening_name: str | None = None,
) -> str | None:
    """Commentaire préparé du coup, ou `None` si sa catégorie demande le coach LLM."""
    if move.category not in _COACH:
        return None
    templates = _SHORT[move.category] if style is CoachStyle.SHORT else _COACH[move.category]
    template = templates[move.ply % len(templates)]
    if style is CoachStyle.DETAILED:
        template += _DETAILED[move.category]
    text = template.format(
        move=move.san,
        best=best_san,
        before=round(move.win_before),
        after=round(move.win_after),
        opening=f", dans la ligne « {opening_name} »" if opening_name else "",
    )
    spoken = speakable(text)
    # Majuscule en début de phrase, sauf devant un coup de pion (« e4 », « e prend d5 »).
    if _PAWN_START.match(spoken):
        return spoken
    return spoken[0].upper() + spoken[1:]


def standard_comment_for(
    analysis: GameAnalysis, ply: int, style: CoachStyle = CoachStyle.COACH, chess960: bool = False
) -> str | None:
    """`standard_comment` pour le demi-coup `ply` d'une partie analysée (1 = premier coup)."""
    if not 1 <= ply <= len(analysis.report.moves):
        raise ValueError(f"Demi-coup hors de la partie : {ply}")
    move = analysis.report.moves[ply - 1]
    if move.category not in _COACH:
        return None
    board = chess.Board(move.fen_before, chess960=chess960)
    best_san = board.san(chess.Move.from_uci(move.best_move))
    opening_name = None
    if move.category is MoveCategory.BOOK:
        boards = [chess.Board(p.fen, chess960=chess960) for p in analysis.positions[1 : ply + 1]]
        opening = load_book().opening_at(boards)
        opening_name = opening_fr(opening.name) if opening else None
    return standard_comment(move, best_san, style, opening_name)
