"""Commentaires standards, sans LLM, pour les coups qui n'ont rien à expliquer.

Coup théorique (livre d'ouverture), meilleur coup, « très bien » ou bon coup : une phrase
préparée est renvoyée tout de suite (pas d'appel réseau, pas de quota). Les autres coups
(brillant, excellent, imprécision, erreur, manqué, gaffe, forcé) passent par le coach LLM.

**Trois phrases fixes par catégorie** (choix de Florian), courtes et directes, tirées au
hasard pour varier : elles ne citent ni le coup, ni les chances de gain, ni l'ouverture
(affichés à côté, dans l'explication), ni le moteur. Le style du coach ne s'applique pas
ici. Leur nombre est fini (`all_standard_texts`, 24 phrases : les siennes et celles de l'adversaire) : leur audio est généré une
fois par voix, gardé sur disque (`speech/cache.py`) et relu ensuite instantanément.
"""

import random

from chess_analyzer.models import GameAnalysis, MoveCategory, MoveEval

STANDARD_PROVIDER = "standard"
STANDARD_LABEL = "Commentaire standard"

PHRASES: dict[MoveCategory, tuple[str, str, str]] = {
    MoveCategory.BEST: (
        "C'est le meilleur coup, rien à redire.",
        "Bien vu, c'est le meilleur coup.",
        "C'est le meilleur coup de la position. Continue comme ça !",
    ),
    # « Très bien » (nom de Chess.com) : presque le meilleur coup.
    MoveCategory.EXCELLENT: (
        "Très bien joué, c'est presque le meilleur coup.",
        "Très bien : l'écart avec le meilleur coup est minime.",
        "Très bien, tu restes au plus près du meilleur coup.",
    ),
    MoveCategory.GOOD: (
        "C'est un bon coup. Il y avait un peu mieux, mais l'écart est faible.",
        "C'est un bon coup : il y avait mieux, mais tu gardes l'essentiel.",
        "C'est un bon coup, tu ne perds presque rien.",
    ),
    MoveCategory.BOOK: (
        "C'est un coup théorique : tu suis les lignes connues de l'ouverture.",
        "C'est un coup de théorie. La suite classique, rien à signaler.",
        "C'est un coup théorique. Tu connais bien ton ouverture !",
    ),
}


# Les mêmes, quand le coup est celui de l'adversaire du joueur.
OPPONENT_PHRASES: dict[MoveCategory, tuple[str, str, str]] = {
    MoveCategory.BEST: (
        "Ton adversaire a joué le meilleur coup.",
        "Bien joué de sa part : c'est le meilleur coup.",
        "C'est le meilleur coup de la position pour ton adversaire.",
    ),
    MoveCategory.EXCELLENT: (
        "Ton adversaire joue très bien, c'est presque le meilleur coup.",
        "Très bien joué de sa part : l'écart avec le meilleur coup est minime.",
        "Ton adversaire reste au plus près du meilleur coup.",
    ),
    MoveCategory.GOOD: (
        "Ton adversaire joue un bon coup. Il y avait un peu mieux, mais l'écart est faible.",
        "C'est un bon coup de ton adversaire : il y avait mieux, mais il garde l'essentiel.",
        "Bon coup de ton adversaire, il ne perd presque rien.",
    ),
    MoveCategory.BOOK: (
        "Ton adversaire joue un coup théorique : il suit les lignes connues de l'ouverture.",
        "C'est un coup de théorie de ton adversaire. La suite classique, rien à signaler.",
        "Coup théorique de ton adversaire : il connaît son ouverture.",
    ),
}


def standard_comment(
    move: MoveEval, rng: random.Random | None = None, by_opponent: bool = False
) -> str | None:
    """Une des trois phrases de la catégorie du coup, au hasard ; `None` pour le coach LLM.

    `by_opponent` : coup de l'adversaire du joueur (« Ton adversaire a joué… »).
    """
    phrases = (OPPONENT_PHRASES if by_opponent else PHRASES).get(move.category)
    return (rng or random).choice(phrases) if phrases else None


def standard_comment_for(
    analysis: GameAnalysis,
    ply: int,
    rng: random.Random | None = None,
    viewer: str | None = None,
) -> str | None:
    """`standard_comment` pour le demi-coup `ply` d'une partie analysée (1 = premier coup).

    `viewer` : couleur du joueur à qui l'on parle (`None` : comme si c'était son coup).
    """
    if not 1 <= ply <= len(analysis.report.moves):
        raise ValueError(f"Demi-coup hors de la partie : {ply}")
    move = analysis.report.moves[ply - 1]
    by_opponent = viewer is not None and (viewer == "white") != move.is_white
    return standard_comment(move, rng, by_opponent)


def all_standard_texts() -> list[str]:
    """Toutes les phrases possibles (pour pré-générer leur audio)."""
    return [text for table in (PHRASES, OPPONENT_PHRASES) for p in table.values() for text in p]
