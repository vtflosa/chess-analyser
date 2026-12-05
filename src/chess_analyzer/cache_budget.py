"""Partage du cache disque entre ses usages (choix de Florian, 01/12/2026).

Le total se règle dans ⚙ Paramètres (`[cache] max_mb`, 300 Mo à 1 Go). Parts **strictes** :
un usage ne déborde jamais sur la place d'un autre. Elles visent d'abord le moins d'appels à
l'IA (quota), l'ouverture immédiate d'une partie, et l'audio du commentaire de l'IA prêt quand
on saute sur un coup clé. Pour une partie revue en entier, **coups des deux camps** (lus
tous les deux depuis le 05/12/2026) :

| Usage | Place | Ce que ça évite | Part | À 500 Mo |
|---|---|---|---|---|
| commentaires audio de l'IA | ≈ 2,4 Mo | 2 à 4 s avant la lecture d'un coup clé | 60 % | ≈ 125 parties |
| phrases audio | ≈ 1,5 Mo | ≈ 1 s par coup simple | 33 % | ≈ 110 parties |
| partie (analyse, textes de l'IA) | ≈ 20 Ko | ≈ 3 s à l'ouverture et ≈ 16 appels à l'IA | 5 % | ≈ 1 250 parties |
| analyse en direct | ≈ 35 Ko | 8 s de calcul par position revue | 2 % | ≈ 20 000 positions |

Rééquilibrage du 05/12/2026 (choix de Florian, voix de l'adversaire) : l'audio doublait, alors
que la base n'occupait que ≈ 6 Mo des 75 Mo de ses anciennes parts (10 % + 5 %). L'audio se
refait sans quota (≈ 1 à 2 s) ; les textes de l'IA, eux, coûtent un appel : leur part en
garde bien plus que de parties en base. Les phrases sont souvent communes à plusieurs parties
(leur place réelle par partie est plus petite).

L'audio des phrases générales fixes (`speech/cache.py`, ≈ 1 Mo par voix) est hors budget :
il est toujours gardé.
"""

from dataclasses import dataclass

# Choix proposés (Mo) et valeur par défaut.
CACHE_CHOICES_MB = tuple(range(300, 1001, 100))
DEFAULT_CACHE_MB = 500

# Part de chaque usage, en pour cent du total.
COMMENTS_SHARE = 60
PHRASES_SHARE = 33
GAMES_SHARE = 5
LIVE_SHARE = 2

_MB = 1024 * 1024


def nearest_choice(max_mb: int) -> int:
    """Valeur proposée la plus proche (fichier de paramètres modifié à la main)."""
    return min(CACHE_CHOICES_MB, key=lambda choice: abs(choice - max_mb))


@dataclass(frozen=True, slots=True)
class CacheBudget:
    """Plafond de chaque usage, en octets, pour un total de `total_mb`."""

    total_mb: int = DEFAULT_CACHE_MB

    def _share(self, percent: int) -> int:
        return self.total_mb * _MB * percent // 100

    @property
    def comments_bytes(self) -> int:
        """Audio des commentaires de l'IA."""
        return self._share(COMMENTS_SHARE)

    @property
    def phrases_bytes(self) -> int:
        """Audio des phrases propres à un coup."""
        return self._share(PHRASES_SHARE)

    @property
    def games_bytes(self) -> int:
        """Analyses des parties et textes de l'IA (base)."""
        return self._share(GAMES_SHARE)

    @property
    def live_bytes(self) -> int:
        """Analyse en direct (base)."""
        return self._share(LIVE_SHARE)
