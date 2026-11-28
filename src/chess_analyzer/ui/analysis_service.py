"""Service d'analyse : partie ouverte en priorité, autres parties en arrière-plan.

Un **seul thread de travail** possède le pool de moteurs Stockfish (démarré au premier
besoin, ≈ 2 s) et la connexion à la base qu'il utilise :

- `analyse_now(site, game_id)` (partie ouverte) : prioritaire. L'analyse d'arrière-plan
  en cours s'interrompt à la position suivante (≈ 0,3 s) et reprendra plus tard. Une
  nouvelle demande prioritaire annule la précédente (`AnalysisCancelled`) ;
- `analyse_position(fen)` (échiquier d'analyse) : une seule position, à `EXPLORE_DEPTH`,
  après la partie ouverte et avant l'arrière-plan. Une nouvelle position remplace celle
  qui n'a pas encore commencé (`AnalysisCancelled`) ;
- arrière-plan : tant que rien n'est prioritaire et que la pause n'est pas active, le
  service analyse les parties sans résumé, des plus récentes aux plus anciennes, et
  enregistre leur résumé.

Publications (via `publish`, branché sur `window.state`) :
- `background` : `{running, paused, done, total, error}` ;
- `summary` : `{site, game_id, summary}` quand une partie vient d'être analysée ;
- `analysis` : `{site, game_id, done, total}` pendant l'analyse prioritaire.

Python pur, sans pywebview : testé avec de faux moteurs.
"""

import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chess_analyzer.analysis.engine import EngineError, open_engines
from chess_analyzer.analysis.game_analyzer import (
    MULTIPV,
    QUICK_DEPTH,
    AnalysisCancelled,
    GameAnalyzer,
    PositionAnalyser,
)
from chess_analyzer.models import GameAnalysis, PositionAnalysis, Site
from chess_analyzer.storage.database import GameDatabase
from chess_analyzer.ui.serialize import summary_to_dict

Publish = Callable[[str, Any], None]
# Échiquier d'analyse : profondeur d'une position jouée à la main (≈ 0,9 s avec un moteur à
# 1 thread, i7-6700 ; profondeur 14 : 0,3 s, 18 : 1,6 s).
EXPLORE_DEPTH = 16
EnginesFactory = Callable[[], Sequence[PositionAnalyser]]


def default_engines() -> list[PositionAnalyser]:
    """Pool de moteurs Stockfish à 1 thread (taille par défaut)."""
    return list(open_engines().engines)


@dataclass
class _Request:
    """Demande d'analyse prioritaire."""

    site: Site
    game_id: str
    future: Future[GameAnalysis] = field(default_factory=Future)
    cancelled: threading.Event = field(default_factory=threading.Event)


@dataclass
class _PositionRequest:
    """Analyse d'une seule position (échiquier d'analyse)."""

    fen: str
    future: Future[PositionAnalysis] = field(default_factory=Future)


class AnalysisService:
    """Analyse des parties dans un thread dédié (voir la docstring du module)."""

    def __init__(
        self,
        db_path: Path | str,
        engines_factory: EnginesFactory = default_engines,
        publish: Publish | None = None,
        depth: int = QUICK_DEPTH,
    ) -> None:
        self._db_path = db_path
        self._engines_factory = engines_factory
        self._publish = publish or (lambda key, value: None)
        self._depth = depth

        self._cond = threading.Condition()
        self._priority: _Request | None = None
        self._position: _PositionRequest | None = None  # pas encore commencée
        self._paused = False
        self._stopping = False
        self._idle = False  # plus rien à analyser en arrière-plan (jusqu'au prochain `wake`)
        self._background_running = False
        self._error: str | None = None  # moteur introuvable : arrière-plan arrêté
        self._skipped: set[tuple[Site, str]] = set()  # parties illisibles, sautées

        self._thread: threading.Thread | None = None
        self._engines: list[PositionAnalyser] | None = None
        self._db: GameDatabase | None = None  # utilisée uniquement par le thread de travail

    # --- API publique (appelée depuis d'autres threads) ------------------------------

    def start(self) -> None:
        """Démarre le thread de travail (l'arrière-plan commence aussitôt)."""
        with self._cond:
            if self._thread is None and not self._stopping:
                self._thread = threading.Thread(target=self._run, name="analyse", daemon=True)
                self._thread.start()

    def analyse_now(self, site: Site, game_id: str) -> GameAnalysis:
        """Analyse en priorité la partie ouverte et renvoie son analyse détaillée.

        Lève `AnalysisCancelled` si une autre partie est demandée entre-temps,
        `LookupError` si la partie est absente, `EngineError` sans Stockfish.
        """
        request = _Request(site, game_id)
        with self._cond:
            if self._stopping:
                raise AnalysisCancelled("Application en cours de fermeture")
            if self._priority is not None:
                self._priority.cancelled.set()
            self._priority = request
            self._cond.notify_all()
        self.start()
        return request.future.result()

    def analyse_position(self, fen: str) -> PositionAnalysis:
        """Analyse une position de l'échiquier d'analyse (`EXPLORE_DEPTH`, MultiPV 2).

        Lève `AnalysisCancelled` si une autre position est demandée avant que celle-ci ne
        commence, `ValueError` pour une FEN invalide, `EngineError` sans Stockfish.
        """
        request = _PositionRequest(fen)
        with self._cond:
            if self._stopping:
                raise AnalysisCancelled("Application en cours de fermeture")
            if self._position is not None:
                self._position.future.set_exception(AnalysisCancelled("Position remplacée"))
            self._position = request
            self._cond.notify_all()
        self.start()
        return request.future.result()

    def set_paused(self, paused: bool) -> None:
        """Met en pause (ou relance) l'analyse d'arrière-plan."""
        with self._cond:
            self._paused = paused
            self._cond.notify_all()
        self._publish_status()

    def wake(self) -> None:
        """Signale de nouvelles parties (après une synchro) : l'arrière-plan reprend."""
        with self._cond:
            self._idle = False
            self._cond.notify_all()

    def status(self) -> dict[str, Any]:
        """État de l'arrière-plan : `{running, paused, done, total, error}`."""
        with GameDatabase(self._db_path) as db:
            total = db.count_games()
            remaining = db.count_unanalysed()
        with self._cond:
            return {
                "running": self._background_running,
                "paused": self._paused,
                "done": total - remaining,
                "total": total,
                "error": self._error,
            }

    def shutdown(self, timeout: float = 10.0) -> None:
        """Arrête le thread de travail et les moteurs."""
        with self._cond:
            self._stopping = True
            if self._priority is not None:
                self._priority.cancelled.set()
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        else:
            self._close_engines()

    # --- Thread de travail ------------------------------------------------------------

    def _run(self) -> None:
        self._db = GameDatabase(self._db_path)
        try:
            self._publish_status()
            while True:
                with self._cond:
                    while (
                        not self._stopping
                        and self._priority is None
                        and self._position is None
                        and (self._paused or self._idle or self._error)
                    ):
                        self._cond.wait()
                    if self._stopping:
                        break
                    request = self._priority
                    position = None
                    if request is None and self._position is not None:
                        position, self._position = self._position, None
                if request is not None:
                    self._handle_priority(request)
                elif position is not None:
                    self._handle_position(position)
                else:
                    self._background_step()
        finally:
            with self._cond:
                pending = self._priority
                self._priority = None
                position, self._position = self._position, None
            closing = AnalysisCancelled("Application en cours de fermeture")
            if pending is not None and not pending.future.done():
                pending.future.set_exception(closing)
            if position is not None and not position.future.done():
                position.future.set_exception(closing)
            self._close_engines()
            self._db.close()

    def _ensure_engines(self) -> list[PositionAnalyser]:
        if self._engines is None:
            try:
                self._engines = list(self._engines_factory())
            except EngineError as exc:
                with self._cond:
                    self._error = str(exc)
                self._publish_status()
                raise
            with self._cond:
                self._error = None
        return self._engines

    def _close_engines(self) -> None:
        for engine in self._engines or []:
            close = getattr(engine, "close", None)
            if close:
                close()
        self._engines = None

    def _handle_priority(self, request: _Request) -> None:
        assert self._db is not None
        try:
            game = self._db.get_game(request.site, request.game_id)
            if game is None:
                raise LookupError(f"Partie introuvable : {request.site}/{request.game_id}")
            analyzer = GameAnalyzer(self._ensure_engines())

            def progress(done: int, total: int) -> None:
                self._publish(
                    "analysis",
                    {
                        "site": str(request.site),
                        "game_id": request.game_id,
                        "done": done,
                        "total": total,
                    },
                )

            def stop() -> bool:
                return request.cancelled.is_set() or self._stopping

            analysis = analyzer.analyse_game_detailed(
                game, self._depth, on_progress=progress, should_stop=stop
            )
            self._save(request.site, request.game_id, analysis)
            request.future.set_result(analysis)
        except Exception as exc:  # noqa: BLE001 — toute erreur est transmise à `analyse_now`
            request.future.set_exception(exc)
        finally:
            with self._cond:
                if self._priority is request:
                    self._priority = None

    def _handle_position(self, request: _PositionRequest) -> None:
        try:
            engine = self._ensure_engines()[0]
            analysis = engine.analyse(request.fen, depth=EXPLORE_DEPTH, multipv=MULTIPV)
        except Exception as exc:  # noqa: BLE001 — transmise à `analyse_position`
            if isinstance(exc, EngineError):
                self._close_engines()  # moteur planté : relancé au prochain besoin
            request.future.set_exception(exc)
        else:
            request.future.set_result(analysis)

    def _background_step(self) -> None:
        assert self._db is not None
        candidates = [
            m
            for m in self._db.unanalysed_games(limit=len(self._skipped) + 1)
            if m.key not in self._skipped
        ]
        if not candidates:
            with self._cond:
                self._idle = True
                self._background_running = False
            self._publish_status()
            return
        meta = candidates[0]
        game = self._db.get_game(meta.site, meta.game_id)
        if game is None:  # pragma: no cover — supprimée entre-temps
            return
        try:
            engines = self._ensure_engines()
        except EngineError:
            return
        with self._cond:
            self._background_running = True
        self._publish_status()

        def stop() -> bool:
            with self._cond:
                return (
                    self._stopping
                    or self._paused
                    or self._priority is not None
                    or self._position is not None
                )

        try:
            analysis = GameAnalyzer(engines).analyse_game_detailed(
                game, self._depth, should_stop=stop
            )
        except AnalysisCancelled:
            return  # reprise plus tard
        except EngineError:
            self._close_engines()  # moteur planté : on le relancera au prochain besoin
            return
        except ValueError:  # PGN illisible : partie sautée pour cette session
            self._skipped.add(meta.key)
            with self._cond:
                self._background_running = False
            return
        try:
            self._save(meta.site, meta.game_id, analysis)
        except ValueError:  # partie supprimée pendant l'analyse (compte retiré)
            pass
        with self._cond:
            self._background_running = False
        self._publish_status()

    def _save(self, site: Site, game_id: str, analysis: GameAnalysis) -> None:
        assert self._db is not None
        summary = self._db.save_report_summary(site, game_id, analysis.report)
        self._publish(
            "summary", {"site": str(site), "game_id": game_id, "summary": summary_to_dict(summary)}
        )

    def _publish_status(self) -> None:
        self._publish("background", self.status())
