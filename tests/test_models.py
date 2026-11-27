"""Tests des dataclasses partagées."""

import dataclasses
from datetime import UTC, datetime, timedelta, timezone

import pytest
from conftest import GameFactory, MetaFactory

from chess_analyzer.models import Game, Player, Result, Site


def test_enums_match_external_formats() -> None:
    """Les valeurs des enums correspondent aux chaînes des API et du PGN."""
    assert Site("chesscom") is Site.CHESSCOM
    assert Result("1/2-1/2") is Result.DRAW
    assert str(Result.WHITE_WIN) == "1-0"


def test_key_combines_site_and_id(make_meta: MetaFactory) -> None:
    """Le même identifiant sur deux sites donne deux clés différentes."""
    lichess = make_meta()
    chesscom = make_meta(site=Site.CHESSCOM)
    assert lichess.key == (Site.LICHESS, "abcd1234")
    assert lichess.key != chesscom.key


def test_optional_fields_default_to_none(make_meta: MetaFactory) -> None:
    """ECO et ouverture sont facultatifs."""
    meta = make_meta(eco=None, opening=None, white_elo=None)
    assert meta.eco is None
    assert meta.opening is None
    assert meta.white_elo is None


@pytest.mark.parametrize(
    ("username", "expected"),
    [("vtflosa", "white"), ("VTFLOSA", "white"), ("opponent", "black"), ("inconnu", None)],
)
def test_color_of(make_meta: MetaFactory, username: str, expected: str | None) -> None:
    """`color_of` trouve le camp du joueur sans tenir compte de la casse."""
    assert make_meta().color_of(username) == expected


def test_naive_date_is_rejected(make_meta: MetaFactory) -> None:
    """Une date sans fuseau horaire est refusée."""
    with pytest.raises(ValueError, match="fuseau"):
        make_meta(date=datetime(2026, 11, 1, 20, 30))


def test_non_utc_timezone_is_accepted(make_meta: MetaFactory) -> None:
    """Un fuseau autre qu'UTC est accepté et reste comparable."""
    paris = timezone(timedelta(hours=1))
    meta = make_meta(date=datetime(2026, 11, 1, 21, 30, tzinfo=paris))
    assert meta.date == datetime(2026, 11, 1, 20, 30, tzinfo=UTC)


def test_empty_game_id_is_rejected(make_meta: MetaFactory) -> None:
    """Un identifiant vide est refusé."""
    with pytest.raises(ValueError, match="game_id"):
        make_meta(game_id="")


def test_meta_is_immutable(make_meta: MetaFactory) -> None:
    """Les métadonnées ne peuvent pas être modifiées après création."""
    meta = make_meta()
    with pytest.raises(dataclasses.FrozenInstanceError):
        meta.white = "autre"  # type: ignore[misc]


def test_game_holds_meta_and_pgn(make_game: GameFactory) -> None:
    """`Game` associe les métadonnées au PGN brut."""
    game = make_game()
    assert game.meta.result is Result.WHITE_WIN
    assert "Qxf7#" in game.pgn


def test_game_rejects_empty_pgn(make_meta: MetaFactory) -> None:
    """Un PGN vide est refusé."""
    with pytest.raises(ValueError, match="pgn"):
        Game(meta=make_meta(), pgn="   \n")


def test_games_are_hashable_and_comparable(make_game: GameFactory) -> None:
    """Deux parties identiques sont égales et utilisables dans un ensemble."""
    a = make_game()
    b = make_game()
    assert a == b
    assert len({a, b}) == 1


def test_player_accounts() -> None:
    """Un joueur a un compte par site renseigné, Lichess d'abord ; il en faut au moins un."""
    both = Player(1, lichess="flo_li", chesscom="flo_cc")
    assert both.accounts == [(Site.LICHESS, "flo_li"), (Site.CHESSCOM, "flo_cc")]
    assert both.username(Site.CHESSCOM) == "flo_cc"
    assert Player(2, chesscom="x").accounts == [(Site.CHESSCOM, "x")]
    with pytest.raises(ValueError, match="au moins un pseudo"):
        Player(3)


def test_site_label() -> None:
    """Nom affiché des sites (messages d'erreur)."""
    assert [site.label for site in Site] == ["Lichess", "Chess.com"]
