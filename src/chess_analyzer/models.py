"""Dataclasses partagées entre les modules.

Les modules (sources, stockage, analyse, coach, voix, UI) n'échangent que ces objets,
jamais de dict ad hoc. Ce fichier ne dépend d'aucune bibliothèque externe.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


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
        if self.date.tzinfo is None or self.date.utcoffset() is None:
            raise ValueError("date doit porter un fuseau horaire (ex. datetime.UTC)")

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
