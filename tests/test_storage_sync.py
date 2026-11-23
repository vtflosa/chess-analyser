"""Tests de la synchronisation incrémentale, avec des sources en mémoire."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import GameFactory

from chess_analyzer.models import Game, Site, SyncReport, SyncState
from chess_analyzer.sources import InMemorySource, SourceError
from chess_analyzer.storage.database import GameDatabase
from chess_analyzer.storage.sync import SyncCancelled, Synchronizer, main

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


def day(n: int) -> datetime:
    """Date du `n` novembre 2026 à midi UTC."""
    return datetime(2026, 11, n, 12, 0, tzinfo=UTC)


class SpySource:
    """Source en mémoire qui note les `since` reçus et peut échouer en route."""

    def __init__(self, site: Site, games: list[Game], fail_after: int | None = None) -> None:
        self._inner = InMemorySource(site, games, known_users=["vtflosa"])
        self.since_calls: list[datetime | None] = []
        self.fail_after = fail_after

    @property
    def site(self) -> Site:
        return self._inner.site

    def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
        self.since_calls.append(since)
        games = self._inner.fetch_games(username, since)
        return self._maybe_fail(games)

    def _maybe_fail(self, games: Iterator[Game]) -> Iterator[Game]:
        for i, game in enumerate(games):
            if self.fail_after is not None and i == self.fail_after:
                raise SourceError("coupure réseau")
            yield game


@pytest.fixture
def db() -> Iterator[GameDatabase]:
    with GameDatabase() as database:
        yield database


@pytest.fixture
def lichess_games(make_game: GameFactory) -> list[Game]:
    """Cinq parties Lichess, du 1er au 5 novembre, dans l'ordre de Lichess (récentes d'abord)."""
    return [make_game(game_id=f"l{n}", date=day(n)) for n in (5, 4, 3, 2, 1)]


def make_sync(db: GameDatabase, *sources: SpySource, batch_size: int = 2) -> Synchronizer:
    return Synchronizer(db, sources, batch_size=batch_size, clock=lambda: NOW)


# --- Première synchronisation puis incrémental ------------------------------------------


def test_first_sync_downloads_everything(db: GameDatabase, lichess_games: list[Game]) -> None:
    """Première synchro : pas de `since`, toutes les parties sont ajoutées."""
    source = SpySource(Site.LICHESS, lichess_games)
    report = make_sync(db, source).sync(Site.LICHESS, "vtflosa")

    assert report == SyncReport(Site.LICHESS, "vtflosa", fetched=5, added=5, completed=True)
    assert source.since_calls == [None]
    assert db.count_games() == 5
    assert db.get_sync_state(Site.LICHESS, "vtflosa") == SyncState(
        Site.LICHESS, "vtflosa", last_game_date=day(5), synced_at=NOW
    )


def test_second_sync_uses_last_game_date(
    db: GameDatabase, lichess_games: list[Game], make_game: GameFactory
) -> None:
    """Synchro suivante : `since` = dernière partie ; seules les nouvelles sont ajoutées."""
    source = SpySource(Site.LICHESS, lichess_games)
    make_sync(db, source).sync(Site.LICHESS, "vtflosa")

    newer = [make_game(game_id="l7", date=day(7)), make_game(game_id="l6", date=day(6))]
    source2 = SpySource(Site.LICHESS, newer + lichess_games)
    report = make_sync(db, source2).sync(Site.LICHESS, "vtflosa")

    assert source2.since_calls == [day(5)]
    # La partie du 5 revient (since inclus) mais n'est pas comptée comme nouvelle.
    assert (report.fetched, report.added) == (3, 2)
    assert db.count_games() == 7
    state = db.get_sync_state(Site.LICHESS, "vtflosa")
    assert state is not None
    assert state.last_game_date == day(7)


def test_sync_without_new_games_keeps_last_date(
    db: GameDatabase, lichess_games: list[Game]
) -> None:
    """Sans nouvelle partie, la date de la dernière partie ne change pas."""
    make_sync(db, SpySource(Site.LICHESS, lichess_games)).sync(Site.LICHESS, "vtflosa")
    later = datetime(2026, 11, 24, tzinfo=UTC)
    sync = Synchronizer(db, [SpySource(Site.LICHESS, lichess_games)], clock=lambda: later)
    report = sync.sync(Site.LICHESS, "vtflosa")
    assert report.added == 0
    assert db.get_sync_state(Site.LICHESS, "vtflosa") == SyncState(
        Site.LICHESS, "vtflosa", last_game_date=day(5), synced_at=later
    )


def test_account_without_games(db: GameDatabase) -> None:
    """Un compte sans partie est quand même marqué comme synchronisé."""
    report = make_sync(db, SpySource(Site.LICHESS, [])).sync(Site.LICHESS, "vtflosa")
    assert report.completed
    state = db.get_sync_state(Site.LICHESS, "vtflosa")
    assert state is not None
    assert state.last_game_date is None


def test_full_sync_ignores_state(db: GameDatabase, lichess_games: list[Game]) -> None:
    """`full=True` retélécharge tout l'historique."""
    make_sync(db, SpySource(Site.LICHESS, lichess_games)).sync(Site.LICHESS, "vtflosa")
    source = SpySource(Site.LICHESS, lichess_games)
    report = make_sync(db, source).sync(Site.LICHESS, "vtflosa", full=True)
    assert source.since_calls == [None]
    assert (report.fetched, report.added) == (5, 0)


# --- Progression, interruption, erreurs -------------------------------------------------


def test_progress_after_each_batch(db: GameDatabase, lichess_games: list[Game]) -> None:
    """`on_progress` est appelé après chaque lot complet, puis à la fin."""
    reports: list[SyncReport] = []
    make_sync(db, SpySource(Site.LICHESS, lichess_games)).sync(
        Site.LICHESS, "vtflosa", on_progress=reports.append
    )
    assert [(r.fetched, r.added, r.completed) for r in reports] == [
        (2, 2, False),
        (4, 4, False),
        (5, 5, True),
    ]


def test_cancel_keeps_received_games_but_not_state(
    db: GameDatabase, lichess_games: list[Game]
) -> None:
    """Une interruption garde les parties reçues mais ne fait pas avancer l'état.

    Lichess envoie les plus récentes d'abord : avancer `since` après une interruption
    ferait rater les parties plus anciennes jamais reçues.
    """
    received: list[int] = []
    source = SpySource(Site.LICHESS, lichess_games)

    def stop_after_three() -> bool:
        received.append(1)
        return len(received) >= 3

    with pytest.raises(SyncCancelled) as excinfo:
        make_sync(db, source).sync(Site.LICHESS, "vtflosa", should_stop=stop_after_three)

    assert (excinfo.value.report.fetched, excinfo.value.report.added) == (3, 3)
    assert db.count_games() == 3
    assert db.get_sync_state(Site.LICHESS, "vtflosa") is None

    # La synchro suivante repart de zéro et complète les parties manquantes.
    source2 = SpySource(Site.LICHESS, lichess_games)
    report = make_sync(db, source2).sync(Site.LICHESS, "vtflosa")
    assert source2.since_calls == [None]
    assert report.added == 2
    assert db.count_games() == 5


def test_source_error_keeps_received_games(db: GameDatabase, lichess_games: list[Game]) -> None:
    """Une erreur réseau en route : parties reçues gardées, erreur propagée, état inchangé."""
    source = SpySource(Site.LICHESS, lichess_games, fail_after=3)
    with pytest.raises(SourceError):
        make_sync(db, source, batch_size=50).sync(Site.LICHESS, "vtflosa")
    assert db.count_games() == 3
    assert db.get_sync_state(Site.LICHESS, "vtflosa") is None


def test_missing_source(db: GameDatabase) -> None:
    """Synchroniser un site sans source configurée est une erreur de programmation."""
    with pytest.raises(ValueError, match="chesscom"):
        make_sync(db, SpySource(Site.LICHESS, [])).sync(Site.CHESSCOM, "vtflosa")


def test_invalid_batch_size(db: GameDatabase) -> None:
    """Un lot doit contenir au moins une partie."""
    with pytest.raises(ValueError, match="batch_size"):
        Synchronizer(db, [], batch_size=0)


# --- Plusieurs comptes ------------------------------------------------------------------


def test_sync_all_continues_after_error(
    db: GameDatabase, lichess_games: list[Game], make_game: GameFactory
) -> None:
    """Un compte en erreur n'empêche pas la synchro des autres."""
    chesscom_games = [make_game(game_id="c1", site=Site.CHESSCOM, date=day(2))]
    sync = make_sync(
        db,
        SpySource(Site.LICHESS, lichess_games),
        SpySource(Site.CHESSCOM, chesscom_games),
    )
    reports = sync.sync_all(
        [(Site.LICHESS, "inconnu"), (Site.LICHESS, "vtflosa"), (Site.CHESSCOM, "vtflosa")]
    )
    assert [(r.site, r.username, r.added, r.completed) for r in reports] == [
        (Site.LICHESS, "inconnu", 0, False),
        (Site.LICHESS, "vtflosa", 5, True),
        (Site.CHESSCOM, "vtflosa", 1, True),
    ]
    assert reports[0].error is not None
    assert "introuvable" in reports[0].error
    assert db.count_games() == 6


# --- CLI --------------------------------------------------------------------------------


@pytest.fixture
def fake_sources(monkeypatch: pytest.MonkeyPatch, lichess_games: list[Game]) -> None:
    """Remplace les sources réelles du CLI par des sources en mémoire."""
    from chess_analyzer.sources import chesscom, lichess

    class FakeChessCom(SpySource):
        def __init__(self) -> None:
            super().__init__(Site.CHESSCOM, [])

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        lichess, "LichessSource", lambda token=None: SpySource(Site.LICHESS, lichess_games)
    )
    monkeypatch.setattr(chesscom, "ChessComSource", FakeChessCom)


@pytest.mark.usefixtures("fake_sources")
def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Le CLI synchronise les comptes demandés et affiche un bilan par compte."""

    db_path = tmp_path / "games.sqlite"
    assert main(["--db", str(db_path), "--lichess", "vtflosa", "--chesscom", "vtflosa"]) == 0
    out = capsys.readouterr().out
    assert "lichess/vtflosa : 5 nouvelles parties" in out
    assert "chesscom/vtflosa : 0 nouvelles parties" in out

    assert main(["--db", str(db_path), "--lichess", "inconnu"]) == 1
    assert "ÉCHEC" in capsys.readouterr().out


def test_cli_requires_an_account(tmp_path: Path) -> None:
    """Sans compte, le CLI s'arrête avec une erreur d'usage."""

    with pytest.raises(SystemExit) as excinfo:
        main(["--db", str(tmp_path / "games.sqlite")])
    assert excinfo.value.code == 2
