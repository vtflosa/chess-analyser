"""Commentaires standards, sans LLM, pour les coups qui n'ont rien à expliquer.

Coup théorique (livre d'ouverture), meilleur coup, excellent ou bon coup : une phrase
préparée est renvoyée tout de suite (pas d'appel réseau, pas de quota). Les autres coups
(brillant, très bon, imprécision, erreur, gaffe, forcé) passent par le coach LLM.

**Phrases fixes** (choix de Florian) : elles ne citent ni le coup, ni les chances de gain,
ni l'ouverture (affichés à côté, dans l'explication). Leur nombre est donc fini
(`all_standard_texts`) : leur audio est généré une fois par voix, gardé sur disque
(`speech/cache.py`) et relu ensuite instantanément, même hors ligne.

Plusieurs formulations par catégorie, choisies selon le demi-coup (même phrase à chaque
fois pour un même coup). Le style suit celui du coach : `coach` et `detailed` tutoient,
`short` est neutre et impersonnel, `detailed` ajoute une phrase pédagogique.
"""

from chess_analyzer.models import CoachStyle, GameAnalysis, MoveCategory, MoveEval

STANDARD_PROVIDER = "standard"
STANDARD_LABEL = "Commentaire standard"

_COACH: dict[MoveCategory, tuple[str, ...]] = {
    MoveCategory.BOOK: (
        "Coup théorique : tu suis les lignes connues de l'ouverture.",
        "C'est un coup de la théorie d'ouverture. La suite classique, rien à signaler.",
        "Coup théorique. Tu connais bien ton ouverture !",
    ),
    MoveCategory.BEST: (
        "C'est le meilleur coup, celui que choisit Stockfish. Rien à redire.",
        "Bien vu, c'est exactement le coup du moteur.",
        "Le meilleur coup de la position. Continue comme ça !",
    ),
    MoveCategory.EXCELLENT: (
        "Excellent coup, presque aussi fort que le choix de Stockfish.",
        "Excellent : la différence avec le meilleur coup est minime.",
    ),
    MoveCategory.GOOD: (
        "Bon coup. Stockfish avait un peu mieux, mais l'écart est faible.",
        "Bon coup : le moteur préférait un autre coup, mais tu gardes l'essentiel de ta position.",
        "Ce coup tient la route : tu ne perds presque rien par rapport au meilleur coup.",
    ),
}

_SHORT: dict[MoveCategory, tuple[str, ...]] = {
    MoveCategory.BOOK: ("Coup théorique.",),
    MoveCategory.BEST: ("Meilleur coup, celui recommandé par Stockfish.",),
    MoveCategory.EXCELLENT: ("Excellent coup, presque aussi fort que le meilleur.",),
    MoveCategory.GOOD: ("Bon coup ; le meilleur était légèrement plus précis.",),
}

# Phrase ajoutée en style détaillé.
_DETAILED: dict[MoveCategory, str] = {
    MoveCategory.BOOK: (
        " Dans l'ouverture, suivre la théorie permet de développer ses pièces et de se battre "
        "pour le centre sans perdre de temps."
    ),
    MoveCategory.BEST: " Trouver le coup du moteur, c'est garder toute la valeur de ta position.",
    MoveCategory.EXCELLENT: (
        " Un si petit écart n'a pas d'importance en pratique : ta position reste aussi bonne."
    ),
    MoveCategory.GOOD: (
        " Ce genre de petite imprécision compte peu : l'essentiel est de garder une position "
        "saine et de ne pas laisser de faiblesse à l'adversaire."
    ),
}


def _templates(category: MoveCategory, style: CoachStyle) -> tuple[str, ...]:
    if style is CoachStyle.SHORT:
        return _SHORT[category]
    if style is CoachStyle.DETAILED:
        return tuple(text + _DETAILED[category] for text in _COACH[category])
    return _COACH[category]


def standard_comment(move: MoveEval, style: CoachStyle = CoachStyle.COACH) -> str | None:
    """Phrase préparée pour le coup, ou `None` si sa catégorie demande le coach LLM."""
    if move.category not in _COACH:
        return None
    texts = _templates(move.category, style)
    return texts[move.ply % len(texts)]


def standard_comment_for(
    analysis: GameAnalysis, ply: int, style: CoachStyle = CoachStyle.COACH
) -> str | None:
    """`standard_comment` pour le demi-coup `ply` d'une partie analysée (1 = premier coup)."""
    if not 1 <= ply <= len(analysis.report.moves):
        raise ValueError(f"Demi-coup hors de la partie : {ply}")
    return standard_comment(analysis.report.moves[ply - 1], style)


def all_standard_texts() -> list[str]:
    """Toutes les phrases possibles, tous styles confondus (pour pré-générer leur audio)."""
    texts = (
        text for style in CoachStyle for category in _COACH for text in _templates(category, style)
    )
    return list(dict.fromkeys(texts))
