"""API appelée depuis le JavaScript (`pywebview.api.<méthode>()`).

Chaque appel s'exécute dans son propre thread (pywebview) : on ouvre donc une
`GameDatabase` par appel. Une seule synchronisation à la fois ; sa progression est
publiée via `publish("sync", …)`, branché sur `window.state` par `app.py`.

Cette couche ne fait que convertir : la logique est dans `storage/`, `sources/` et
`ui/game_view.py`. Une exception levée ici devient une promesse rejetée en JS ; les
messages sont en français.
"""

import os
import threading
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from chess_analyzer.analysis.game_analyzer import AnalysisCancelled, read_pgn
from chess_analyzer.models import Site, SyncReport
from chess_analyzer.sources.base import GameSource
from chess_analyzer.storage.database import GameDatabase
from chess_analyzer.storage.sync import SyncCancelled, Synchronizer
from chess_analyzer.ui.analysis_service import AnalysisService
from chess_analyzer.ui.game_view import analysis_view, game_view
from chess_analyzer.ui.serialize import (
    meta_to_dict,
    summary_to_dict,
    sync_report_to_dict,
    sync_state_to_dict,
)

Publish = Callable[[str, Any], None]
SourcesFactory = Callable[[], Sequence[GameSource]]


def default_sources() -> list[GameSource]:
    """Sources réelles : Lichess (jeton facultatif dans `LICHESS_TOKEN`) et Chess.com."""
    from chess_analyzer.sources.chesscom import ChessComSource
    from chess_analyzer.sources.lichess import LichessSource

    return [LichessSource(token=os.environ.get("LICHESS_TOKEN")), ChessComSource()]


def _parse_site(site: str) -> Site:
    try:
        return Site(site)
    except ValueError as exc:
        raise ValueError(f"Site inconnu : {site}") from exc


class Api:
    """Méthodes exposées au JavaScript. Les attributs privés (`_…`) ne le sont pas."""

    def __init__(
        self,
        db_path: Path | str,
        sources_factory: SourcesFactory = default_sources,
        publish: Publish | None = None,
        analysis: AnalysisService | None = None,
    ) -> None:
        self._db_path = db_path
        self._analysis = analysis
        self._sources_factory = sources_factory
        self._publish = publish or (lambda key, value: None)
        self._sync_lock = threading.Lock()
        self._cancel = threading.Event()

    def _db(self) -> GameDatabase:
        return GameDatabase(self._db_path)

    # --- Comptes et parties -------------------------------------------------------------

    def get_accounts(self) -> list[dict[str, Any]]:
        """Comptes déjà synchronisés, avec leur nombre de parties en base."""
        with self._db() as db:
            return [
                sync_state_to_dict(s, db.count_games(s.username, s.site))
                for s in db.list_sync_states()
            ]

    def list_games(
        self,
        username: str | None = None,
        site: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Parties de la plus récente à la plus ancienne : `{total, games}`.

        Chaque partie porte son résumé d'analyse (`summary`), ou `None` si elle n'a pas
        encore été analysée.
        """
        site_filter = _parse_site(site) if site else None
        with self._db() as db:
            metas = db.list_games(username, site_filter, limit=limit, offset=offset)
            summaries = db.get_report_summaries(m.key for m in metas)
            total = db.count_games(username, site_filter)
        games = []
        for m in metas:
            summary = summaries.get(m.key)
            games.append(
                meta_to_dict(m) | {"summary": summary_to_dict(summary) if summary else None}
            )
        return {"total": total, "games": games}

    def open_game(self, site: str, game_id: str, username: str | None = None) -> dict[str, Any]:
        """Positions et coups d'une partie, orientée du côté de `username`."""
        with self._db() as db:
            game = db.get_game(_parse_site(site), game_id)
        if game is None:
            raise LookupError(f"Partie introuvable : {site}/{game_id}")
        return game_view(game, username)

    # --- Analyse ------------------------------------------------------------------------

    def analyse_game(self, site: str, game_id: str) -> dict[str, Any] | None:
        """Analyse la partie ouverte (en priorité) ; `None` si une autre a été ouverte depuis."""
        if self._analysis is None:
            raise RuntimeError("Analyse indisponible")
        parsed_site = _parse_site(site)
        with self._db() as db:
            game = db.get_game(parsed_site, game_id)
        if game is None:
            raise LookupError(f"Partie introuvable : {site}/{game_id}")
        chess960 = read_pgn(game.pgn).board().chess960
        try:
            analysis = self._analysis.analyse_now(parsed_site, game_id)
        except AnalysisCancelled:
            return None
        return {"site": site, "game_id": game_id} | analysis_view(analysis, chess960)

    def set_background_paused(self, paused: bool) -> dict[str, Any]:
        """Met en pause ou relance l'analyse d'arrière-plan ; renvoie son état."""
        if self._analysis is None:
            raise RuntimeError("Analyse indisponible")
        self._analysis.set_paused(bool(paused))
        return self._analysis.status()

    def background_status(self) -> dict[str, Any] | None:
        """État de l'analyse d'arrière-plan (`None` si l'analyse est désactivée)."""
        return self._analysis.status() if self._analysis else None

    # --- Synchronisation ----------------------------------------------------------------

    def sync(self, accounts: Iterable[dict[str, str]]) -> dict[str, Any]:
        """Met à jour les comptes `[{site, username}, …]` depuis les sites.

        Publie la progression dans `sync` : `{running, report}` après chaque lot, puis
        `{running: False, …}` à la fin. Renvoie `{cancelled, reports}`.
        """
        targets = [(_parse_site(a["site"]), a["username"].strip()) for a in accounts]
        if any(not username for _, username in targets):
            raise ValueError("Pseudo vide")
        if not self._sync_lock.acquire(blocking=False):
            raise RuntimeError("Une mise à jour est déjà en cours")
        self._cancel.clear()
        sources = self._sources_factory()
        try:
            self._publish("sync", {"running": True, "report": None})

            def progress(report: SyncReport) -> None:
                self._publish("sync", {"running": True, "report": sync_report_to_dict(report)})

            with self._db() as db:
                synchronizer = Synchronizer(db, sources)
                try:
                    reports = synchronizer.sync_all(
                        targets, on_progress=progress, should_stop=self._cancel.is_set
                    )
                    result = {
                        "cancelled": False,
                        "reports": [sync_report_to_dict(r) for r in reports],
                    }
                except SyncCancelled as exc:
                    result = {"cancelled": True, "reports": [sync_report_to_dict(exc.report)]}
            self._publish("sync", {"running": False, **result})
            if self._analysis is not None:
                self._analysis.wake()  # nouvelles parties à analyser en arrière-plan
            return result
        except BaseException:
            self._publish("sync", {"running": False, "cancelled": False, "reports": []})
            raise
        finally:
            for source in sources:
                close = getattr(source, "close", None)
                if close:
                    close()
            self._sync_lock.release()

    def cancel_sync(self) -> None:
        """Demande l'arrêt de la synchronisation en cours (les parties reçues sont gardées)."""
        self._cancel.set()
