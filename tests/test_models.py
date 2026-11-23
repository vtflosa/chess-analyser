"""Tests des dataclasses partagées."""

import dataclasses
from datetime import UTC, datetime, timedelta, timezone

import pytest

from chess_analyzer.models import Game, GameMeta, Result, Site

PGN = '[Event "Test"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0\n'


def make_meta(**overrides: object) -> GameMeta:
    """Construit un `GameMeta` valide, avec des champs modifiables."""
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


def test_enums_match_external_formats() -> None:
    """Les valeurs des enums correspondent aux chaînes des API et du PGN."""
    assert Site("chesscom") is Site.CHESSCOM
    assert Result("1/2-1/2") is Result.DRAW
    assert str(Result.WHITE_WIN) == "1-0"


def test_key_combines_site_and_id() -> None:
    """Le même identifiant sur deux sites donne deux clés différentes."""
    lichess = make_meta()
    chesscom = make_meta(site=Site.CHESSCOM)
    assert lichess.key == (Site.LICHESS, "abcd1234")
    assert lichess.key != chesscom.key


def test_optional_fields_default_to_none() -> None:
    """ECO et ouverture sont facultatifs."""
    meta = make_meta(eco=None, opening=None, white_elo=None)
    assert meta.eco is None
    assert meta.opening is None
    assert meta.white_elo is None


@pytest.mark.parametrize(
    ("username", "expected"),
    [("vtflosa", "white"), ("VTFLOSA", "white"), ("opponent", "black"), ("inconnu", None)],
)
def test_color_of(username: str, expected: str | None) -> None:
    """`color_of` trouve le camp du joueur sans tenir compte de la casse."""
    assert make_meta().color_of(username) == expected


def test_naive_date_is_rejected() -> None:
    """Une date sans fuseau horaire est refusée."""
    with pytest.raises(ValueError, match="fuseau"):
        make_meta(date=datetime(2026, 11, 1, 20, 30))


def test_non_utc_timezone_is_accepted() -> None:
    """Un fuseau autre qu'UTC est accepté et reste comparable."""
    paris = timezone(timedelta(hours=1))
    meta = make_meta(date=datetime(2026, 11, 1, 21, 30, tzinfo=paris))
    assert meta.date == datetime(2026, 11, 1, 20, 30, tzinfo=UTC)


def test_empty_game_id_is_rejected() -> None:
    """Un identifiant vide est refusé."""
    with pytest.raises(ValueError, match="game_id"):
        make_meta(game_id="")


def test_meta_is_immutable() -> None:
    """Les métadonnées ne peuvent pas être modifiées après création."""
    meta = make_meta()
    with pytest.raises(dataclasses.FrozenInstanceError):
        meta.white = "autre"  # type: ignore[misc]


def test_game_holds_meta_and_pgn() -> None:
    """`Game` associe les métadonnées au PGN brut."""
    game = Game(meta=make_meta(), pgn=PGN)
    assert game.meta.result is Result.WHITE_WIN
    assert "Qxf7#" in game.pgn


def test_game_rejects_empty_pgn() -> None:
    """Un PGN vide est refusé."""
    with pytest.raises(ValueError, match="pgn"):
        Game(meta=make_meta(), pgn="   \n")


def test_games_are_hashable_and_comparable() -> None:
    """Deux parties identiques sont égales et utilisables dans un ensemble."""
    a = Game(meta=make_meta(), pgn=PGN)
    b = Game(meta=make_meta(), pgn=PGN)
    assert a == b
    assert len({a, b}) == 1
