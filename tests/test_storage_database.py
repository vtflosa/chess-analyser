"""Tests de la base SQLite des parties."""

import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import PGN, GameFactory

from chess_analyzer.models import (
    Game,
    GameReport,
    MoveCategory,
    Player,
    Result,
    SideReport,
    Site,
    SyncState,
)
from chess_analyzer.storage.database import (
    SCHEMA_VERSION,
    DatabaseError,
    GameDatabase,
    default_db_path,
    main,
)


def day(n: int, hour: int = 12) -> datetime:
    """Date du `n` novembre 2026 en UTC."""
    return datetime(2026, 11, n, hour, 0, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[GameDatabase]:
    """Base en mémoire, vide."""
    with GameDatabase() as database:
        yield database


@pytest.fixture
def games(make_game: GameFactory) -> list[Game]:
    """Quatre parties sur deux sites, dont une sans vtflosa."""
    return [
        make_game(game_id="l1", date=day(1)),
        make_game(game_id="l2", date=day(3), white="Opponent", black="VTFLOSA"),
        make_game(game_id="c1", date=day(2), site=Site.CHESSCOM, result=Result.DRAW),
        make_game(game_id="x1", date=day(4), white="alice", black="bob"),
    ]


# --- Création et schéma -----------------------------------------------------------------


def test_new_database_has_current_schema(db: GameDatabase) -> None:
    """Une base neuve est créée directement à la dernière version du schéma."""
    assert db.schema_version == SCHEMA_VERSION
    assert db.count_games() == 0


def test_file_database_is_created_with_parents(tmp_path: Path, make_game: GameFactory) -> None:
    """Le dossier parent est créé et la base se rouvre avec ses données."""
    path = tmp_path / "sous" / "dossier" / "games.sqlite"
    with GameDatabase(path) as db:
        assert db.add_game(make_game())
    with GameDatabase(path) as db:
        assert db.count_games() == 1
        assert db.schema_version == SCHEMA_VERSION


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    """Une base créée par une version plus récente du programme est refusée."""
    path = tmp_path / "games.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(DatabaseError, match="mettre le programme à jour"):
        GameDatabase(path)


def test_corrupted_file_is_refused(tmp_path: Path) -> None:
    """Un fichier qui n'est pas une base SQLite donne une `DatabaseError` lisible."""
    path = tmp_path / "games.sqlite"
    path.write_bytes(b"ceci n'est pas une base SQLite" * 100)
    with pytest.raises(DatabaseError, match="illisible"):
        GameDatabase(path)


def test_default_path_follows_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """L'emplacement par défaut respecte `XDG_DATA_HOME`, sinon `~/.local/share`."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert default_db_path() == tmp_path / "chess_analyzer" / "games.sqlite"
    monkeypatch.delenv("XDG_DATA_HOME")
    assert default_db_path() == Path.home() / ".local/share/chess_analyzer/games.sqlite"


# --- Ajout et lecture des parties -------------------------------------------------------


def test_round_trip(db: GameDatabase, make_game: GameFactory) -> None:
    """Une partie relue est identique à la partie écrite."""
    game = make_game(white_elo=None, eco=None, opening=None)
    assert db.add_game(game) is True
    assert db.get_game(Site.LICHESS, "abcd1234") == game


def test_date_round_trip_keeps_milliseconds_and_utc(
    db: GameDatabase, make_game: GameFactory
) -> None:
    """Les millisecondes sont conservées et un autre fuseau est ramené à UTC."""
    paris = timezone(timedelta(hours=1))
    when = datetime(2026, 11, 17, 23, 5, 31, 49000, tzinfo=paris)
    db.add_game(make_game(date=when))
    stored = db.get_game(Site.LICHESS, "abcd1234")
    assert stored is not None
    assert stored.meta.date == when
    assert stored.meta.date.utcoffset() == timedelta(0)


def test_missing_game(db: GameDatabase) -> None:
    """Une partie absente donne `None`."""
    assert db.get_game(Site.LICHESS, "absente") is None


def test_same_id_on_two_sites(db: GameDatabase, make_game: GameFactory) -> None:
    """Le même identifiant sur deux sites donne deux parties distinctes."""
    assert db.add_game(make_game())
    assert db.add_game(make_game(site=Site.CHESSCOM))
    assert db.count_games() == 2


def test_existing_game_is_updated(db: GameDatabase, make_game: GameFactory) -> None:
    """Réajouter une partie la met à jour (ex. évaluations ajoutées) sans doublon."""
    db.add_game(make_game())
    with_evals = PGN.replace("1. e4", "1. e4 { [%eval 0.3] }")
    assert db.add_game(make_game(pgn=with_evals)) is False
    assert db.count_games() == 1
    stored = db.get_game(Site.LICHESS, "abcd1234")
    assert stored is not None
    assert "[%eval 0.3]" in stored.pgn


def test_add_games_counts_new_ones(db: GameDatabase, games: list[Game]) -> None:
    """`add_games` renvoie le nombre de parties nouvelles."""
    assert db.add_games(games) == 4
    assert db.add_games(games[:2]) == 0
    assert db.count_games() == 4


def test_add_games_is_atomic(db: GameDatabase, games: list[Game]) -> None:
    """Si l'itérateur échoue en route, aucune partie du lot n'est gardée."""

    def broken() -> Iterator[Game]:
        yield games[0]
        raise RuntimeError("coupure réseau")

    with pytest.raises(RuntimeError):
        db.add_games(broken())
    assert db.count_games() == 0


# --- Requêtes ---------------------------------------------------------------------------


def test_list_games_newest_first(db: GameDatabase, games: list[Game]) -> None:
    """Les parties sont listées de la plus récente à la plus ancienne."""
    db.add_games(games)
    assert [m.game_id for m in db.list_games()] == ["x1", "l2", "c1", "l1"]


def test_list_games_filters(db: GameDatabase, games: list[Game]) -> None:
    """Filtres par pseudo (sans casse, les deux couleurs) et par site."""
    db.add_games(games)
    assert [m.game_id for m in db.list_games("vtflosa")] == ["l2", "c1", "l1"]
    assert [m.game_id for m in db.list_games("Vtflosa", Site.LICHESS)] == ["l2", "l1"]
    assert [m.game_id for m in db.list_games(site=Site.CHESSCOM)] == ["c1"]
    assert db.list_games("personne") == []


def test_list_games_pagination(db: GameDatabase, games: list[Game]) -> None:
    """`limit` et `offset` découpent la liste."""
    db.add_games(games)
    assert [m.game_id for m in db.list_games(limit=2)] == ["x1", "l2"]
    assert [m.game_id for m in db.list_games(limit=2, offset=2)] == ["c1", "l1"]


def test_count_games(db: GameDatabase, games: list[Game]) -> None:
    """`count_games` applique les mêmes filtres que `list_games`."""
    db.add_games(games)
    assert db.count_games() == 4
    assert db.count_games("vtflosa") == 3
    assert db.count_games("vtflosa", Site.CHESSCOM) == 1


def test_latest_game_date(db: GameDatabase, games: list[Game]) -> None:
    """Date de la dernière partie d'un compte sur un site, `None` s'il n'y en a pas."""
    db.add_games(games)
    assert db.latest_game_date(Site.LICHESS, "vtflosa") == day(3)
    assert db.latest_game_date(Site.CHESSCOM, "VTFLOSA") == day(2)
    assert db.latest_game_date(Site.CHESSCOM, "alice") is None


def test_export_pgn(db: GameDatabase, games: list[Game], tmp_path: Path) -> None:
    """L'export écrit les PGN filtrés, du plus ancien au plus récent."""
    db.add_games(
        [
            games[0],
            Game(meta=games[1].meta, pgn=PGN.replace("Test", "Deuxième")),
            games[3],
        ]
    )
    out = tmp_path / "export.pgn"
    assert db.export_pgn(out, username="vtflosa") == 2
    text = out.read_text(encoding="utf-8")
    assert text.count("[Event ") == 2
    assert text.index('"Test"') < text.index('"Deuxième"')


# --- État de synchronisation ------------------------------------------------------------


def test_sync_state_round_trip(db: GameDatabase) -> None:
    """L'état de synchronisation est relu à l'identique, pseudo sans casse."""
    state = SyncState(Site.LICHESS, "Pionnier", last_game_date=day(1), synced_at=day(2))
    db.set_sync_state(state)
    assert db.get_sync_state(Site.LICHESS, "pionnier") == state
    assert db.get_sync_state(Site.CHESSCOM, "pionnier") is None


def test_sync_state_is_replaced(db: GameDatabase) -> None:
    """Un nouvel état remplace l'ancien pour le même compte."""
    db.set_sync_state(SyncState(Site.LICHESS, "pionnier", None, synced_at=day(1)))
    db.set_sync_state(SyncState(Site.LICHESS, "Pionnier", day(3), synced_at=day(4)))
    states = db.list_sync_states()
    assert states == [SyncState(Site.LICHESS, "Pionnier", day(3), synced_at=day(4))]


def test_list_sync_states(db: GameDatabase) -> None:
    """Tous les comptes synchronisés, par site puis par pseudo."""
    db.set_sync_state(SyncState(Site.LICHESS, "b", None, synced_at=day(1)))
    db.set_sync_state(SyncState(Site.CHESSCOM, "a", None, synced_at=day(1)))
    db.set_sync_state(SyncState(Site.LICHESS, "a", None, synced_at=day(1)))
    assert [(s.site, s.username) for s in db.list_sync_states()] == [
        (Site.CHESSCOM, "a"),
        (Site.LICHESS, "a"),
        (Site.LICHESS, "b"),
    ]


def test_sync_state_requires_timezone() -> None:
    """`SyncState` refuse les dates sans fuseau, comme `GameMeta`."""
    with pytest.raises(ValueError, match="synced_at"):
        SyncState(Site.LICHESS, "a", None, synced_at=datetime(2026, 11, 1))


# --- CLI --------------------------------------------------------------------------------


def test_cli(tmp_path: Path, games: list[Game], capsys: pytest.CaptureFixture[str]) -> None:
    """`stats`, `list` et `export` fonctionnent sur une base fichier."""
    path = tmp_path / "games.sqlite"
    with GameDatabase(path) as db:
        db.add_games(games)
        db.set_sync_state(SyncState(Site.LICHESS, "vtflosa", day(3), synced_at=day(5)))

    assert main(["--db", str(path), "stats"]) == 0
    out = capsys.readouterr().out
    assert "lichess : 3 parties" in out
    assert "lichess/vtflosa" in out

    assert main(["--db", str(path), "list", "--user", "vtflosa", "--max", "2"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2

    pgn = tmp_path / "out.pgn"
    assert main(["--db", str(path), "export", str(pgn), "--site", "chesscom"]) == 0
    assert "1 parties exportées" in capsys.readouterr().out


def test_cli_unreadable_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Le CLI renvoie 1 avec un message si la base est illisible."""
    path = tmp_path / "games.sqlite"
    path.write_bytes(b"x" * 1000)
    assert main(["--db", str(path), "stats"]) == 1
    assert "illisible" in capsys.readouterr().err


# --- Résumés d'analyse ------------------------------------------------------------------


def make_report() -> GameReport:
    return GameReport(
        moves=(),
        white=SideReport(87.5, 32, {MoveCategory.BEST: 20, MoveCategory.BLUNDER: 1}),
        black=SideReport(None, None, {}),
        engine_name="Stockfish 19",
        depth=14,
    )


def test_report_summary_round_trip(db: GameDatabase, make_game: GameFactory) -> None:
    """Le résumé est relu à l'identique (compteurs, précision absente comprise)."""
    db.add_game(make_game())
    when = day(5)
    saved = db.save_report_summary(Site.LICHESS, "abcd1234", make_report(), analysed_at=when)
    loaded = db.get_report_summary(Site.LICHESS, "abcd1234")
    assert loaded == saved
    assert loaded is not None
    assert loaded.white.count(MoveCategory.BLUNDER) == 1
    assert loaded.black.accuracy is None
    assert (loaded.engine_name, loaded.depth, loaded.analysed_at) == ("Stockfish 19", 14, when)


def test_report_summary_is_replaced(db: GameDatabase, make_game: GameFactory) -> None:
    """Une nouvelle analyse remplace le résumé précédent."""
    db.add_game(make_game())
    db.save_report_summary(Site.LICHESS, "abcd1234", make_report(), analysed_at=day(1))
    db.save_report_summary(Site.LICHESS, "abcd1234", make_report(), analysed_at=day(2))
    summary = db.get_report_summary(Site.LICHESS, "abcd1234")
    assert summary is not None and summary.analysed_at == day(2)


def test_report_summary_requires_stored_game(db: GameDatabase) -> None:
    """Pas de résumé pour une partie absente de la base."""
    assert db.get_report_summary(Site.LICHESS, "absente") is None
    with pytest.raises(ValueError, match="absente"):
        db.save_report_summary(Site.LICHESS, "absente", make_report())


def test_report_deleted_with_game(db: GameDatabase, make_game: GameFactory) -> None:
    """Supprimer une partie supprime son résumé (clé étrangère en cascade)."""
    db.add_game(make_game())
    db.save_report_summary(Site.LICHESS, "abcd1234", make_report())
    with db._conn:
        db._conn.execute("DELETE FROM games")
    assert db._conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 0


def test_migration_from_version_1_keeps_games(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, games: list[Game]
) -> None:
    """Une base créée en version 1 passe à la dernière version sans perdre ses parties."""
    from chess_analyzer.storage import database

    path = tmp_path / "games.sqlite"
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:1])
    monkeypatch.setattr(database, "SCHEMA_VERSION", 1)
    with GameDatabase(path) as old:
        old.add_games(games)
        assert old.schema_version == 1
    monkeypatch.undo()

    with GameDatabase(path) as db:
        assert db.schema_version == SCHEMA_VERSION
        assert db.count_games() == len(games)
        db.save_report_summary(Site.LICHESS, "l1", make_report())
        assert db.get_report_summary(Site.LICHESS, "l1") is not None


def test_migration_to_players_groups_same_username(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version 2 → 3 : chaque compte synchronisé devient un joueur ; le même pseudo sur
    les deux sites (sans casse) donne un seul joueur."""
    from chess_analyzer.storage import database

    path = tmp_path / "games.sqlite"
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:2])
    monkeypatch.setattr(database, "SCHEMA_VERSION", 2)
    with GameDatabase(path) as old:
        for site, name in [
            (Site.LICHESS, "Pionnier"),
            (Site.CHESSCOM, "pionnier"),
            (Site.CHESSCOM, "autre"),
            (Site.LICHESS, "solo"),
        ]:
            old.set_sync_state(SyncState(site, name, None, day(1)))
    monkeypatch.undo()

    with GameDatabase(path) as db:
        assert db.schema_version == SCHEMA_VERSION
        players = {(p.lichess, p.chesscom) for p in db.list_players()}
        assert players == {("Pionnier", "pionnier"), (None, "autre"), ("solo", None)}


def test_backup_before_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, games: list[Game]
) -> None:
    """Avant de migrer une base existante, une copie est faite (pour revenir à la version
    précédente du programme) ; seule la dernière est gardée ; rien pour une base neuve."""
    from chess_analyzer.storage import database

    path = tmp_path / "games.sqlite"
    with GameDatabase(path):
        pass
    assert list(tmp_path.glob("*.bak")) == []  # base neuve : rien à sauvegarder
    path.unlink()
    (tmp_path / "games.sqlite.v1.bak").write_text("ancienne copie")
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:3])
    monkeypatch.setattr(database, "SCHEMA_VERSION", 3)
    with GameDatabase(path) as old:
        old.add_games(games)
    monkeypatch.undo()

    with GameDatabase(path) as db:
        assert db.schema_version == SCHEMA_VERSION
    assert [p.name for p in tmp_path.glob("*.bak")] == ["games.sqlite.v3.bak"]
    copy = sqlite3.connect(
        tmp_path / "games.sqlite.v3.bak"
    )  # copie en version 3, parties comprises
    try:
        assert copy.execute("PRAGMA user_version").fetchone()[0] == 3
        assert copy.execute("SELECT COUNT(*) FROM games").fetchone()[0] == len(games)
    finally:
        copy.close()


def test_migration_4_requeues_old_summaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, games: list[Game]
) -> None:
    """Version 3 → 4 : les résumés déjà en base passent en version 1 des règles de classement.

    Ils restent lisibles, mais retournent dans la file d'analyse, après les parties jamais
    analysées ; un résumé enregistré ensuite porte la version actuelle.
    """
    from chess_analyzer.analysis.classify import CLASSIFICATION_VERSION
    from chess_analyzer.storage import database

    path = tmp_path / "games.sqlite"
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:3])
    monkeypatch.setattr(database, "SCHEMA_VERSION", 3)
    with GameDatabase(path) as old:
        old.add_games(games)
        old._conn.execute(
            "INSERT INTO reports (site, game_id, engine, depth, white_accuracy, white_acpl, "
            "white_counts, black_accuracy, black_acpl, black_counts, analysed_at) "
            "VALUES ('lichess', 'l2', 'sf', 14, 80.0, 30, '{}', 70.0, 40, '{}', "
            "'2026-11-01T00:00:00.000+00:00')"
        )
        old._conn.commit()
    monkeypatch.undo()

    with GameDatabase(path) as db:
        assert db.schema_version == SCHEMA_VERSION
        assert db.get_report_summary(Site.LICHESS, "l2") is not None  # toujours affiché
        version = db._conn.execute("SELECT version FROM reports").fetchone()[0]
        assert version == 1 < CLASSIFICATION_VERSION
        assert db.count_unanalysed() == 4
        # Jamais analysées d'abord (plus récentes en tête), puis l'ancien résumé.
        assert [m.game_id for m in db.unanalysed_games()] == ["x1", "c1", "l1", "l2"]
        db.save_report_summary(Site.LICHESS, "l2", make_report())
        assert db._conn.execute("SELECT version FROM reports").fetchone()[0] == (
            CLASSIFICATION_VERSION
        )
        assert db.count_unanalysed() == 3


# --- Joueurs ----------------------------------------------------------------------------


def test_save_player_creates_and_updates(db: GameDatabase) -> None:
    """Un joueur a un pseudo Lichess et/ou Chess.com, éventuellement différents."""
    flo = db.save_player("vtflosa", "  flo_cc ")
    assert flo == Player(flo.player_id, "vtflosa", "flo_cc")
    solo = db.save_player("", "alice")
    assert solo.lichess is None
    assert db.list_players() == [flo, solo]

    renamed = db.save_player(None, "flo_cc", player_id=flo.player_id)
    assert renamed == Player(flo.player_id, None, "flo_cc")
    assert db.get_player(flo.player_id) == renamed
    assert db.get_player(999) is None


def test_save_player_rejects_invalid(db: GameDatabase) -> None:
    """Aucun pseudo, pseudo déjà pris par un autre joueur (sans casse), joueur inconnu."""
    flo = db.save_player("vtflosa", None)
    with pytest.raises(ValueError, match="au moins un pseudo"):
        db.save_player(" ", None)
    with pytest.raises(ValueError, match="Lichess « VTFLOSA » est déjà"):
        db.save_player("VTFLOSA", "autre")
    with pytest.raises(LookupError):
        db.save_player("x", None, player_id=999)
    # garder son propre pseudo n'est pas un conflit
    assert db.save_player("vtflosa", "cc", player_id=flo.player_id).chesscom == "cc"


def test_list_games_by_accounts(db: GameDatabase, make_game: GameFactory) -> None:
    """Les parties d'un joueur : celles de chacun de ses comptes, sur son propre site."""
    db.add_games(
        [
            make_game(game_id="l1", date=day(1), white="flo_li", black="a"),
            make_game(game_id="c1", site=Site.CHESSCOM, date=day(2), white="b", black="FLO_CC"),
            # même pseudo, mais sur l'autre site : un autre joueur
            make_game(game_id="c2", site=Site.CHESSCOM, date=day(3), white="flo_li", black="c"),
            make_game(game_id="x1", date=day(4), white="alice", black="bob"),
        ]
    )
    player = db.save_player("flo_li", "flo_cc")
    assert [m.game_id for m in db.list_games(accounts=player.accounts)] == ["c1", "l1"]
    assert db.count_games(accounts=player.accounts) == 2
    assert db.list_games(accounts=[]) == []
    assert db.count_games(accounts=[(Site.LICHESS, "alice")]) == 1


def test_delete_player_cleans_database(db: GameDatabase, make_game: GameFactory) -> None:
    """Retirer un compte supprime ses parties, leurs résumés et l'état de synchro ;
    une partie contre un autre compte enregistré est gardée."""
    db.add_games(
        [
            make_game(game_id="l1", date=day(1), white="flo_li", black="a"),
            make_game(game_id="c1", site=Site.CHESSCOM, date=day(2), white="b", black="flo_cc"),
            make_game(game_id="l2", date=day(3), white="flo_li", black="alice"),  # gardée
            make_game(game_id="x1", date=day(4), white="alice", black="bob"),
        ]
    )
    flo = db.save_player("flo_li", "flo_cc")
    alice = db.save_player("alice", None)
    db.save_report_summary(Site.LICHESS, "l1", make_report())
    for site, name in flo.accounts:
        db.set_sync_state(SyncState(site, name, day(3), day(5)))

    assert db.delete_player(flo.player_id) == 2
    assert [m.game_id for m in db.list_games()] == ["x1", "l2"]
    assert db.get_report_summary(Site.LICHESS, "l1") is None
    assert db.list_sync_states() == []
    assert db.list_players() == [alice]
    with pytest.raises(LookupError, match="introuvable"):
        db.delete_player(flo.player_id)

    # dernier compte : toutes ses parties partent
    assert db.delete_player(alice.player_id) == 2
    assert db.count_games() == 0


# --- Résumés en lot, parties non analysées, occasions manquées --------------------------


def test_missed_counts_round_trip(db: GameDatabase, make_game: GameFactory) -> None:
    """Les occasions manquées survivent à l'aller-retour (même JSON que les compteurs)."""
    from chess_analyzer.models import MissKind

    db.add_game(make_game())
    report = make_report()
    white = SideReport(80.0, 40, {MoveCategory.BLUNDER: 1}, {MissKind.CAPTURE: 2})
    report = GameReport((), white, report.black, "Stockfish 19", 14)
    db.save_report_summary(Site.LICHESS, "abcd1234", report)
    loaded = db.get_report_summary(Site.LICHESS, "abcd1234")
    assert loaded is not None
    assert loaded.white.count_missed(MissKind.CAPTURE) == 2
    assert loaded.white.count(MoveCategory.BLUNDER) == 1
    assert MissKind.CAPTURE not in loaded.white.counts


def test_get_report_summaries(db: GameDatabase, games: list[Game]) -> None:
    """Lecture en un lot : seules les parties analysées sont renvoyées."""
    db.add_games(games)
    db.save_report_summary(Site.LICHESS, "l1", make_report())
    db.save_report_summary(Site.CHESSCOM, "c1", make_report())
    keys = [(g.meta.site, g.meta.game_id) for g in games] + [(Site.LICHESS, "absente")]
    found = db.get_report_summaries(keys)
    assert set(found) == {(Site.LICHESS, "l1"), (Site.CHESSCOM, "c1")}
    assert db.get_report_summaries([]) == {}


def test_get_report_summaries_many_keys(db: GameDatabase, make_game: GameFactory) -> None:
    """Plus de 200 clés : la requête est découpée (limite de paramètres SQLite)."""
    db.add_games(make_game(game_id=f"g{i}", date=day(1 + i % 20)) for i in range(450))
    for i in range(0, 450, 3):
        db.save_report_summary(Site.LICHESS, f"g{i}", make_report())
    found = db.get_report_summaries((Site.LICHESS, f"g{i}") for i in range(450))
    assert len(found) == 150


def test_unanalysed_games(db: GameDatabase, games: list[Game]) -> None:
    """Parties sans résumé, les plus récentes d'abord ; le nombre suit les analyses."""
    db.add_games(games)
    assert db.count_unanalysed() == 4
    assert [m.game_id for m in db.unanalysed_games()] == ["x1", "l2", "c1", "l1"]
    db.save_report_summary(Site.LICHESS, "l2", make_report())
    assert [m.game_id for m in db.unanalysed_games(limit=2)] == ["x1", "c1"]
    assert db.count_unanalysed() == 3


def test_opening_a_new_database_waits_for_the_journal(tmp_path: Path) -> None:
    """Premier lancement : plusieurs threads ouvrent la base toute neuve. Passer au journal WAL
    pendant qu'un autre l'utilise échouait aussitôt (« database is locked »)."""
    path = tmp_path / "games.sqlite"
    other = sqlite3.connect(path, check_same_thread=False)
    other.execute("CREATE TABLE t (x)")
    other.execute("BEGIN IMMEDIATE")  # écriture réservée : SQLite n'attend pas, il échoue
    timer = threading.Timer(0.3, other.rollback)
    timer.start()
    try:
        with GameDatabase(path) as db:
            assert db.schema_version == SCHEMA_VERSION
    finally:
        timer.join()
        other.close()


def test_recent_games(db: GameDatabase, make_game: GameFactory) -> None:
    """La dernière partie du compte, et celles ajoutées depuis, au plus `limit`."""
    from datetime import timedelta

    mine = [(Site.LICHESS, "VTFLOSA")]
    start = datetime.now(UTC) + timedelta(hours=1)
    assert db.recent_games(mine, start, 3) == []
    for n in range(1, 6):
        db.add_game(
            make_game(game_id=f"g{n}", date=datetime(2026, 11, n, tzinfo=UTC), white="vtflosa")
        )
    other = make_game(
        game_id="autre", date=datetime(2026, 11, 20, tzinfo=UTC), white="x", black="y"
    )
    db.add_game(other)

    def ids(since: datetime, limit: int = 3) -> list[str]:
        return [m.game_id for m in db.recent_games(mine, since, limit)]

    assert ids(start) == ["g5"]  # rien de nouveau : la dernière seulement
    assert ids(start - timedelta(hours=2)) == ["g5", "g4", "g3"]
    db._conn.execute(
        "UPDATE games SET added_at = ? WHERE game_id = 'g2'",
        ((start + timedelta(hours=1)).isoformat(timespec="milliseconds"),),
    )
    assert ids(start) == ["g5", "g2"]  # partie ancienne tout juste reçue (correspondance)
    assert db.recent_games([], start, 3) == []
