"""Mise à jour incrémentale de la base à partir des sources de parties.

Principe :

- `since` = date de la dernière partie connue lors de la dernière synchronisation
  **terminée** (`SyncState.last_game_date`). `since` est inclus : la dernière partie
  revient, la base la dédoublonne.
- Les parties sont enregistrées par lots pendant le téléchargement : une
  interruption ne perd pas ce qui a déjà été reçu.
- L'état de synchronisation n'avance qu'en cas de succès. Lichess renvoie les parties
  de la plus récente à la plus ancienne : après une interruption, avancer `since`
  ferait rater les parties plus anciennes jamais reçues.
- Chess.com : la source saute les mois antérieurs à `since`, ce qui revient à
  retélécharger le mois de la dernière partie, le mois en cours et ceux entre les deux.

Test manuel :

    python -m chess_analyzer.storage.sync --lichess <pseudo> --chesscom <pseudo>
"""

import argparse
import os
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

from chess_analyzer.models import Game, Site, SyncReport, SyncState
from chess_analyzer.sources.base import GameSource, SourceError
from chess_analyzer.storage.database import DatabaseError, GameDatabase, default_db_path

# Nombre de parties enregistrées par transaction pendant le téléchargement.
DEFAULT_BATCH_SIZE = 50

ProgressCallback = Callable[[SyncReport], None]
StopCallback = Callable[[], bool]


class SyncCancelled(Exception):
    """La synchronisation a été interrompue à la demande de l'utilisateur."""

    def __init__(self, report: SyncReport) -> None:
        super().__init__(f"Synchronisation de {report.username} sur {report.site} interrompue")
        self.report = report


class Synchronizer:
    """Met à jour la base locale à partir d'une source par site."""

    def __init__(
        self,
        db: GameDatabase,
        sources: Iterable[GameSource],
        batch_size: int = DEFAULT_BATCH_SIZE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Crée le synchroniseur.

        `clock` donne l'heure courante (remplaçable dans les tests).
        """
        if batch_size < 1:
            raise ValueError("batch_size doit être au moins 1")
        self._db = db
        self._sources = {source.site: source for source in sources}
        self._batch_size = batch_size
        self._clock = clock

    def sync(
        self,
        site: Site,
        username: str,
        *,
        full: bool = False,
        on_progress: ProgressCallback | None = None,
        should_stop: StopCallback | None = None,
    ) -> SyncReport:
        """Synchronise un compte et renvoie le bilan.

        `full=True` retélécharge tout l'historique. `on_progress` reçoit un bilan
        partiel après chaque lot. Si `should_stop()` devient vrai, le lot en cours
        est enregistré puis `SyncCancelled` est levée. Les erreurs des sources
        (`SourceError`) sont propagées. Dans ces deux cas, les parties reçues sont
        enregistrées mais l'état de synchronisation n'est pas modifié.
        """
        source = self._sources.get(site)
        if source is None:
            raise ValueError(f"Aucune source configurée pour {site}")

        previous = None if full else self._db.get_sync_state(site, username)
        since = previous.last_game_date if previous else None
        last_date = since
        fetched = added = 0
        batch: list[Game] = []

        def flush() -> None:
            nonlocal added
            added += self._db.add_games(batch)
            batch.clear()

        def report(completed: bool = False) -> SyncReport:
            return SyncReport(site, username, fetched, added, completed=completed)

        stopped = False
        try:
            for game in source.fetch_games(username, since):
                batch.append(game)
                fetched += 1
                if last_date is None or game.meta.date > last_date:
                    last_date = game.meta.date
                if len(batch) >= self._batch_size:
                    flush()
                    if on_progress:
                        on_progress(report())
                if should_stop and should_stop():
                    stopped = True
                    break
        except BaseException:
            # Erreur réseau, Ctrl+C… : on garde les parties déjà reçues.
            flush()
            raise
        flush()
        if stopped:
            raise SyncCancelled(report())

        self._db.set_sync_state(
            SyncState(site, username, last_game_date=last_date, synced_at=self._clock())
        )
        final = report(completed=True)
        if on_progress:
            on_progress(final)
        return final

    def sync_all(
        self,
        accounts: Iterable[tuple[Site, str]],
        *,
        full: bool = False,
        on_progress: ProgressCallback | None = None,
        should_stop: StopCallback | None = None,
    ) -> list[SyncReport]:
        """Synchronise plusieurs comptes ; une erreur sur l'un n'arrête pas les autres.

        Le bilan d'un compte en échec porte le message d'erreur dans `error`.
        Une interruption (`SyncCancelled`) arrête tout et est propagée.
        """
        reports: list[SyncReport] = []
        for site, username in accounts:
            try:
                reports.append(
                    self.sync(
                        site,
                        username,
                        full=full,
                        on_progress=on_progress,
                        should_stop=should_stop,
                    )
                )
            except SourceError as exc:
                reports.append(SyncReport(site, username, error=str(exc)))
        return reports


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : synchronise les comptes donnés et affiche le bilan."""
    # Import ici : les sources réelles (berserk, httpx) ne servent qu'au CLI.
    from chess_analyzer.sources.chesscom import ChessComSource
    from chess_analyzer.sources.lichess import LichessSource

    parser = argparse.ArgumentParser(description="Met à jour la base locale des parties.")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="fichier SQLite")
    parser.add_argument("--lichess", metavar="PSEUDO", action="append", default=[])
    parser.add_argument("--chesscom", metavar="PSEUDO", action="append", default=[])
    parser.add_argument("--full", action="store_true", help="retélécharger tout l'historique")
    args = parser.parse_args(argv)

    accounts = [(Site.LICHESS, u) for u in args.lichess]
    accounts += [(Site.CHESSCOM, u) for u in args.chesscom]
    if not accounts:
        parser.error("indiquer au moins un compte avec --lichess ou --chesscom")

    def show_progress(r: SyncReport) -> None:
        if not r.completed:
            print(f"  {r.site}/{r.username} : {r.fetched} reçues…", file=sys.stderr)

    try:
        db = GameDatabase(args.db)
    except DatabaseError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1

    chesscom = ChessComSource()
    sources = [LichessSource(token=os.environ.get("LICHESS_TOKEN")), chesscom]
    try:
        with db:
            synchronizer = Synchronizer(db, sources)
            reports = synchronizer.sync_all(accounts, full=args.full, on_progress=show_progress)
    except KeyboardInterrupt:
        print("Interrompu : les parties déjà reçues sont enregistrées.", file=sys.stderr)
        return 130
    finally:
        chesscom.close()

    for r in reports:
        if r.error:
            print(f"{r.site}/{r.username} : ÉCHEC — {r.error}")
        else:
            print(f"{r.site}/{r.username} : {r.added} nouvelles parties ({r.fetched} reçues)")
    return 1 if any(r.error for r in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
