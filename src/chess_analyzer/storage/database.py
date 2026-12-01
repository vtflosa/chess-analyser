"""Stockage local des parties dans SQLite.

Tables :

- `games` : une ligne par partie, clé unique (`site`, `game_id`), métadonnées + PGN ;
- `sync_state` : dernière synchronisation par site et par compte ;
- `players` : joueurs (personnes) et leurs pseudos Lichess et/ou Chess.com, qui peuvent
  être différents ; un pseudo appartient à un seul joueur ;
- `reports` : résumé de la dernière analyse d'une partie (précision, ACPL et compteurs
  par camp, moteur, profondeur, version des règles de classement : un résumé d'une version
  inférieure à `CLASSIFICATION_VERSION` est réanalysé en arrière-plan, après les parties
  jamais analysées).

Cache (recalculable, élagué selon `[cache] max_mb`, voir `cache_budget.py`) :

- `analyses` : positions analysées d'une partie (`storage/codec.py`, ≈ 4 Ko) ; le rapport est
  reconstruit à la lecture (≈ 16 ms), sans Stockfish ;
- `comments` : commentaires de l'IA (≈ 1 Ko), valables tant que les faits du coup et les
  consignes n'ont pas changé ;
- `live_positions` : résultats de l'analyse en direct.

Les deux premières suivent leur partie (effacées avec elle, en cascade).

Les dates sont stockées en texte ISO 8601, en UTC, à la milliseconde
(`2026-11-01T20:30:00.000+00:00`) : lisibles et triables comme du texte.
Les pseudos sont comparés sans tenir compte de la casse (`COLLATE NOCASE`).

Une connexion SQLite ne doit être utilisée que par un seul thread : l'UI ouvrira
une `GameDatabase` par worker.

Test manuel :

    python -m chess_analyzer.storage.database stats
    python -m chess_analyzer.storage.database list --user <pseudo> --max 20
    python -m chess_analyzer.storage.database export parties.pgn --user <pseudo>
"""

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

from chess_analyzer.analysis.classify import CLASSIFICATION_VERSION
from chess_analyzer.models import (
    Game,
    GameMeta,
    GameReport,
    MissKind,
    MoveCategory,
    Player,
    PositionAnalysis,
    ReportSummary,
    Result,
    SideReport,
    Site,
    SyncState,
)
from chess_analyzer.storage.codec import decode_positions, encode_positions

# Chaque entrée fait passer le schéma de la version i à i + 1 (PRAGMA user_version).
# Ne jamais modifier une migration publiée : en ajouter une nouvelle.
MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE games (
        site         TEXT NOT NULL,
        game_id      TEXT NOT NULL,
        date         TEXT NOT NULL,
        white        TEXT NOT NULL COLLATE NOCASE,
        black        TEXT NOT NULL COLLATE NOCASE,
        white_elo    INTEGER,
        black_elo    INTEGER,
        time_control TEXT NOT NULL,
        result       TEXT NOT NULL,
        eco          TEXT,
        opening      TEXT,
        pgn          TEXT NOT NULL,
        added_at     TEXT NOT NULL,
        PRIMARY KEY (site, game_id)
    );
    CREATE INDEX games_date ON games (date);
    CREATE INDEX games_white ON games (white, date);
    CREATE INDEX games_black ON games (black, date);

    CREATE TABLE sync_state (
        site           TEXT NOT NULL,
        username       TEXT NOT NULL COLLATE NOCASE,
        last_game_date TEXT,
        synced_at      TEXT NOT NULL,
        PRIMARY KEY (site, username)
    );
    """,
    """
    CREATE TABLE reports (
        site           TEXT NOT NULL,
        game_id        TEXT NOT NULL,
        engine         TEXT NOT NULL,
        depth          INTEGER NOT NULL,
        white_accuracy REAL,
        white_acpl     INTEGER,
        white_counts   TEXT NOT NULL,
        black_accuracy REAL,
        black_acpl     INTEGER,
        black_counts   TEXT NOT NULL,
        analysed_at    TEXT NOT NULL,
        PRIMARY KEY (site, game_id),
        FOREIGN KEY (site, game_id) REFERENCES games (site, game_id) ON DELETE CASCADE
    );
    """,
    # Les comptes déjà synchronisés deviennent des joueurs ; un même pseudo sur les deux
    # sites (sans tenir compte de la casse) est considéré comme la même personne.
    """
    CREATE TABLE players (
        player_id INTEGER PRIMARY KEY,
        lichess   TEXT UNIQUE COLLATE NOCASE,
        chesscom  TEXT UNIQUE COLLATE NOCASE,
        CHECK (lichess IS NOT NULL OR chesscom IS NOT NULL)
    );
    INSERT INTO players (lichess, chesscom)
    SELECT
        (SELECT s.username FROM sync_state s WHERE s.site = 'lichess' AND s.username = u.username),
        (SELECT s.username FROM sync_state s WHERE s.site = 'chesscom' AND s.username = u.username)
    FROM (SELECT DISTINCT username FROM sync_state ORDER BY username) u;
    """,
    # Version des règles de classement du résumé (1 : avant les catégories de Chess.com).
    """
    ALTER TABLE reports ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
    """,
    # Cache : analyses, commentaires de l'IA, analyse en direct ; date d'ouverture des parties
    # (une partie ouverte récemment garde son cache).
    """
    ALTER TABLE games ADD COLUMN opened_at TEXT;

    CREATE TABLE analyses (
        site    TEXT NOT NULL,
        game_id TEXT NOT NULL,
        format  TEXT NOT NULL,
        engine  TEXT NOT NULL,
        depth   INTEGER NOT NULL,
        data    BLOB NOT NULL,
        PRIMARY KEY (site, game_id),
        FOREIGN KEY (site, game_id) REFERENCES games (site, game_id) ON DELETE CASCADE
    );

    CREATE TABLE comments (
        site           TEXT NOT NULL,
        game_id        TEXT NOT NULL,
        ply            INTEGER NOT NULL,
        style          TEXT NOT NULL,
        viewer         TEXT NOT NULL,
        facts          TEXT NOT NULL,
        prompt_version INTEGER NOT NULL,
        data           TEXT NOT NULL,
        PRIMARY KEY (site, game_id, ply, style, viewer),
        FOREIGN KEY (site, game_id) REFERENCES games (site, game_id) ON DELETE CASCADE
    );

    CREATE TABLE live_positions (
        fen      TEXT NOT NULL,
        chess960 INTEGER NOT NULL,
        time_s   INTEGER NOT NULL,
        lines    INTEGER NOT NULL,
        engine   TEXT NOT NULL,
        data     BLOB NOT NULL,
        nps      INTEGER,
        elapsed  REAL NOT NULL,
        used_at  TEXT NOT NULL,
        PRIMARY KEY (fen, chess960, time_s, lines, engine)
    );
    CREATE INDEX live_positions_used ON live_positions (used_at);
    """,
)

SCHEMA_VERSION = len(MIGRATIONS)

# Attente d'un verrou SQLite tenu par une autre connexion (autre thread) avant d'échouer.
BUSY_TIMEOUT_S = 30.0
# Pages libres au-delà desquelles la base est compactée (`compact`).
VACUUM_MIN_BYTES = 20 * 1024 * 1024
# Une migration à la fois dans ce processus (les autres connexions attendent).
_MIGRATION_LOCK = threading.Lock()

_META_COLUMNS = (
    "site, game_id, date, white, black, white_elo, black_elo, time_control, result, eco, opening"
)


def backup_path(db_path: Path, version: int) -> Path:
    """Copie de la base faite avant de la migrer depuis la version `version` du schéma."""
    return db_path.with_name(f"{db_path.name}.v{version}.bak")


def default_db_path() -> Path:
    """Emplacement par défaut : `$XDG_DATA_HOME/chess_analyzer/games.sqlite`.

    Soit `~/.local/share/chess_analyzer/games.sqlite` sous Linux Mint.
    """
    data_home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data_home) / "chess_analyzer" / "games.sqlite"


# Une partie ouverte depuis moins longtemps garde son cache (sauf en dernier recours).
RECENT_DAYS = 30
# Place d'une position en direct en plus de son analyse (clé, index, dates), en octets.
_ROW_OVERHEAD = 120


@dataclass(frozen=True, slots=True)
class CommentKey:
    """Un commentaire d'une partie : demi-coup, style et joueur à qui l'on parle (`""` si aucun)."""

    ply: int
    style: str
    viewer: str


# (position, chess960, secondes, lignes, moteur) d'une analyse en direct.
LiveKey = tuple[str, bool, int, int, str]


class DatabaseError(Exception):
    """Base de données illisible ou créée par une version plus récente du programme."""


class GameDatabase:
    """Accès à la base SQLite des parties."""

    def __init__(self, path: Path | str = ":memory:") -> None:
        """Ouvre (ou crée) la base `path` et met son schéma à jour.

        `":memory:"` donne une base en mémoire, pratique pour les tests.
        """
        self._path = None if str(path) == ":memory:" else Path(path)
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_S)
        try:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if str(path) != ":memory:":
                self._enable_wal()
            self._migrate()
        except sqlite3.DatabaseError as exc:
            self._conn.close()
            raise DatabaseError(f"Base de données illisible ({path}) : {exc}") from exc
        except DatabaseError:
            self._conn.close()
            raise

    # --- Cycle de vie ---------------------------------------------------------------

    def close(self) -> None:
        """Ferme la connexion."""
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def schema_version(self) -> int:
        """Version du schéma (`PRAGMA user_version`)."""
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def _enable_wal(self) -> None:
        """Journal WAL : un worker peut lire pendant qu'un autre écrit.

        SQLite n'attend pas (`BUSY_TIMEOUT_S`) pour changer de journal : sur une base toute
        neuve, plusieurs threads l'ouvrent en même temps et certains échouaient (« database is
        locked », 3 premiers lancements sur 100). Un à la fois, et nouvel essai si un autre
        processus a la base.
        """
        deadline = time.monotonic() + BUSY_TIMEOUT_S
        with _MIGRATION_LOCK:
            while True:
                try:
                    self._conn.execute("PRAGMA journal_mode = WAL")
                    return
                except sqlite3.OperationalError:
                    if time.monotonic() > deadline:
                        raise
                time.sleep(0.05)

    def _migrate(self) -> None:
        version = self.schema_version
        if version > SCHEMA_VERSION:
            raise DatabaseError(
                f"Base en version {version}, ce programme ne connaît que la version "
                f"{SCHEMA_VERSION} : mettre le programme à jour."
            )
        if version == SCHEMA_VERSION:
            return
        # Au démarrage, plusieurs threads ouvrent la base en même temps : `BEGIN IMMEDIATE`
        # réserve l'écriture (les autres connexions attendent, même dans un autre processus) et
        # la version est relue une fois la base réservée. Sans ça, chacune lançait la migration
        # et toutes sauf une échouaient (« duplicate column name », 40 ouvertures sur 40).
        with _MIGRATION_LOCK:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                version = self.schema_version
                if self._path is not None and 0 < version < SCHEMA_VERSION:
                    self._backup_before_migration(version)
                for target, script in enumerate(MIGRATIONS[version:], start=version + 1):
                    for statement in _statements(script):
                        self._conn.execute(statement)
                    self._conn.execute(f"PRAGMA user_version = {target}")
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def _backup_before_migration(self, version: int) -> None:
        """Copie de la base avant de la migrer : `games.sqlite.v<version>.bak` (API `backup` de
        sqlite, journal WAL compris). Seule la dernière copie est gardée. Elle permet de revenir
        à la version précédente du programme (`update --rollback`), qui refuserait une base plus
        récente que lui."""
        assert self._path is not None
        backup = backup_path(self._path, version)
        for old in self._path.parent.glob(f"{self._path.name}.v*.bak"):
            if old != backup:
                old.unlink(missing_ok=True)
        # Connexion à part : celle-ci a déjà réservé la base (`BEGIN IMMEDIATE`).
        source, target = sqlite3.connect(self._path), sqlite3.connect(backup)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()

    # --- Parties ----------------------------------------------------------------------

    def add_game(self, game: Game) -> bool:
        """Ajoute ou met à jour une partie. Renvoie `True` si elle est nouvelle.

        Une partie déjà présente est remplacée : Lichess peut par exemple ajouter
        des évaluations au PGN si la partie a été analysée entre-temps.
        """
        with self._conn:
            return self._upsert(game)

    def add_games(self, games: Iterable[Game]) -> int:
        """Ajoute ou met à jour des parties en une seule transaction.

        Renvoie le nombre de parties nouvelles.
        """
        with self._conn:
            return sum(self._upsert(game) for game in games)

    def _upsert(self, game: Game) -> bool:
        m = game.meta
        values = {
            "site": str(m.site),
            "game_id": m.game_id,
            "date": _to_text(m.date),
            "white": m.white,
            "black": m.black,
            "white_elo": m.white_elo,
            "black_elo": m.black_elo,
            "time_control": m.time_control,
            "result": str(m.result),
            "eco": m.eco,
            "opening": m.opening,
            "pgn": game.pgn,
            "added_at": _to_text(datetime.now(UTC)),
        }
        updated = self._conn.execute(
            """
            UPDATE games SET date = :date, white = :white, black = :black,
                white_elo = :white_elo, black_elo = :black_elo,
                time_control = :time_control, result = :result, eco = :eco,
                opening = :opening, pgn = :pgn
            WHERE site = :site AND game_id = :game_id
            """,
            values,
        ).rowcount
        if updated:
            return False
        self._conn.execute(
            f"INSERT INTO games ({_META_COLUMNS}, pgn, added_at) VALUES "
            "(:site, :game_id, :date, :white, :black, :white_elo, :black_elo, "
            ":time_control, :result, :eco, :opening, :pgn, :added_at)",
            values,
        )
        return True

    def get_game(self, site: Site, game_id: str) -> Game | None:
        """Renvoie la partie (`site`, `game_id`), ou `None` si elle est absente."""
        row = self._conn.execute(
            f"SELECT {_META_COLUMNS}, pgn FROM games WHERE site = ? AND game_id = ?",
            (str(site), game_id),
        ).fetchone()
        if row is None:
            return None
        return Game(meta=_meta_from_row(row[:-1]), pgn=row[-1])

    def list_games(
        self,
        username: str | None = None,
        site: Site | None = None,
        limit: int | None = None,
        offset: int = 0,
        *,
        accounts: Iterable[tuple[Site, str]] | None = None,
    ) -> list[GameMeta]:
        """Métadonnées des parties, de la plus récente à la plus ancienne.

        `username` (sans tenir compte de la casse) et `site` filtrent les parties ;
        `accounts` garde les parties jouées par l'un des comptes `(site, pseudo)`, par
        exemple ceux d'un joueur (`Player.accounts`).
        Le PGN n'est pas chargé : utiliser `get_game` pour la partie choisie.
        """
        where, params = _filters(username, site, accounts)
        sql = f"SELECT {_META_COLUMNS} FROM games {where} ORDER BY date DESC, game_id"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params += [limit, offset]
        return [_meta_from_row(row) for row in self._conn.execute(sql, params)]

    def recent_games(
        self, accounts: Iterable[tuple[Site, str]], since: datetime, limit: int
    ) -> list[GameMeta]:
        """La partie la plus récente de ces comptes et celles ajoutées à la base depuis `since`,
        de la plus récente à la plus ancienne, au plus `limit`."""
        where, params = _filters(None, None, accounts)
        rows = self._conn.execute(
            f"SELECT {_META_COLUMNS}, added_at FROM games {where} ORDER BY date DESC, game_id",
            params,
        )
        recent: list[GameMeta] = []
        for rank, (*columns, added_at) in enumerate(rows):
            if len(recent) >= limit:
                break
            if rank == 0 or added_at >= _to_text(since):
                recent.append(_meta_from_row(tuple(columns)))
        return recent

    def iter_pgns(self, username: str | None = None, site: Site | None = None) -> Iterable[str]:
        """PGN des parties filtrées, de la plus ancienne à la plus récente."""
        where, params = _filters(username, site)
        sql = f"SELECT pgn FROM games {where} ORDER BY date, game_id"
        for (pgn,) in self._conn.execute(sql, params):
            yield pgn

    def count_games(
        self,
        username: str | None = None,
        site: Site | None = None,
        *,
        accounts: Iterable[tuple[Site, str]] | None = None,
    ) -> int:
        """Nombre de parties, avec les mêmes filtres que `list_games`."""
        where, params = _filters(username, site, accounts)
        return int(self._conn.execute(f"SELECT COUNT(*) FROM games {where}", params).fetchone()[0])

    def latest_game_date(self, site: Site, username: str) -> datetime | None:
        """Date de début de la partie la plus récente de `username` sur `site`."""
        where, params = _filters(username, site)
        row = self._conn.execute(f"SELECT MAX(date) FROM games {where}", params).fetchone()
        return _from_text(row[0]) if row[0] else None

    def export_pgn(
        self, path: Path | str, username: str | None = None, site: Site | None = None
    ) -> int:
        """Écrit les parties filtrées dans un fichier PGN. Renvoie le nombre de parties."""
        count = 0
        with Path(path).open("w", encoding="utf-8") as f:
            for pgn in self.iter_pgns(username, site):
                f.write(pgn.strip() + "\n\n\n")
                count += 1
        return count

    # --- Résumés d'analyse ---------------------------------------------------------------

    def save_report_summary(
        self,
        site: Site,
        game_id: str,
        report: GameReport,
        analysed_at: datetime | None = None,
    ) -> ReportSummary:
        """Enregistre (ou remplace) le résumé de l'analyse d'une partie stockée, avec la
        version actuelle des règles de classement (`CLASSIFICATION_VERSION`)."""
        summary = ReportSummary(
            engine_name=report.engine_name,
            depth=report.depth,
            white=report.white,
            black=report.black,
            analysed_at=analysed_at or datetime.now(UTC),
        )
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO reports (site, game_id, engine, depth,
                        white_accuracy, white_acpl, white_counts,
                        black_accuracy, black_acpl, black_counts, analysed_at, version)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(site),
                        game_id,
                        summary.engine_name,
                        summary.depth,
                        summary.white.accuracy,
                        summary.white.acpl,
                        _counts_to_json(summary.white),
                        summary.black.accuracy,
                        summary.black.acpl,
                        _counts_to_json(summary.black),
                        _to_text(summary.analysed_at),
                        CLASSIFICATION_VERSION,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Partie absente de la base : {site}/{game_id}") from exc
        return summary

    def get_report_summary(self, site: Site, game_id: str) -> ReportSummary | None:
        """Résumé de la dernière analyse de la partie, ou `None` si elle n'a pas été analysée."""
        row = self._conn.execute(
            f"SELECT {_SUMMARY_COLUMNS} FROM reports WHERE site = ? AND game_id = ?",
            (str(site), game_id),
        ).fetchone()
        return _summary_from_row(row) if row else None

    def get_report_summaries(
        self, keys: Iterable[tuple[Site, str]]
    ) -> dict[tuple[Site, str], ReportSummary]:
        """Résumés des parties `keys` déjà analysées (les autres sont absentes du dict)."""
        keys = list(keys)
        found: dict[tuple[Site, str], ReportSummary] = {}
        for start in range(0, len(keys), 200):  # limite de paramètres SQLite
            chunk = keys[start : start + 200]
            pairs = " OR ".join("(site = ? AND game_id = ?)" for _ in chunk)
            params = [value for site, game_id in chunk for value in (str(site), game_id)]
            for row in self._conn.execute(
                f"SELECT site, game_id, {_SUMMARY_COLUMNS} FROM reports WHERE {pairs}", params
            ):
                found[(Site(row[0]), row[1])] = _summary_from_row(row[2:])
        return found

    def unanalysed_games(self, limit: int | None = None) -> list[GameMeta]:
        """Parties à analyser : sans résumé, puis celles dont le résumé date d'anciennes règles
        de classement (version < `CLASSIFICATION_VERSION`) ; de la plus récente à la plus
        ancienne dans chaque groupe."""
        sql = (
            f"SELECT {', '.join('g.' + c.strip() for c in _META_COLUMNS.split(','))} "
            "FROM games g LEFT JOIN reports r ON r.site = g.site AND r.game_id = g.game_id "
            "WHERE r.game_id IS NULL OR r.version < ? "
            "ORDER BY r.game_id IS NOT NULL, g.date DESC, g.game_id"
        )
        params: list[object] = [CLASSIFICATION_VERSION]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [_meta_from_row(row) for row in self._conn.execute(sql, params)]

    def count_unanalysed(self) -> int:
        """Nombre de parties à analyser (sans résumé ou résumé d'anciennes règles)."""
        return int(
            self._conn.execute(
                "SELECT COUNT(*) FROM games g LEFT JOIN reports r "
                "ON r.site = g.site AND r.game_id = g.game_id "
                "WHERE r.game_id IS NULL OR r.version < ?",
                (CLASSIFICATION_VERSION,),
            ).fetchone()[0]
        )

    # --- Cache : analyses, commentaires de l'IA, analyse en direct ---------------------------

    def touch_game(self, site: Site, game_id: str, opened_at: datetime | None = None) -> None:
        """Note que la partie vient d'être ouverte (son cache est gardé en priorité)."""
        with self._conn:
            self._conn.execute(
                "UPDATE games SET opened_at = ? WHERE site = ? AND game_id = ?",
                (_to_text(opened_at or datetime.now(UTC)), str(site), game_id),
            )

    def save_analysis(
        self, site: Site, game_id: str, fmt: str, positions: Iterable[PositionAnalysis], depth: int
    ) -> None:
        """Garde les positions analysées d'une partie ; `ValueError` si elle n'est plus en base."""
        kept = tuple(positions)
        engine = kept[0].engine_name if kept else ""
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO analyses (site, game_id, format, engine, depth, data) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (str(site), game_id, fmt, engine, depth, encode_positions(kept)),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Partie absente de la base : {site}/{game_id}") from exc

    def get_analysis(
        self, site: Site, game_id: str, fmt: str
    ) -> tuple[PositionAnalysis, ...] | None:
        """Positions gardées sous ce format, ou `None` (absentes, autre format, illisibles)."""
        row = self._conn.execute(
            "SELECT data FROM analyses WHERE site = ? AND game_id = ? AND format = ?",
            (str(site), game_id, fmt),
        ).fetchone()
        if row is None:
            return None
        try:
            return decode_positions(row[0])
        except ValueError:
            return None  # cache abîmé : la partie sera réanalysée

    def save_comment(
        self,
        site: Site,
        game_id: str,
        key: CommentKey,
        facts: str,
        prompt_version: int,
        data: dict[str, Any],
    ) -> None:
        """Garde un commentaire de l'IA ; `ValueError` si la partie n'est plus en base."""
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO comments (site, game_id, ply, style, viewer, facts, "
                    "prompt_version, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(site),
                        game_id,
                        key.ply,
                        key.style,
                        key.viewer,
                        facts,
                        prompt_version,
                        json.dumps(data, ensure_ascii=False),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Partie absente de la base : {site}/{game_id}") from exc

    def get_comment(
        self, site: Site, game_id: str, key: CommentKey, facts: str, prompt_version: int
    ) -> dict[str, Any] | None:
        """Commentaire gardé, s'il porte sur les mêmes faits avec les mêmes consignes."""
        row = self._conn.execute(
            "SELECT data FROM comments WHERE site = ? AND game_id = ? AND ply = ? AND style = ? "
            "AND viewer = ? AND facts = ? AND prompt_version = ?",
            (str(site), game_id, key.ply, key.style, key.viewer, facts, prompt_version),
        ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row[0])
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def save_live(
        self, key: LiveKey, analysis: PositionAnalysis, nps: int | None, elapsed_s: float
    ) -> None:
        """Garde le résultat final de l'analyse en direct d'une position."""
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO live_positions (fen, chess960, time_s, lines, engine, "
                "data, nps, elapsed, used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*key, encode_positions((analysis,)), nps, elapsed_s, _to_text(datetime.now(UTC))),
            )

    def get_live(self, key: LiveKey) -> tuple[PositionAnalysis, int | None, float] | None:
        """`(analyse, nœuds par seconde, durée)` gardés pour cette position, ou `None`."""
        where = "fen = ? AND chess960 = ? AND time_s = ? AND lines = ? AND engine = ?"
        row = self._conn.execute(
            f"SELECT data, nps, elapsed FROM live_positions WHERE {where}", key
        ).fetchone()
        if row is None:
            return None
        try:
            (analysis,) = decode_positions(row[0])
        except ValueError:
            return None
        with self._conn:  # récemment vue : effacée en dernier
            self._conn.execute(
                f"UPDATE live_positions SET used_at = ? WHERE {where}",
                (_to_text(datetime.now(UTC)), *key),
            )
        return analysis, row[1], row[2]

    def storage_sizes(self) -> dict[str, int]:
        """Octets de chaque cache : `games` (analyses + textes de l'IA) et `live`."""
        return {"games": self._size("analyses") + self._size("comments"), "live": self._live_size()}

    def _size(self, table: str) -> int:
        row = self._conn.execute(f"SELECT SUM(LENGTH(CAST(data AS BLOB))) FROM {table}").fetchone()
        return int(row[0] or 0)

    def _live_size(self) -> int:
        row = self._conn.execute(
            "SELECT SUM(LENGTH(data) + LENGTH(fen) + ?) FROM live_positions", (_ROW_OVERHEAD,)
        ).fetchone()
        return int(row[0] or 0)

    def prune_games(
        self,
        max_bytes: int,
        recent_days: int = RECENT_DAYS,
        now: datetime | None = None,
    ) -> int:
        """Ramène analyses et textes de l'IA sous `max_bytes` ; renvoie le nombre de parties
        touchées. Ordre d'effacement (choix de Florian) :

        1. analyses des parties jouées il y a le plus longtemps, sauf celles ouvertes depuis
           moins de `recent_days` jours (une analyse se refait en quelques secondes) ;
        2. textes de l'IA des mêmes parties (ils coûtent du quota) ;
        3. en dernier recours, parties ouvertes récemment, les moins récentes d'abord,
           analyses puis textes.
        """
        limit = _to_text((now or datetime.now(UTC)) - timedelta(days=recent_days))
        touched: set[tuple[str, str]] = set()
        groups = (
            ("(g.opened_at IS NULL OR g.opened_at < ?)", "g.date"),
            ("g.opened_at >= ?", "g.opened_at"),
        )
        with self._conn:
            total = self._size("analyses") + self._size("comments")
            for condition, order in groups:
                for table in ("analyses", "comments"):
                    if total <= max_bytes:
                        return len(touched)
                    rows = self._conn.execute(
                        "SELECT c.site, c.game_id, SUM(LENGTH(CAST(c.data AS BLOB))) "
                        f"FROM {table} c "
                        "JOIN games g ON g.site = c.site AND g.game_id = c.game_id "
                        f"WHERE {condition} GROUP BY c.site, c.game_id ORDER BY {order}, c.game_id",
                        (limit,),
                    ).fetchall()
                    for site, game_id, size in rows:
                        if total <= max_bytes:
                            break
                        self._conn.execute(
                            f"DELETE FROM {table} WHERE site = ? AND game_id = ?", (site, game_id)
                        )
                        total -= size
                        touched.add((site, game_id))
        return len(touched)

    def prune_live(self, max_bytes: int) -> int:
        """Efface les positions en direct les moins récemment vues au-delà de `max_bytes`
        (jusqu'à 95 %, pour ne pas recommencer à chaque écriture) ; renvoie leur nombre."""
        total = self._live_size()
        if total <= max_bytes:
            return 0
        removed = 0
        with self._conn:
            rows = self._conn.execute(
                "SELECT rowid, LENGTH(data) + LENGTH(fen) + ? FROM live_positions ORDER BY used_at",
                (_ROW_OVERHEAD,),
            ).fetchall()
            for rowid, size in rows:
                if total <= max_bytes * 0.95:
                    break
                self._conn.execute("DELETE FROM live_positions WHERE rowid = ?", (rowid,))
                total -= size
                removed += 1
        return removed

    def clear_cache(self) -> None:
        """Vide les trois caches (les parties, leurs résumés et les comptes restent)."""
        with self._conn:
            for table in ("analyses", "comments", "live_positions"):
                self._conn.execute(f"DELETE FROM {table}")

    def compact(self, min_free_bytes: int = VACUUM_MIN_BYTES) -> bool:
        """Rend au disque la place libérée (`VACUUM`) s'il y en a assez ; `False` sinon, ou si
        la base est occupée (ce sera pour une autre fois)."""
        free = self._conn.execute("PRAGMA freelist_count").fetchone()[0]
        page = self._conn.execute("PRAGMA page_size").fetchone()[0]
        if free * page < min_free_bytes:
            return False
        try:
            self._conn.execute("PRAGMA busy_timeout = 0")
            self._conn.execute("VACUUM")
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.OperationalError:
            return False
        finally:
            self._conn.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_S * 1000)}")
        return True

    # --- Joueurs --------------------------------------------------------------------------

    def list_players(self) -> list[Player]:
        """Joueurs dans l'ordre de leur création."""
        rows = self._conn.execute(
            "SELECT player_id, lichess, chesscom FROM players ORDER BY player_id"
        )
        return [Player(*row) for row in rows]

    def get_player(self, player_id: int) -> Player | None:
        """Le joueur `player_id`, ou `None` s'il n'existe pas."""
        row = self._conn.execute(
            "SELECT player_id, lichess, chesscom FROM players WHERE player_id = ?", (player_id,)
        ).fetchone()
        return Player(*row) if row else None

    def save_player(
        self, lichess: str | None, chesscom: str | None, player_id: int | None = None
    ) -> Player:
        """Crée un joueur (`player_id=None`) ou modifie ses pseudos ; renvoie le joueur.

        Les pseudos vides deviennent `None` ; il en faut au moins un. Lève `ValueError` si
        un pseudo appartient déjà à un autre joueur, `LookupError` si `player_id` n'existe pas.
        Les parties déjà téléchargées restent en base.
        """
        names = {Site.LICHESS: _clean_name(lichess), Site.CHESSCOM: _clean_name(chesscom)}
        if not any(names.values()):
            raise ValueError("Indique au moins un pseudo (Lichess ou Chess.com)")
        for site, name in names.items():
            if name is None:
                continue
            column = str(site)  # nom de colonne connu : lichess | chesscom
            row = self._conn.execute(
                f"SELECT player_id FROM players WHERE {column} = ? AND player_id IS NOT ?",
                (name, player_id),
            ).fetchone()
            if row:
                raise ValueError(f"Le pseudo {site.label} « {name} » est déjà dans un autre compte")
        with self._conn:
            if player_id is None:
                cursor = self._conn.execute(
                    "INSERT INTO players (lichess, chesscom) VALUES (?, ?)",
                    (names[Site.LICHESS], names[Site.CHESSCOM]),
                )
                player_id = int(cursor.lastrowid or 0)
            elif not self._conn.execute(
                "UPDATE players SET lichess = ?, chesscom = ? WHERE player_id = ?",
                (names[Site.LICHESS], names[Site.CHESSCOM], player_id),
            ).rowcount:
                raise LookupError(f"Joueur introuvable : {player_id}")
        return Player(player_id, names[Site.LICHESS], names[Site.CHESSCOM])

    def delete_player(self, player_id: int) -> int:
        """Supprime un joueur et nettoie la base ; renvoie le nombre de parties supprimées.

        Sont supprimés : le joueur, l'état de synchronisation de ses comptes et ses parties
        (avec leurs résumés d'analyse, en cascade). Une partie jouée contre un autre joueur
        enregistré est gardée, puisqu'elle apparaît aussi dans la liste de celui-ci.
        Lève `LookupError` si `player_id` n'existe pas.
        """
        player = self.get_player(player_id)
        if player is None:
            raise LookupError(f"Compte introuvable : {player_id}")
        others = [a for p in self.list_players() if p.player_id != player_id for a in p.accounts]
        mine_where, mine_params = _filters(None, None, player.accounts)
        others_sql, others_params = _filters(None, None, others)
        keep = f"AND NOT {others_sql.removeprefix('WHERE ')}" if others else ""
        with self._conn:
            deleted = self._conn.execute(
                f"DELETE FROM games {mine_where} {keep}", mine_params + others_params
            ).rowcount
            self._conn.executemany(
                "DELETE FROM sync_state WHERE site = ? AND username = ?",
                [(str(site), name) for site, name in player.accounts],
            )
            self._conn.execute("DELETE FROM players WHERE player_id = ?", (player_id,))
        return int(deleted)

    # --- État de synchronisation ------------------------------------------------------

    def get_sync_state(self, site: Site, username: str) -> SyncState | None:
        """État de synchronisation de `username` sur `site`, ou `None` s'il n'y en a pas."""
        row = self._conn.execute(
            "SELECT site, username, last_game_date, synced_at FROM sync_state "
            "WHERE site = ? AND username = ?",
            (str(site), username),
        ).fetchone()
        if row is None:
            return None
        return SyncState(
            site=Site(row[0]),
            username=row[1],
            last_game_date=_from_text(row[2]) if row[2] else None,
            synced_at=_from_text(row[3]),
        )

    def set_sync_state(self, state: SyncState) -> None:
        """Enregistre (ou remplace) l'état de synchronisation."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO sync_state (site, username, last_game_date, synced_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (site, username) DO UPDATE SET
                    username = excluded.username,
                    last_game_date = excluded.last_game_date,
                    synced_at = excluded.synced_at
                """,
                (
                    str(state.site),
                    state.username,
                    _to_text(state.last_game_date) if state.last_game_date else None,
                    _to_text(state.synced_at),
                ),
            )

    def list_sync_states(self) -> list[SyncState]:
        """Tous les comptes déjà synchronisés, par site puis par pseudo."""
        rows = self._conn.execute(
            "SELECT site, username FROM sync_state ORDER BY site, username"
        ).fetchall()
        states = (self.get_sync_state(Site(site), username) for site, username in rows)
        return [s for s in states if s is not None]


def _statements(script: str) -> Iterator[str]:
    """Instructions d'un script SQL, une par une (`executescript` validerait la transaction)."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""
    assert not statement.strip(), "instruction SQL inachevée dans une migration"


def _filters(
    username: str | None,
    site: Site | None,
    accounts: Iterable[tuple[Site, str]] | None = None,
) -> tuple[str, list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    if accounts is not None:
        pairs = list(accounts)
        if not pairs:
            clauses.append("0")
        else:
            clauses.append(
                "(" + " OR ".join("(site = ? AND (white = ? OR black = ?))" for _ in pairs) + ")"
            )
            for account_site, name in pairs:
                params += [str(account_site), name, name]
    if username is not None:
        clauses.append("(white = ? OR black = ?)")
        params += [username, username]
    if site is not None:
        clauses.append("site = ?")
        params.append(str(site))
    return ("WHERE " + " AND ".join(clauses) if clauses else ""), params


def _clean_name(name: str | None) -> str | None:
    """Pseudo sans espaces autour ; `None` s'il est vide."""
    return (name or "").strip() or None


def _counts_to_json(side: SideReport) -> str:
    """Compteurs par catégorie et occasions manquées, dans un même objet JSON."""
    data = {str(category): n for category, n in side.counts.items()}
    data.update({str(kind): n for kind, n in side.missed.items()})
    return json.dumps(data, sort_keys=True)


def _side_from_json(accuracy: float | None, acpl: int | None, text: str) -> SideReport:
    counts: dict[MoveCategory, int] = {}
    missed: dict[MissKind, int] = {}
    for name, n in json.loads(text).items():
        if name in MissKind._value2member_map_:
            missed[MissKind(name)] = int(n)
        else:
            counts[MoveCategory(name)] = int(n)
    return SideReport(accuracy, acpl, counts, missed)


_SUMMARY_COLUMNS = (
    "engine, depth, white_accuracy, white_acpl, white_counts, "
    "black_accuracy, black_acpl, black_counts, analysed_at"
)


def _summary_from_row(row: tuple[Any, ...]) -> ReportSummary:
    engine, depth, w_acc, w_acpl, w_counts, b_acc, b_acpl, b_counts, analysed_at = row
    return ReportSummary(
        engine_name=engine,
        depth=depth,
        white=_side_from_json(w_acc, w_acpl, w_counts),
        black=_side_from_json(b_acc, b_acpl, b_counts),
        analysed_at=_from_text(analysed_at),
    )


def _to_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds")


def _from_text(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _meta_from_row(row: tuple[object, ...]) -> GameMeta:
    site, game_id, date, white, black, white_elo, black_elo, tc, result, eco, opening = row
    return GameMeta(
        game_id=str(game_id),
        site=Site(site),
        date=_from_text(str(date)),
        white=str(white),
        black=str(black),
        white_elo=white_elo,  # type: ignore[arg-type]
        black_elo=black_elo,  # type: ignore[arg-type]
        time_control=str(tc),
        result=Result(result),
        eco=eco,  # type: ignore[arg-type]
        opening=opening,  # type: ignore[arg-type]
    )


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : statistiques, liste et export des parties stockées."""
    parser = argparse.ArgumentParser(description="Consulte la base locale des parties.")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="fichier SQLite")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("stats", help="nombre de parties par site et comptes synchronisés")

    for name, help_text in (("list", "liste les parties"), ("export", "exporte en PGN")):
        cmd = commands.add_parser(name, help=help_text)
        if name == "export":
            cmd.add_argument("file", type=Path, help="fichier PGN à écrire")
        cmd.add_argument("--user", help="pseudo (sans tenir compte de la casse)")
        cmd.add_argument("--site", type=Site, choices=list(Site), help="site")
        if name == "list":
            cmd.add_argument("--max", type=int, default=20, help="nombre de parties (20)")

    args = parser.parse_args(argv)
    try:
        db = GameDatabase(args.db)
    except DatabaseError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1

    with db:
        if args.command == "stats":
            print(f"Base : {args.db}")
            for site in Site:
                print(f"{site} : {db.count_games(site=site)} parties")
            for player in db.list_players():
                names = ", ".join(f"{site}/{name}" for site, name in player.accounts)
                print(f"Joueur {player.player_id} : {names}")
            for state in db.list_sync_states():
                last = f"{state.last_game_date:%Y-%m-%d %H:%M}" if state.last_game_date else "—"
                print(
                    f"  {state.site}/{state.username} : dernière partie {last}, "
                    f"synchronisé le {state.synced_at:%Y-%m-%d %H:%M}"
                )
        elif args.command == "list":
            for m in db.list_games(args.user, args.site, limit=args.max):
                print(
                    f"{m.date:%Y-%m-%d %H:%M}  {m.site:<8}  {m.white} ({m.white_elo}) - "
                    f"{m.black} ({m.black_elo})  {m.result}  {m.time_control}  "
                    f"{m.opening or ''}"
                )
        else:
            count = db.export_pgn(args.file, args.user, args.site)
            print(f"{count} parties exportées dans {args.file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
