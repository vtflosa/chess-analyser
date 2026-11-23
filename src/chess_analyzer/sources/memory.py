"""Source en mémoire : implémentation de référence du contrat `GameSource`.

Sert aux tests (stockage, synchronisation, UI) et aux démonstrations sans réseau.
"""

from collections.abc import Iterable, Iterator
from datetime import datetime

from chess_analyzer.models import Game, Site
from chess_analyzer.sources.base import UserNotFoundError, check_since


class InMemorySource:
    """Source qui renvoie des parties fournies à la construction."""

    def __init__(
        self,
        site: Site,
        games: Iterable[Game],
        known_users: Iterable[str] | None = None,
    ) -> None:
        """Crée la source.

        `known_users` liste les pseudos existants ; par défaut, ce sont les joueurs
        présents dans `games`. Un pseudo inconnu lève `UserNotFoundError`.
        """
        self._site = site
        self._games = [g for g in games if g.meta.site is site]
        users = known_users
        if users is None:
            users = [name for g in self._games for name in (g.meta.white, g.meta.black)]
        self._known_users = {name.casefold() for name in users}

    @property
    def site(self) -> Site:
        """Site servi par cette source."""
        return self._site

    def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
        """Produit les parties de `username` commencées à partir de `since` (inclus)."""
        check_since(since)
        if username.casefold() not in self._known_users:
            raise UserNotFoundError(self._site, username)
        return self._iter_games(username, since)

    def _iter_games(self, username: str, since: datetime | None) -> Iterator[Game]:
        for game in self._games:
            if game.meta.color_of(username) is None:
                continue
            if since is not None and game.meta.date < since:
                continue
            yield game
