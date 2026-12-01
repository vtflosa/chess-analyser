"""Interface commune à toutes les sources de parties.

Contrat de `GameSource.fetch_games(username, since)` :

- renvoie un itérateur de `Game` dont l'un des joueurs est `username` ;
- si `since` est fourni, au moins toutes les parties commencées **ou finies** à partir de
  `since` (inclus) sont renvoyées : une partie par correspondance commencée avant la dernière
  synchronisation et finie depuis est une partie nouvelle. Une partie déjà stockée peut donc
  revenir : le stockage dédoublonne grâce à `GameMeta.key` ;
- l'ordre des parties n'est pas garanti ;
- les parties sont produites au fil de l'eau (téléchargement paresseux), pour pouvoir
  afficher une progression et interrompre une longue synchronisation ;
- les erreurs sont signalées par les exceptions de ce module, jamais par celles
  de la bibliothèque HTTP sous-jacente.
"""

from collections.abc import Iterator
from datetime import datetime
from typing import Protocol, runtime_checkable

from chess_analyzer import PROJECT_URL, __version__
from chess_analyzer.models import Game, Site

# User-Agent identifiable envoyé aux sites. Lichess renvoie 404 aux User-Agent génériques
# (python-requests, curl) et Chess.com demande de pouvoir identifier l'outil et de le
# contacter : l'adresse du projet (issues GitHub), sans email personnel.
DEFAULT_USER_AGENT = f"chess-analyzer/{__version__} (+{PROJECT_URL})"


class SourceError(Exception):
    """Erreur générique d'une source de parties (réseau, réponse invalide…)."""


class UserNotFoundError(SourceError):
    """Le pseudo demandé n'existe pas sur le site."""

    def __init__(self, site: Site, username: str) -> None:
        super().__init__(f"Joueur « {username} » introuvable sur {site.label}")
        self.site = site
        self.username = username


class RateLimitError(SourceError):
    """Le site a refusé la requête pour cause de débit trop élevé (HTTP 429)."""

    def __init__(self, site: Site, retry_after: float | None = None) -> None:
        message = f"Trop de requêtes vers {site.label}"
        if retry_after is not None:
            message += f", réessayer dans {retry_after:.0f} s"
        super().__init__(message)
        self.site = site
        self.retry_after = retry_after


@runtime_checkable
class GameSource(Protocol):
    """Source de parties d'un site donné."""

    @property
    def site(self) -> Site:
        """Site servi par cette source."""
        ...

    def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
        """Produit les parties de `username`, éventuellement à partir de `since`."""
        ...


def check_since(since: datetime | None) -> None:
    """Vérifie que `since` porte un fuseau horaire, comme `GameMeta.date`.

    À appeler au début de chaque implémentation de `fetch_games`.
    """
    if since is not None and (since.tzinfo is None or since.utcoffset() is None):
        raise ValueError("since doit porter un fuseau horaire (ex. datetime.UTC)")
