"""Classement de la partie (« Game Rating » de Chess.com), approché.

Chess.com estime le niveau auquel un joueur a joué **cette** partie. Sa formule n'est pas
publiée ; celle-ci est calée sur des classements relevés dans ses bilans (06/12/2026 :
17 parties de Florian, 34 camps, Elo 463 à 600, `tools/calibrate_game_rating.py`) :

    classement = SCALE × ln(REFERENCE_ACPL / ACPL), au plus Elo + CAP_ABOVE_ELO,

borné à [`MIN_RATING`, `MAX_RATING`] et arrondi à 50 (comme Chess.com : 1350, 1150).

- **ACPL** (perte moyenne en centipions) plutôt que la précision : en validation croisée
  (chaque camp prédit sans lui), écart moyen de 162 Elo et 27 camps sur 34 à ±250, contre
  244 et 20 sur 34 avec notre précision (celle de Lichess, que Chess.com ne calcule pas
  pareil) ; l'ancienne formule (précision, écart à la précision attendue à son Elo)
  s'écartait de 513 Elo (écart quadratique), 1950 au lieu de 1350 en haut de l'échelle.
- **L'Elo du joueur ne sert qu'au plafond** : il n'améliore pas la prévision. Chess.com
  plafonne visiblement : les 5 camps relevés à 87,6 % de précision ou plus (Elo 576 à 599)
  ont tous 1350, soit Elo + 750 arrondi ; 570 Elo à 87,2 % : 1300 (1320 arrondi).
- La forme logarithmique fait aussi bien que la droite sur les relevés (ACPL 18 à 216) et
  reste sensée au-delà : ACPL 15 ≈ 2300, ACPL 10 ≈ 2650 (une droite plafonnait à 1700).
- Il reste un écart de ≈ 200 Elo par camp : Chess.com ne classe pas d'après l'ACPL seule
  (deux camps à 79 % de précision chez lui : 400 et 1200).
- Vérifié sur 10 autres parties (20 camps, pas utilisés pour le calage) : écart moyen 228,
  16 camps sur 20 à ±250 ; trois camps à 100 chez Chess.com avec 69 à 81 % de précision
  restent inexplicables. Recalé sur les 54 camps : pas mieux, constantes gardées.

Sans Elo ou sans coup (ACPL inconnue) : `None`.

Test manuel :

    python -m chess_analyzer.analysis.game_rating <ACPL> <Elo>
"""

import math
import sys

SCALE = 920.0  # Elo par unité de ln(ACPL) : ACPL divisée par 2 = + 640 Elo
REFERENCE_ACPL = 180.0  # ACPL qui donnerait 0 (avant le plancher)
CAP_ABOVE_ELO = 750  # plafond : Elo du joueur + 750
MIN_ACPL = 1.0  # partie sans aucune perte : pas de ln(∞)
MIN_RATING = 100
MAX_RATING = 3000
ROUNDING = 50


def raw_rating(acpl: float) -> float:
    """Classement avant plafond, bornes et arrondi."""
    return SCALE * math.log(REFERENCE_ACPL / max(acpl, MIN_ACPL))


def game_rating(acpl: float | None, elo: int | None) -> int | None:
    """Niveau estimé de la partie (Elo), arrondi à 50 ; `None` sans ACPL ou sans Elo."""
    if acpl is None or elo is None or elo <= 0:
        return None
    bounded = max(MIN_RATING, min(MAX_RATING, elo + CAP_ABOVE_ELO, raw_rating(acpl)))
    return int(round(bounded / ROUNDING) * ROUNDING)


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : classement estimé d'une partie."""
    args = sys.argv[1:] if argv is None else argv
    try:
        acpl, elo = float(args[0]), int(args[1])
    except (IndexError, ValueError):
        print("Usage : python -m chess_analyzer.analysis.game_rating <ACPL> <Elo>", file=sys.stderr)
        return 1
    rating = game_rating(acpl, elo)
    print(f"Sans plafond : {raw_rating(acpl):.0f} ; plafond à {elo} Elo : {elo + CAP_ABOVE_ELO}")
    print(f"Classement de la partie : {rating if rating is not None else '—'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
