"""Partage du cache disque entre ses usages (choix de Florian, 01/12/2026).

Le total se règle dans ⚙ Paramètres (`[cache] max_mb`, 300 Mo à 1 Go). Parts **strictes** :
un usage ne déborde jamais sur la place d'un autre. Elles visent d'abord le moins d'appels à
l'IA (quota), l'ouverture immédiate d'une partie, et l'audio du commentaire de l'IA prêt quand
on saute sur un coup clé. Mesuré pour une partie revue en entier :

| Usage | Place | Ce que ça évite |
|---|---|---|
| commentaires audio de l'IA | ≈ 1,2 Mo | 2 à 4 s avant la lecture d'un coup clé |
| phrases audio | ≈ 0,75 Mo | ≈ 1 s par coup simple |
| partie (analyse, textes de l'IA) | ≈ 13 Ko | ≈ 3 s à l'ouverture et ≈ 8 appels à l'IA |
| analyse en direct | ≈ 35 Ko | 8 s de calcul par position revue |

L'audio des phrases générales fixes (`speech/cache.py`, ≈ 1 Mo par voix) est hors budget :
il est toujours gardé.
"""

from dataclasses import dataclass

# Choix proposés (Mo) et valeur par défaut.
CACHE_CHOICES_MB = tuple(range(300, 1001, 100))
DEFAULT_CACHE_MB = 500

# Part de chaque usage, en pour cent du total.
COMMENTS_SHARE = 55
PHRASES_SHARE = 30
GAMES_SHARE = 10
LIVE_SHARE = 5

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
