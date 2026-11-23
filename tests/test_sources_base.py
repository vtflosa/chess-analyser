"""Tests de l'interface `GameSource` et de la source en mémoire."""

from datetime import UTC, datetime

import pytest
from conftest import GameFactory

from chess_analyzer.models import Game, Site
from chess_analyzer.sources import (
    GameSource,
    InMemorySource,
    RateLimitError,
    SourceError,
    UserNotFoundError,
)


def day(n: int) -> datetime:
    """Date du `n` novembre 2026 à midi UTC."""
    return datetime(2026, 11, n, 12, 0, tzinfo=UTC)


@pytest.fixture
def games(make_game: GameFactory) -> list[Game]:
    """Trois parties de vtflosa et une partie entre deux autres joueurs."""
    return [
        make_game(game_id="g1", date=day(1)),
        make_game(game_id="g2", date=day(2), white="Opponent", black="vtflosa"),
        make_game(game_id="g3", date=day(3)),
        make_game(game_id="other", date=day(3), white="alice", black="bob"),
    ]


def ids(games: object) -> set[str]:
    """Identifiants des parties produites."""
    return {g.meta.game_id for g in games}  # type: ignore[attr-defined]


def test_in_memory_source_satisfies_protocol(games: list[Game]) -> None:
    """`InMemorySource` respecte l'interface `GameSource`."""
    assert isinstance(InMemorySource(Site.LICHESS, games), GameSource)


def test_fetch_all_games_of_user(games: list[Game]) -> None:
    """Sans `since`, toutes les parties du joueur sont renvoyées, quel que soit son camp."""
    source = InMemorySource(Site.LICHESS, games)
    assert ids(source.fetch_games("vtflosa")) == {"g1", "g2", "g3"}


def test_username_is_case_insensitive(games: list[Game]) -> None:
    """Le pseudo est comparé sans tenir compte de la casse."""
    source = InMemorySource(Site.LICHESS, games)
    assert ids(source.fetch_games("VtFlosa")) == {"g1", "g2", "g3"}


def test_since_is_inclusive(games: list[Game]) -> None:
    """`since` inclut la partie commencée exactement à cette date."""
    source = InMemorySource(Site.LICHESS, games)
    assert ids(source.fetch_games("vtflosa", since=day(2))) == {"g2", "g3"}


def test_since_after_last_game_returns_nothing(games: list[Game]) -> None:
    """Un `since` postérieur à toutes les parties ne renvoie rien."""
    source = InMemorySource(Site.LICHESS, games)
    assert list(source.fetch_games("vtflosa", since=day(4))) == []


def test_naive_since_is_rejected(games: list[Game]) -> None:
    """Un `since` sans fuseau horaire est refusé immédiatement."""
    source = InMemorySource(Site.LICHESS, games)
    with pytest.raises(ValueError, match="fuseau"):
        source.fetch_games("vtflosa", since=datetime(2026, 11, 2))


def test_unknown_user_raises_immediately(games: list[Game]) -> None:
    """Un pseudo inconnu lève l'erreur dès l'appel, avant toute itération."""
    source = InMemorySource(Site.LICHESS, games)
    with pytest.raises(UserNotFoundError) as excinfo:
        source.fetch_games("personne")
    assert excinfo.value.username == "personne"
    assert excinfo.value.site is Site.LICHESS


def test_known_user_without_games(games: list[Game]) -> None:
    """Un joueur qui existe mais n'a aucune partie donne un itérateur vide."""
    source = InMemorySource(Site.LICHESS, games, known_users=["vtflosa", "nouveau"])
    assert list(source.fetch_games("nouveau")) == []


def test_games_from_other_site_are_ignored(make_game: GameFactory) -> None:
    """Une source ne renvoie que les parties de son propre site."""
    games = [make_game(game_id="l1"), make_game(game_id="c1", site=Site.CHESSCOM)]
    source = InMemorySource(Site.CHESSCOM, games)
    assert source.site is Site.CHESSCOM
    assert ids(source.fetch_games("vtflosa")) == {"c1"}


def test_error_hierarchy() -> None:
    """Toutes les erreurs de source dérivent de `SourceError`."""
    assert issubclass(UserNotFoundError, SourceError)
    assert issubclass(RateLimitError, SourceError)


def test_rate_limit_message() -> None:
    """Le message de `RateLimitError` indique le délai d'attente s'il est connu."""
    assert "30 s" in str(RateLimitError(Site.CHESSCOM, retry_after=30))
    assert RateLimitError(Site.LICHESS).retry_after is None
