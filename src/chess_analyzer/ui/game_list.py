"""Tri de la liste des parties de l'accueil, vue depuis le compte du joueur.

Chaque colonne du tableau a sa clé de tri (`SORT_KEYS`). Le tri porte sur **toutes** les
parties du joueur, avant la pagination : il est fait ici, pas dans le JavaScript, qui n'a
que les parties déjà chargées. Les parties sans valeur pour la colonne (pas encore
analysées, sans Elo, sans ouverture…) restent à la fin, dans les deux sens ; à valeur
égale, la plus récente d'abord.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

from chess_analyzer.models import (
    GameMeta,
    MissKind,
    MoveCategory,
    ReportSummary,
    Result,
    SideReport,
    Site,
)
from chess_analyzer.translate import opening_fr
from chess_analyzer.ui.serialize import side_rating

Entry = tuple[GameMeta, ReportSummary | None]
Accounts = Iterable[tuple[Site, str]]

# Durée estimée d'une partie (base + 40 coups d'incrément, comme Lichess) ; une partie par
# correspondance (« 1/86400 », « - ») passe après toutes les autres.
_ESTIMATED_MOVES = 40
_CORRESPONDENCE = 10**9


def player_color(meta: GameMeta, accounts: Accounts) -> str | None:
    """Couleur jouée par l'un des comptes (`"white"` / `"black"`), sans tenir compte de la
    casse, ou `None` si aucun compte n'a joué cette partie."""
    for site, username in accounts:
        if site is not meta.site:
            continue
        if meta.white.casefold() == username.casefold():
            return "white"
        if meta.black.casefold() == username.casefold():
            return "black"
    return None


def _opponent(color: str) -> str:
    return "black" if color == "white" else "white"


def _result(meta: GameMeta, color: str) -> int | None:
    """Victoire 2, nulle 1, défaite 0 (`None` si la partie n'est pas finie)."""
    if meta.result is Result.DRAW:
        return 1
    if meta.result is Result.UNKNOWN:
        return None
    won = (meta.result is Result.WHITE_WIN) == (color == "white")
    return 2 if won else 0


def _time_control(meta: GameMeta) -> int:
    base, _, increment = meta.time_control.partition("+")
    try:
        return int(base) + _ESTIMATED_MOVES * int(increment or 0)
    except ValueError:
        return _CORRESPONDENCE


def _side(summary: ReportSummary | None, color: str) -> SideReport | None:
    return None if summary is None else getattr(summary, color)


def _faults(summary: ReportSummary | None, color: str) -> tuple[int, ...] | None:
    """Les gaffes comptent d'abord, puis les erreurs, puis les imprécisions."""
    side = _side(summary, color)
    if side is None:
        return None
    return tuple(
        side.count(c) for c in (MoveCategory.BLUNDER, MoveCategory.MISTAKE, MoveCategory.INACCURACY)
    )


def _missed(summary: ReportSummary | None, color: str) -> tuple[int, ...] | None:
    """Nombre de coups « Manqué », puis prises manquées."""
    side = _side(summary, color)
    if side is None:
        return None
    return (side.count(MoveCategory.MISS), side.count_missed(MissKind.CAPTURE))


def _rating(meta: GameMeta, summary: ReportSummary | None, color: str) -> int | None:
    """Mon classement de la partie (niveau estimé, voir `analysis/game_rating.py`)."""
    side = _side(summary, color)
    return None if side is None else side_rating(side, getattr(meta, f"{color}_elo"))


def _opening(meta: GameMeta) -> tuple[str, str] | None:
    """Comme affiché : code ECO puis nom (en français)."""
    name = opening_fr(meta.opening) or ""
    if not meta.eco and not name:
        return None
    return ((meta.eco or "").upper(), name.casefold())


def _accuracy(summary: ReportSummary | None, color: str) -> float | None:
    side = _side(summary, color)
    return None if side is None else side.accuracy


SortKey = Callable[[GameMeta, ReportSummary | None, str], Any]

SORT_KEYS: dict[str, SortKey] = {
    "date": lambda m, s, c: m.date,
    "site": lambda m, s, c: m.site.label.casefold(),
    "opponent": lambda m, s, c: getattr(m, _opponent(c)).casefold(),
    "elo": lambda m, s, c: getattr(m, f"{c}_elo"),
    "result": lambda m, s, c: _result(m, c),
    "accuracy": lambda m, s, c: _accuracy(s, c),
    "rating": _rating,
    "faults": lambda m, s, c: _faults(s, c),
    "missed": lambda m, s, c: _missed(s, c),
    "time_control": lambda m, s, c: _time_control(m),
    "opening": lambda m, s, c: _opening(m),
}


def sort_games(
    entries: Sequence[Entry], accounts: Accounts, sort: str, descending: bool
) -> list[Entry]:
    """Parties triées sur la colonne `sort` (une clé de `SORT_KEYS`).

    `entries` doit être de la plus récente à la plus ancienne (ordre de la base) : le tri
    est stable, donc les égalités gardent cet ordre, dans les deux sens.
    """
    key = SORT_KEYS.get(sort)
    if key is None:
        raise ValueError(f"Tri inconnu : {sort}")
    accounts = list(accounts)
    valued: list[tuple[Any, Entry]] = []
    missing: list[Entry] = []
    for entry in entries:
        meta, summary = entry
        value = key(meta, summary, player_color(meta, accounts) or "white")
        if value is None:
            missing.append(entry)
        else:
            valued.append((value, entry))
    valued.sort(key=lambda item: item[0], reverse=descending)  # reverse garde la stabilité
    return [entry for _, entry in valued] + missing
