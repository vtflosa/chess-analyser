"""Partage du cache disque entre ses usages."""

import pytest

from chess_analyzer import cache_budget
from chess_analyzer.cache_budget import CACHE_CHOICES_MB, CacheBudget, nearest_choice
from chess_analyzer.config.settings import Settings, load_settings, save_settings

MB = 1024 * 1024


def test_shares_add_up_to_the_total() -> None:
    assert (
        cache_budget.COMMENTS_SHARE
        + cache_budget.PHRASES_SHARE
        + cache_budget.GAMES_SHARE
        + cache_budget.LIVE_SHARE
        == 100
    )


@pytest.mark.parametrize(
    ("total", "comments", "phrases", "games", "live"),
    [(300, 165, 90, 30, 15), (500, 275, 150, 50, 25), (1000, 550, 300, 100, 50)],
)
def test_shares(total: int, comments: int, phrases: int, games: int, live: int) -> None:
    budget = CacheBudget(total)
    assert budget.comments_bytes == comments * MB
    assert budget.phrases_bytes == phrases * MB
    assert budget.games_bytes == games * MB
    assert budget.live_bytes == live * MB


def test_choices() -> None:
    assert CACHE_CHOICES_MB == (300, 400, 500, 600, 700, 800, 900, 1000)
    assert [nearest_choice(n) for n in (0, 340, 360, 5000)] == [300, 300, 400, 1000]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", 500),
        ("[cache]\nmax_mb = 700", 700),
        ("[cache]\nmax_mb = 50", 300),
        ("[cache]\nmax_mb = 9000", 1000),
        ('[cache]\nmax_mb = "beaucoup"', 500),
        ("[cache]\nmax_mb = true", 500),
        ("cache = 3", 500),
    ],
)
def test_setting(tmp_path, text: str, expected: int) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "config.toml"
    path.write_text(text)
    settings = load_settings(path)
    assert settings.cache_mb == expected
    save_settings(settings, path)
    assert load_settings(path).cache_mb == expected
    assert Settings().cache_mb == 500
