"""Fixtures partagées par les tests."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from chess_analyzer.models import Game, GameMeta, Result, Site

PGN = '[Event "Test"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0\n'

MetaFactory = Callable[..., GameMeta]
GameFactory = Callable[..., Game]


def _make_meta(**overrides: object) -> GameMeta:
    fields: dict[str, object] = {
        "game_id": "abcd1234",
        "site": Site.LICHESS,
        "date": datetime(2026, 11, 1, 20, 30, tzinfo=UTC),
        "white": "vtflosa",
        "black": "Opponent",
        "white_elo": 1500,
        "black_elo": 1480,
        "time_control": "600+5",
        "result": Result.WHITE_WIN,
        "eco": "C20",
        "opening": "King's Pawn Game",
    }
    fields.update(overrides)
    return GameMeta(**fields)  # type: ignore[arg-type]


@pytest.fixture
def make_meta() -> MetaFactory:
    """Fabrique de `GameMeta` valides ; chaque champ peut être remplacé."""
    return _make_meta


@pytest.fixture
def make_game() -> GameFactory:
    """Fabrique de `Game` valides ; accepte `pgn=` et les champs de `GameMeta`."""

    def factory(pgn: str = PGN, **meta_overrides: object) -> Game:
        return Game(meta=_make_meta(**meta_overrides), pgn=pgn)

    return factory
