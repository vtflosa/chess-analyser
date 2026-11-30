"""Commentaires standards, sans LLM : la phrase du coup, façon Chess.com.

Coup théorique (livre d'ouverture), meilleur coup, « très bien » ou bon coup : 💬 Commentaire
renvoie tout de suite la phrase du coup calculée par `coach/ideas.py` (« Ce coup permet à ton
fou d'entrer en jeu. », « Une reprise évidente. »), la même que celle de la bulle, sans appel
réseau ni quota. Les autres coups (brillant, excellent, imprécision, erreur, manqué, gaffe,
forcé) passent par le coach LLM.

Quand aucune idée n'est reconnue, la phrase est une **phrase générale fixe** de sa catégorie
(`ideas.GENERAL`, « Bien joué ! J'aurais fait la même chose. ») choisie sans hasard (d'après le
demi-coup). Leur nombre est fini (`all_standard_texts`) : leur audio est généré une fois par
voix, gardé sur disque (`speech/cache.py`) et relu ensuite instantanément ; les phrases propres
à un coup passent par le cache des commentaires.
"""

from chess_analyzer.coach.ideas import general_texts, text_for
from chess_analyzer.models import GameAnalysis, MoveCategory

STANDARD_PROVIDER = "standard"
STANDARD_LABEL = "Commentaire standard"

# Catégories commentées sans LLM.
STANDARD_CATEGORIES = frozenset(
    {MoveCategory.BOOK, MoveCategory.BEST, MoveCategory.EXCELLENT, MoveCategory.GOOD}
)


def standard_comment_for(
    analysis: GameAnalysis,
    ply: int,
    viewer: str | None = None,
    chess960: bool = False,
) -> str | None:
    """Phrase du demi-coup `ply` d'une partie analysée (1 = premier coup), ou `None` pour le
    coach LLM (catégorie hors `STANDARD_CATEGORIES`).

    `viewer` : couleur du joueur à qui l'on parle (`None` : comme si c'était son coup).
    """
    moves = analysis.report.moves
    if not 1 <= ply <= len(moves):
        raise ValueError(f"Demi-coup hors de la partie : {ply}")
    move = moves[ply - 1]
    if move.category not in STANDARD_CATEGORIES:
        return None
    text = text_for(analysis, ply - 1, chess960)
    by_opponent = viewer is not None and (viewer == "white") != move.is_white
    return text.opponent_text if by_opponent else text.self_text


def all_standard_texts() -> list[str]:
    """Les phrases générales fixes (pour pré-générer leur audio)."""
    return general_texts()
