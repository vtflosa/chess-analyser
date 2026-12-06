"""Tests du tri de la liste des parties (colonnes de l'accueil)."""

from datetime import UTC, datetime

import pytest
from conftest import MetaFactory

from chess_analyzer.models import (
    GameMeta,
    MissKind,
    MoveCategory,
    ReportSummary,
    Result,
    SideReport,
    Site,
)
from chess_analyzer.ui.game_list import SORT_KEYS, Entry, player_color, sort_games

ME = [(Site.LICHESS, "Moi"), (Site.CHESSCOM, "moi_cc")]


def day(n: int) -> datetime:
    return datetime(2026, 11, n, 12, 0, tzinfo=UTC)


def summary(
    accuracy: float | None,
    counts: dict[MoveCategory, int] | None = None,
    missed: dict[MissKind, int] | None = None,
    *,
    color: str = "white",
    acpl: int = 30,
) -> ReportSummary:
    mine = SideReport(accuracy, acpl, counts or {}, missed or {})
    other = SideReport(99.0, 5)
    white, black = (mine, other) if color == "white" else (other, mine)
    return ReportSummary("SF", 14, white, black, day(28))


def ids(entries: list[Entry]) -> list[str]:
    return [m.game_id for m, _ in entries]


def newest_first(entries: list[Entry]) -> list[Entry]:
    return sorted(entries, key=lambda e: e[0].date, reverse=True)


def test_player_color(make_meta: MetaFactory) -> None:
    """Couleur du compte, sans casse, sur le bon site seulement."""
    assert player_color(make_meta(white="MOI", black="x"), ME) == "white"
    assert player_color(make_meta(white="x", black="moi"), ME) == "black"
    assert player_color(make_meta(site=Site.CHESSCOM, white="Moi", black="x"), ME) is None
    assert player_color(make_meta(site=Site.CHESSCOM, white="x", black="Moi_CC"), ME) == "black"


def test_sort_by_my_elo_and_result_from_my_side(make_meta: MetaFactory) -> None:
    """Elo et résultat sont ceux du compte, qu'il ait les blancs ou les noirs."""
    entries = newest_first(
        [
            (
                make_meta(
                    game_id="a",
                    date=day(1),
                    white="Moi",
                    white_elo=1500,
                    black_elo=2000,
                    result=Result.BLACK_WIN,
                ),
                None,
            ),
            (
                make_meta(
                    game_id="b",
                    date=day(2),
                    black="Moi",
                    white_elo=1000,
                    black_elo=1700,
                    result=Result.BLACK_WIN,
                ),
                None,
            ),
            (
                make_meta(
                    game_id="c", date=day(3), white="Moi", white_elo=None, result=Result.DRAW
                ),
                None,
            ),
            (
                make_meta(
                    game_id="d", date=day(4), white="Moi", white_elo=1600, result=Result.UNKNOWN
                ),
                None,
            ),
        ]
    )
    assert ids(sort_games(entries, ME, "elo", True)) == ["b", "d", "a", "c"]  # sans Elo : fin
    assert ids(sort_games(entries, ME, "elo", False)) == ["a", "d", "b", "c"]
    assert ids(sort_games(entries, ME, "result", True)) == ["b", "c", "a", "d"]


def test_unanalysed_games_stay_last(make_meta: MetaFactory) -> None:
    """Sans résumé : à la fin dans les deux sens ; égalités : la plus récente d'abord."""
    entries = newest_first(
        [
            (make_meta(game_id="a", date=day(1), white="Moi"), summary(70.0)),
            (make_meta(game_id="b", date=day(2), white="Moi"), None),
            (make_meta(game_id="c", date=day(3), black="Moi"), summary(90.0, color="black")),
            (make_meta(game_id="d", date=day(4), white="Moi"), summary(70.0)),
        ]
    )
    assert ids(sort_games(entries, ME, "accuracy", True)) == ["c", "d", "a", "b"]
    assert ids(sort_games(entries, ME, "accuracy", False)) == ["d", "a", "c", "b"]


def test_faults_from_worst_to_least_bad(make_meta: MetaFactory) -> None:
    """Fautes : gaffes, puis manqués, puis erreurs, puis imprécisions (ordre de Chess.com)."""
    b, x = MoveCategory.BLUNDER, MoveCategory.MISS
    m, i = MoveCategory.MISTAKE, MoveCategory.INACCURACY
    entries = newest_first(
        [
            (make_meta(game_id="a", date=day(1), white="Moi"), summary(80.0, {i: 9, x: 3})),
            (make_meta(game_id="b", date=day(2), white="Moi"), summary(80.0, {b: 1, m: 4})),
            (make_meta(game_id="c", date=day(3), white="Moi"), summary(80.0, {m: 2, i: 1})),
            (make_meta(game_id="d", date=day(4), white="Moi"), summary(80.0, {b: 1, x: 1})),
            (make_meta(game_id="e", date=day(5), white="Moi"), summary(80.0)),
        ]
    )
    assert ids(sort_games(entries, ME, "faults", True)) == ["d", "b", "a", "c", "e"]
    assert ids(sort_games(entries, ME, "faults", False)) == ["e", "c", "a", "b", "d"]


def test_good_moves_from_best_category_down(make_meta: MetaFactory) -> None:
    """Bons coups : brillants, puis excellents, meilleurs, très bien, bons ; Théorique et
    Forcé ne comptent pas."""
    brilliant, great, best = MoveCategory.BRILLIANT, MoveCategory.GREAT, MoveCategory.BEST
    excellent, good = MoveCategory.EXCELLENT, MoveCategory.GOOD
    book, forced = MoveCategory.BOOK, MoveCategory.FORCED
    entries = newest_first(
        [
            (make_meta(game_id="a", date=day(1), white="Moi"), summary(80.0, {best: 30})),
            (
                make_meta(game_id="b", date=day(2), black="Moi"),
                summary(80.0, {brilliant: 1, best: 2}, color="black"),
            ),
            (make_meta(game_id="c", date=day(3), white="Moi"), summary(80.0, {great: 1})),
            (
                make_meta(game_id="d", date=day(4), white="Moi"),
                summary(80.0, {best: 30, excellent: 1, book: 9, forced: 3}),
            ),
            (make_meta(game_id="e", date=day(5), white="Moi"), summary(80.0, {good: 40})),
            (make_meta(game_id="f", date=day(6), white="Moi"), None),
        ]
    )
    assert ids(sort_games(entries, ME, "good", True)) == ["b", "c", "d", "a", "e", "f"]
    assert ids(sort_games(entries, ME, "good", False)) == ["e", "a", "d", "c", "b", "f"]


def test_sort_by_my_game_rating(make_meta: MetaFactory) -> None:
    """Classement de la partie : le mien (ACPL, plafonné selon l'Elo du compte), sans Elo à la
    fin."""
    best = MoveCategory.BEST
    entries = newest_first(
        [
            (
                make_meta(game_id="a", date=day(1), white="Moi", white_elo=600),
                summary(95.0, {best: 30}, acpl=20),  # 1350 (plafond : Elo + 750)
            ),
            (
                make_meta(game_id="b", date=day(2), white="Moi", white_elo=600),
                summary(60.0, {best: 30}, acpl=110),  # 450
            ),
            (
                make_meta(game_id="c", date=day(3), black="Moi", black_elo=1500),
                summary(70.0, {best: 30}, color="black", acpl=60),  # 1000
            ),
            (
                make_meta(game_id="d", date=day(4), white="Moi", white_elo=None),
                summary(99.0, {best: 30}),
            ),
        ]
    )
    assert ids(sort_games(entries, ME, "rating", True)) == ["a", "c", "b", "d"]
    assert ids(sort_games(entries, ME, "rating", False)) == ["b", "c", "a", "d"]


def test_sort_text_and_time_control(make_meta: MetaFactory) -> None:
    """Adversaire et ouverture sans casse ; cadence par durée estimée, correspondance à la fin."""
    entries = newest_first(
        [
            (
                make_meta(
                    game_id="a",
                    date=day(1),
                    white="Moi",
                    black="zoé",
                    time_control="600+5",
                    eco="B01",
                    opening="Scandinavian Defense",
                ),
                None,
            ),
            (
                make_meta(
                    game_id="b",
                    date=day(2),
                    white="Moi",
                    black="Alice",
                    time_control="180+2",
                    eco=None,
                    opening=None,
                ),
                None,
            ),
            (
                make_meta(
                    game_id="c",
                    date=day(3),
                    white="bob",
                    black="Moi",
                    time_control="1/86400",
                    eco="A00",
                    opening="Polish Opening",
                ),
                None,
            ),
            (
                make_meta(
                    game_id="d",
                    date=day(4),
                    site=Site.CHESSCOM,
                    white="moi_cc",
                    black="x",
                    time_control="900",
                ),
                None,
            ),
        ]
    )
    assert ids(sort_games(entries, ME, "opponent", False)) == ["b", "c", "d", "a"]
    assert ids(sort_games(entries, ME, "time_control", False)) == ["b", "a", "d", "c"]
    assert ids(sort_games(entries, ME, "opening", False)) == ["c", "a", "d"] + ["b"]
    assert ids(sort_games(entries, ME, "site", False)) == ["d", "c", "b", "a"]
    assert ids(sort_games(entries, ME, "date", False)) == ["a", "b", "c", "d"]


def test_every_column_and_unknown_sort(make_meta: MetaFactory) -> None:
    """Toutes les colonnes acceptent une partie sans résumé ; un tri inconnu est refusé."""
    meta: GameMeta = make_meta(white="Moi")
    for key in SORT_KEYS:
        assert len(sort_games([(meta, None), (meta, summary(50.0))], ME, key, True)) == 2
    with pytest.raises(ValueError, match="Tri inconnu"):
        sort_games([], ME, "pseudo", True)


def test_sort_by_player_name_then_color(make_meta: MetaFactory) -> None:
    """Colonne « Joueur » : pseudo du compte (sans casse), puis blancs avant noirs ; avec un
    seul compte, la couleur départage (égalités : la plus récente d'abord)."""
    everyone = [*ME, (Site.LICHESS, "alice"), (Site.CHESSCOM, "Zoe")]
    entries = newest_first(
        [
            (make_meta(game_id="a", date=day(1), white="x", black="Moi"), None),
            (make_meta(game_id="b", date=day(2), white="Alice", black="y"), None),
            (make_meta(game_id="c", date=day(3), white="Moi", black="z"), None),
            (make_meta(game_id="d", date=day(4), site=Site.CHESSCOM, white="t", black="zoe"), None),
            (make_meta(game_id="e", date=day(5), white="alice", black="w"), None),
            (make_meta(game_id="f", date=day(6), white="v", black="moi"), None),
        ]
    )
    assert ids(sort_games(entries, everyone, "player", False)) == ["e", "b", "c", "f", "a", "d"]
    assert ids(sort_games(entries, everyone, "player", True)) == ["d", "f", "a", "c", "e", "b"]
    mine = [e for e in entries if e[0].game_id in {"a", "c", "f"}]
    assert ids(sort_games(mine, ME, "player", False)) == ["c", "f", "a"]
