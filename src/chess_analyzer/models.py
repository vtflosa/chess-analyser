"""Dataclasses partagées entre les modules.

Les modules (sources, stockage, analyse, coach, voix, UI) n'échangent que ces objets,
jamais de dict ad hoc. Ce fichier ne dépend d'aucune bibliothèque externe.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


def _require_tz(value: datetime, name: str) -> None:
    """Refuse une date sans fuseau horaire, pour comparer les dates sans ambiguïté."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} doit porter un fuseau horaire (ex. datetime.UTC)")


class Site(StrEnum):
    """Site d'origine d'une partie."""

    LICHESS = "lichess"
    CHESSCOM = "chesscom"


class Result(StrEnum):
    """Résultat d'une partie, au format de la balise PGN `Result`."""

    WHITE_WIN = "1-0"
    BLACK_WIN = "0-1"
    DRAW = "1/2-1/2"
    UNKNOWN = "*"


@dataclass(frozen=True, slots=True)
class GameMeta:
    """Métadonnées d'une partie, sans les coups.

    `game_id` est l'identifiant propre au site : il n'est unique qu'associé à `site`
    (voir `key`). `date` est le début de la partie et doit porter un fuseau horaire,
    afin de pouvoir comparer sans ambiguïté avec les dates de synchronisation.
    `time_control` suit le format PGN `TimeControl` (ex. `"600+5"` : 600 s + 5 s par coup).
    """

    game_id: str
    site: Site
    date: datetime
    white: str
    black: str
    white_elo: int | None
    black_elo: int | None
    time_control: str
    result: Result
    eco: str | None = None
    opening: str | None = None

    def __post_init__(self) -> None:
        if not self.game_id:
            raise ValueError("game_id ne doit pas être vide")
        _require_tz(self.date, "date")

    @property
    def key(self) -> tuple[Site, str]:
        """Clé unique de la partie, tous sites confondus."""
        return (self.site, self.game_id)

    def color_of(self, username: str) -> str | None:
        """Renvoie `"white"`, `"black"` ou `None` selon le camp joué par `username`.

        La comparaison ignore la casse, comme les pseudos Lichess et Chess.com.
        """
        name = username.casefold()
        if self.white.casefold() == name:
            return "white"
        if self.black.casefold() == name:
            return "black"
        return None


@dataclass(frozen=True, slots=True)
class Game:
    """Une partie complète : métadonnées + PGN brut tel que fourni par le site."""

    meta: GameMeta
    pgn: str

    def __post_init__(self) -> None:
        if not self.pgn.strip():
            raise ValueError("pgn ne doit pas être vide")


@dataclass(frozen=True, slots=True)
class SyncState:
    """État de synchronisation d'un compte sur un site.

    `last_game_date` est la date de début de la partie la plus récente stockée
    (`None` si aucune) ; `synced_at` est la date de la dernière synchronisation réussie.
    """

    site: Site
    username: str
    last_game_date: datetime | None
    synced_at: datetime

    def __post_init__(self) -> None:
        if not self.username:
            raise ValueError("username ne doit pas être vide")
        if self.last_game_date is not None:
            _require_tz(self.last_game_date, "last_game_date")
        _require_tz(self.synced_at, "synced_at")


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Bilan (ou progression) de la synchronisation d'un compte.

    `fetched` : parties reçues du site ; `added` : parties nouvelles dans la base.
    `completed` vaut `True` une fois la synchronisation terminée avec succès ;
    `error` contient le message d'erreur si elle a échoué.
    """

    site: Site
    username: str
    fetched: int = 0
    added: int = 0
    completed: bool = False
    error: str | None = None
