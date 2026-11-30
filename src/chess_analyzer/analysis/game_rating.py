"""Classement de la partie (« Game Rating » de Chess.com), approché.

Chess.com estime le niveau auquel un joueur a joué **cette** partie, en comparant la qualité
de ses coups à ce qu'on attend à son niveau. La formule n'est pas publiée ; ce module suit
sa description :

1. précision attendue d'un joueur de cet Elo : `EXPECTED_BASE + EXPECTED_PER_ELO × Elo`,
   bornée à [`EXPECTED_MIN`, `EXPECTED_MAX`] ;
2. l'écart entre la précision de la partie et la précision attendue est converti en Elo
   (`ELO_PER_POINT` par point de précision) ;
3. le résultat est atténué pour les parties courtes : poids `n / (n + SHORT_GAME_MOVES)`,
   `n` = nombre de coups du joueur ;
4. borné à [`MIN_RATING`, `MAX_RATING`] et arrondi à 50 (comme Chess.com : 1350, 1150).

Sans Elo ou sans coup : `None`. Les constantes sont **provisoires** :
`tools/calibrate_game_rating.py` les ajuste sur des classements relevés sur Chess.com.

Test manuel :

    python -m chess_analyzer.analysis.game_rating <précision> <Elo> <coups>
"""

import sys

EXPECTED_BASE = 55.0
EXPECTED_PER_ELO = 0.012
EXPECTED_MIN = 50.0
EXPECTED_MAX = 95.0
ELO_PER_POINT = 83.0
SHORT_GAME_MOVES = 25
MIN_RATING = 100
MAX_RATING = 3000
ROUNDING = 50


def expected_accuracy(elo: int) -> float:
    """Précision attendue d'un joueur de cet Elo."""
    return max(EXPECTED_MIN, min(EXPECTED_MAX, EXPECTED_BASE + EXPECTED_PER_ELO * elo))


def game_rating(accuracy: float | None, elo: int | None, moves: int) -> int | None:
    """Niveau estimé de la partie (Elo), arrondi à 50 ; `None` sans Elo, précision ou coup."""
    if accuracy is None or elo is None or elo <= 0 or moves <= 0:
        return None
    weight = moves / (moves + SHORT_GAME_MOVES)
    raw = elo + weight * ELO_PER_POINT * (accuracy - expected_accuracy(elo))
    bounded = max(MIN_RATING, min(MAX_RATING, raw))
    return int(round(bounded / ROUNDING) * ROUNDING)


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : classement estimé d'une partie."""
    args = sys.argv[1:] if argv is None else argv
    try:
        accuracy, elo, moves = float(args[0]), int(args[1]), int(args[2])
    except (IndexError, ValueError):
        print(
            "Usage : python -m chess_analyzer.analysis.game_rating <précision> <Elo> <coups>",
            file=sys.stderr,
        )
        return 1
    rating = game_rating(accuracy, elo, moves)
    print(f"Précision attendue à {elo} Elo : {expected_accuracy(elo):.1f} %")
    print(f"Classement de la partie : {rating if rating is not None else '—'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
