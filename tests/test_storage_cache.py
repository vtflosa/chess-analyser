"""Cache de la base : analyses, commentaires de l'IA, analyse en direct, migration 5, élagage."""

import sqlite3
import subprocess
import sys
import threading
import zlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import chess
import pytest

from chess_analyzer.models import (
    EngineLine,
    Game,
    GameMeta,
    PositionAnalysis,
    Result,
    Score,
    Site,
)
from chess_analyzer.storage import database
from chess_analyzer.storage.codec import decode_positions, encode_positions
from chess_analyzer.storage.database import (
    MIGRATIONS,
    SCHEMA_VERSION,
    CommentKey,
    GameDatabase,
    LiveKey,
    backup_path,
)

FMT = "1-sf19-d14-l2"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
KEY = CommentKey(9, "coach", "white")


def game(game_id: str, days_old: int = 0, white: str = "joueur_a") -> Game:
    meta = GameMeta(
        game_id=game_id,
        site=Site.LICHESS,
        date=NOW - timedelta(days=days_old),
        white=white,
        black="joueur_b",
        white_elo=1000,
        black_elo=1000,
        time_control="600+0",
        result=Result("1-0"),
        eco=None,
        opening=None,
    )
    return Game(meta, "1. e4 e5 *")


def position(fen: str = chess.STARTING_FEN, cp: int = 30) -> PositionAnalysis:
    return PositionAnalysis(
        fen,
        14,
        "Stockfish 19",
        (
            EngineLine(1, Score(cp=cp), ("e2e4", "e7e5"), 14),
            EngineLine(2, Score(mate=-3), ("d2d4",), 13),
        ),
    )


@pytest.fixture
def db(tmp_path: Path) -> Iterator[GameDatabase]:
    with GameDatabase(tmp_path / "games.sqlite") as base:
        yield base


# --- Codec ---------------------------------------------------------------------------------


def test_codec_round_trip() -> None:
    """Score en centipions ou en mat, plusieurs lignes, position finie (sans ligne)."""
    over = PositionAnalysis("8/8/8/8/8/8/8/8 w - - 0 1", 0, "Stockfish 19", ())
    positions = (position(), position(cp=0), over)
    assert decode_positions(encode_positions(positions)) == positions
    assert decode_positions(encode_positions(())) == ()


@pytest.mark.parametrize(
    "blob", [b"", b"pas du zlib", zlib.compress(b"[]"), zlib.compress(b"{"), zlib.compress(b"{}")]
)
def test_codec_rejects_damaged_bytes(blob: bytes) -> None:
    with pytest.raises(ValueError):
        decode_positions(blob)


# --- Migration 5 -----------------------------------------------------------------------------


def make_v4(path: Path) -> None:
    """Base telle que la laissait la version précédente du programme, avec une partie."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    for version, script in enumerate(MIGRATIONS[:4], start=1):
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;")
    conn.execute(
        "INSERT INTO games (site, game_id, date, white, black, time_control, result, pgn, added_at)"
        " VALUES ('lichess', 'g1', '2026-11-01T10:00:00.000+00:00', 'joueur_a', 'joueur_b',"
        " '600+0', '1-0', '1. e4 *', '2026-11-01T10:00:00.000+00:00')"
    )
    conn.commit()
    conn.close()


def test_migration_5_keeps_games_and_backs_up(tmp_path: Path) -> None:
    path = tmp_path / "games.sqlite"
    make_v4(path)
    with GameDatabase(path) as base:
        assert base.schema_version == SCHEMA_VERSION == 5
        assert base.count_games() == 1
        base.save_analysis(Site.LICHESS, "g1", FMT, [position()], 14)
    copy = sqlite3.connect(backup_path(path, 4))
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 4
    assert copy.execute("SELECT COUNT(*) FROM games").fetchone()[0] == 1
    copy.close()


def test_migration_by_several_threads(tmp_path: Path) -> None:
    """Au démarrage, plusieurs appels ouvrent la base en même temps (40 échecs sur 40 avant)."""
    for round_ in range(10):
        path = tmp_path / f"games{round_}.sqlite"
        make_v4(path)
        errors: list[Exception] = []
        barrier = threading.Barrier(4)

        def open_it(
            path: Path = path,
            barrier: threading.Barrier = barrier,
            errors: list[Exception] = errors,
        ) -> None:
            barrier.wait()
            try:
                with GameDatabase(path) as base:
                    assert base.count_games() == 1
            except Exception as exc:  # noqa: BLE001 — compté ci-dessous
                errors.append(exc)

        threads = [threading.Thread(target=open_it) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []


def test_migration_by_several_processes(tmp_path: Path) -> None:
    """Deux applications lancées en même temps ; la copie reste celle de l'ancienne version."""
    path = tmp_path / "games.sqlite"
    make_v4(path)
    code = (
        "import sys; from chess_analyzer.storage.database import GameDatabase; "
        "GameDatabase(sys.argv[1]).close()"
    )
    processes = [
        subprocess.Popen([sys.executable, "-c", code, str(path)], stderr=subprocess.PIPE)
        for _ in range(4)
    ]
    assert [(p.communicate()[1], p.returncode) for p in processes] == [(b"", 0)] * 4
    copy = sqlite3.connect(backup_path(path, 4))
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 4
    copy.close()


def test_failed_migration_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "games.sqlite"
    make_v4(path)
    broken = (*MIGRATIONS[:4], "CREATE TABLE neuve (x);\nCREATE TABLE games (x);")
    monkeypatch.setattr(database, "MIGRATIONS", broken)
    with pytest.raises(database.DatabaseError):
        GameDatabase(path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'neuve'").fetchall() == []
    conn.close()


# --- Analyses et commentaires ----------------------------------------------------------------


def test_analysis_is_kept_for_its_format_only(db: GameDatabase) -> None:
    db.add_game(game("g1"))
    db.save_analysis(Site.LICHESS, "g1", FMT, [position(), position(cp=5)], 14)
    assert db.get_analysis(Site.LICHESS, "g1", FMT) == (position(), position(cp=5))
    assert db.get_analysis(Site.LICHESS, "g1", "autre") is None
    assert db.get_analysis(Site.LICHESS, "g2", FMT) is None
    with pytest.raises(ValueError, match="absente"):
        db.save_analysis(Site.LICHESS, "g2", FMT, [position()], 14)


def test_damaged_analysis_is_ignored(db: GameDatabase) -> None:
    db.add_game(game("g1"))
    db.save_analysis(Site.LICHESS, "g1", FMT, [position()], 14)
    db._conn.execute("UPDATE analyses SET data = x'00'")
    assert db.get_analysis(Site.LICHESS, "g1", FMT) is None


def test_comment_is_kept_for_its_facts_and_prompt(db: GameDatabase) -> None:
    db.add_game(game("g1"))
    data = {"text": "Aïe, une gaffe.", "provider": "gemini"}
    db.save_comment(Site.LICHESS, "g1", KEY, "faits", 1, data)
    assert db.get_comment(Site.LICHESS, "g1", KEY, "faits", 1) == data
    assert db.get_comment(Site.LICHESS, "g1", KEY, "autres", 1) is None
    assert db.get_comment(Site.LICHESS, "g1", KEY, "faits", 2) is None
    other = CommentKey(9, "coach", "black")
    assert db.get_comment(Site.LICHESS, "g1", other, "faits", 1) is None
    with pytest.raises(ValueError, match="absente"):
        db.save_comment(Site.LICHESS, "g2", KEY, "faits", 1, data)


def test_cache_follows_the_game(db: GameDatabase) -> None:
    """Retirer un compte efface aussi les analyses et les commentaires de ses parties."""
    player = db.save_player("joueur_a", None)
    db.add_game(game("g1"))
    db.save_analysis(Site.LICHESS, "g1", FMT, [position()], 14)
    db.save_comment(Site.LICHESS, "g1", KEY, "faits", 1, {"text": "x"})
    db.delete_player(player.player_id)
    assert db.storage_sizes()["games"] == 0


# --- Analyse en direct -------------------------------------------------------------------------


def live_key(n: int = 0) -> LiveKey:
    return (f"position {n}", False, 8, 2, "sf19-t7")


def test_live_round_trip(db: GameDatabase) -> None:
    db.save_live(live_key(), position(), 1_900_000, 8.0)
    assert db.get_live(live_key()) == (position(), 1_900_000, 8.0)
    assert db.get_live((*live_key()[:2], 12, 2, "sf19-t7")) is None


def test_live_prune_drops_the_least_recently_seen(db: GameDatabase) -> None:
    for n in range(10):
        db.save_live(live_key(n), position(), None, 8.0)
        db._conn.execute(
            "UPDATE live_positions SET used_at = ? WHERE fen = ?",
            (f"2026-11-{n + 1:02}T00:00:00.000+00:00", f"position {n}"),
        )
    db._conn.commit()
    assert db.get_live(live_key(0)) is not None  # relue : devient la plus récente
    size = db.storage_sizes()["live"]
    assert db.prune_live(size) == 0
    assert db.prune_live(size // 2) > 0
    assert db.storage_sizes()["live"] <= size // 2
    assert db.get_live(live_key(0)) is not None
    assert db.get_live(live_key(1)) is None
    assert db.get_live(live_key(9)) is not None


# --- Élagage des parties -----------------------------------------------------------------------


def fill(db: GameDatabase, *specs: tuple[str, int, int | None]) -> None:
    """Parties `(id, âge en jours, ouverte il y a n jours)`, avec analyse et commentaire."""
    for game_id, age, opened in specs:
        db.add_game(game(game_id, age))
        db.save_analysis(Site.LICHESS, game_id, FMT, [position()], 14)
        db.save_comment(Site.LICHESS, game_id, KEY, "faits", 1, {"text": "x" * 50})
        if opened is not None:
            db.touch_game(Site.LICHESS, game_id, NOW - timedelta(days=opened))


def kept(db: GameDatabase, table: str) -> set[str]:
    return {row[0] for row in db._conn.execute(f"SELECT game_id FROM {table}")}


def test_prune_order(db: GameDatabase) -> None:
    """Analyses des plus anciennes, puis leurs textes ; les parties ouvertes en dernier recours."""
    fill(db, ("neuve", 1, None), ("moyenne", 50, None), ("vieille", 400, None))
    fill(db, ("rouverte", 500, 3), ("oubliee", 300, 40))
    analyses = db._size("analyses") // 5
    total = db.storage_sizes()["games"]

    db.prune_games(total, now=NOW)
    assert len(kept(db, "analyses")) == 5

    db.prune_games(total - 1, now=NOW)  # une seule analyse suffit : la plus ancienne non ouverte
    assert kept(db, "analyses") == {"neuve", "moyenne", "rouverte", "oubliee"}
    assert len(kept(db, "comments")) == 5

    db.prune_games(total - 4 * analyses, now=NOW)  # les quatre non ouvertes
    assert kept(db, "analyses") == {"rouverte"}
    assert len(kept(db, "comments")) == 5

    db.prune_games(db.storage_sizes()["games"] - 1, now=NOW)  # puis les textes, dans cet ordre
    assert kept(db, "analyses") == {"rouverte"}
    assert kept(db, "comments") == {"neuve", "moyenne", "rouverte", "oubliee"}

    db.prune_games(analyses, now=NOW)  # dernier recours : l'analyse de la partie ouverte
    assert kept(db, "analyses") == set()
    db.prune_games(0, now=NOW)
    assert db.storage_sizes()["games"] == 0
    assert db.count_games() == 5  # les parties, elles, ne sont jamais effacées


def test_last_resort_drops_the_least_recently_opened(db: GameDatabase) -> None:
    fill(db, ("hier", 100, 1), ("semaine", 10, 7))
    db.prune_games(db.storage_sizes()["games"] - 1, now=NOW)
    assert kept(db, "analyses") == {"hier"}


def test_clear_cache_keeps_the_games(db: GameDatabase) -> None:
    fill(db, ("g1", 1, None))
    db.save_live(live_key(), position(), None, 8.0)
    db.clear_cache()
    assert db.storage_sizes() == {"games": 0, "live": 0}
    assert db.count_games() == 1


def test_compact_gives_the_space_back(db: GameDatabase, tmp_path: Path) -> None:
    db.add_game(game("g1"))
    with db._conn:
        db._conn.executemany(
            "INSERT INTO live_positions VALUES (?, 0, 8, 2, 'sf', ?, NULL, 8.0, '')",
            ((str(n), bytes(5000)) for n in range(400)),
        )
    assert db.compact(1_000_000) is False  # rien de libre
    db.clear_cache()
    before = (tmp_path / "games.sqlite").stat().st_size
    assert db.compact(1_000_000) is True
    assert (tmp_path / "games.sqlite").stat().st_size < before / 4
    assert db.count_games() == 1


def test_compact_gives_up_when_the_database_is_busy(db: GameDatabase, tmp_path: Path) -> None:
    other = sqlite3.connect(tmp_path / "games.sqlite")
    other.execute("BEGIN IMMEDIATE")
    try:
        assert db.compact(0) is False
    finally:
        other.rollback()
        other.close()
    assert db.compact(0) is True
