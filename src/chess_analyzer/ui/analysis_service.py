"""Service d'analyse : partie ouverte en priorité, autres parties en arrière-plan.

Un **seul thread de travail** possède le pool de moteurs Stockfish (démarré au premier
besoin, ≈ 2 s) et la connexion à la base qu'il utilise :

- `analyse_now(site, game_id)` (partie ouverte) : prioritaire. Une analyse gardée en base est
  relue tout de suite, dans le thread appelant, sans moteur. Sinon, l'analyse d'arrière-plan
  en cours s'interrompt à la position suivante (≈ 0,3 s) et reprendra plus tard, sauf si c'est
  la partie demandée : elle se termine au lieu de repartir de zéro. Une
  nouvelle demande prioritaire annule la précédente (`AnalysisCancelled`), qu'elle ait
  commencé ou non ;
- `set_live_busy(True)` : l'analyse en direct de la position affichée (`analysis/live.py`,
  son propre moteur) occupe les cœurs ; l'arrière-plan s'interrompt et attend qu'elle finisse ;
- arrière-plan : tant que rien n'est prioritaire et que la pause n'est pas active, le
  service analyse d'abord les parties préférées (`prefer` : dernières parties préparées à
  l'avance) dont l'analyse n'est pas gardée, puis les parties sans résumé, des plus récentes
  aux plus anciennes, et enregistre leur résumé et leurs positions. Une partie au résumé périmé (anciennes règles de
  classement) dont les positions sont gardées est reclassée sans moteur ;
- sans travail pendant `ENGINE_IDLE_S`, les moteurs sont arrêtés (≈ 80 Mo chacun) et relancés
  au prochain besoin (≈ 0,5 s).

Publications (via `publish`, branché sur `window.state`) :
- `background` : `{running, paused, done, total, error}` ;
- `summary` : `{site, game_id, summary}` quand une partie vient d'être analysée ;
- `analysis` : `{site, game_id, done, total}` pendant l'analyse prioritaire.

Python pur, sans pywebview : testé avec de faux moteurs.
"""

import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chess_analyzer.analysis.engine import EngineError, open_engines
from chess_analyzer.analysis.game_analyzer import (
    QUICK_DEPTH,
    AnalysisCancelled,
    GameAnalyzer,
    PositionAnalyser,
    analysis_format,
    build_analysis,
)
from chess_analyzer.models import Game, GameAnalysis, GameMeta, Site
from chess_analyzer.storage.database import DatabaseError, GameDatabase
from chess_analyzer.ui.serialize import summary_to_dict

Publish = Callable[[str, Any], None]
GameKey = tuple[Site, str]
# Plantages du moteur sur une même partie (arrière-plan) avant de la sauter pour la session.
MAX_CRASHES = 2
# Moteurs arrêtés après cette durée sans analyse (secondes).
ENGINE_IDLE_S = 300.0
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
    started: bool = False  # prise en charge par le thread de travail

    @property
    def key(self) -> GameKey:
        return self.site, self.game_id


def _progress_dict(key: GameKey, done: int, total: int) -> dict[str, Any]:
    site, game_id = key
    return {"site": str(site), "game_id": game_id, "done": done, "total": total}


class _LatestPublisher:
    """Publie la dernière valeur reçue, depuis un thread à part.

    Publier attend la réponse de la page. Fait par les threads de l'analyse, sous le verrou de
    la progression, un affichage lent faisait attendre les moteurs. Mesuré (meilleur de 14
    essais alternés, partie de 70 demi-coups) : page à 56 ms, 5,3 → 3,75 s ; page rapide
    (15 ms ou moins), écart dans le bruit. Les valeurs intermédiaires sont sautées, pas la
    dernière.
    """

    def __init__(self, publish: Callable[[Any], None]) -> None:
        self._publish = publish
        self._cond = threading.Condition()
        self._value: Any = None
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="progression", daemon=True)
        self._thread.start()

    def put(self, value: Any) -> None:
        """Nouvelle valeur (ne bloque pas)."""
        with self._cond:
            self._value = value
            self._cond.notify()

    def close(self, timeout: float = 1.0) -> None:
        """Publie la dernière valeur en attente et arrête le thread."""
        with self._cond:
            self._closed = True
            self._cond.notify()
        self._thread.join(timeout)

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._value is None and not self._closed:
                    self._cond.wait()
                value, self._value = self._value, None
            if value is None:
                return
            self._publish(value)


class AnalysisService:
    """Analyse des parties dans un thread dédié (voir la docstring du module)."""

    def __init__(
        self,
        db_path: Path | str,
        engines_factory: EnginesFactory = default_engines,
        publish: Publish | None = None,
        depth: int = QUICK_DEPTH,
        idle_s: float = ENGINE_IDLE_S,
    ) -> None:
        self._db_path = db_path
        self._engines_factory = engines_factory
        self._publish = publish or (lambda key, value: None)
        self._depth = depth
        self._format = analysis_format(depth)
        self._idle_s = idle_s
        self._on_stored: Callable[[GameKey], None] = lambda key: None

        self._cond = threading.Condition()
        self._priority: _Request | None = None
        self._live_busy = False  # analyse en direct en cours : l'arrière-plan attend
        self._paused = False
        self._stopping = False
        self._idle = False  # plus rien à analyser en arrière-plan (jusqu'au prochain `wake`)
        self._background_running = False
        self._error: str | None = None  # moteur introuvable : arrière-plan arrêté
        self._skipped: set[GameKey] = set()  # parties illisibles, sautées
        self._crashes: dict[GameKey, int] = {}  # plantages du moteur par partie
        self._preferred: list[GameKey] = []  # parties dont l'analyse doit être gardée
        # Déjà calculées pour `prefer` : une fois par session, sinon une analyse élaguée du
        # cache aussitôt écrite serait refaite sans fin.
        self._tried: set[GameKey] = set()
        self._wakes = 0  # nombre de `wake` et `prefer`

        self._thread: threading.Thread | None = None
        self._engines: list[PositionAnalyser] | None = None
        self._last_used = 0.0  # fin de la dernière analyse (horloge monotone)
        self._db: GameDatabase | None = None  # utilisée uniquement par le thread de travail

    # --- API publique (appelée depuis d'autres threads) ------------------------------

    def bind(self, on_stored: Callable[[GameKey], None]) -> None:
        """Branche la fonction appelée après chaque analyse gardée (élagage du cache,
        préparation à l'avance). Elle ne doit pas publier : ce thread est celui de l'analyse."""
        self._on_stored = on_stored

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
        with self._cond:
            if self._stopping:
                raise AnalysisCancelled("Application en cours de fermeture")
            self._cancel_priority()
        if (kept := self.kept_analysis(site, game_id)) is not None:
            return kept
        request = _Request(site, game_id)
        with self._cond:
            if self._stopping:
                raise AnalysisCancelled("Application en cours de fermeture")
            self._cancel_priority()
            self._priority = request
            self._cond.notify_all()
        self.start()
        return request.future.result()

    def _cancel_priority(self) -> None:
        """Annule la demande prioritaire (sous `_cond`). Pas encore commencée, elle ne le sera
        jamais : on lui répond ici, sinon `analyse_now` attendrait pour toujours."""
        request = self._priority
        if request is None:
            return
        request.cancelled.set()
        if not request.started:
            self._priority = None
            request.future.set_exception(AnalysisCancelled("Une autre partie a été ouverte"))

    def kept_analysis(self, site: Site, game_id: str) -> GameAnalysis | None:
        """Analyse gardée en base, reconstruite sans moteur ; `None` s'il faut la calculer."""
        with GameDatabase(self._db_path) as db:
            game = db.get_game(site, game_id)
            return None if game is None else self._rebuild(db, game)

    def _rebuild(self, db: GameDatabase, game: Game) -> GameAnalysis | None:
        positions = db.get_analysis(game.meta.site, game.meta.game_id, self._format)
        if not positions:
            return None
        elos = (game.meta.white_elo, game.meta.black_elo)
        try:
            return build_analysis(game.pgn, positions, self._depth, elos=elos)
        except ValueError:  # partie modifiée depuis (ou PGN illisible)
            return None

    def prefer(self, keys: Sequence[GameKey]) -> None:
        """Parties à analyser avant les autres si leur analyse n'est pas gardée, même si elles
        ont déjà un résumé (remplace la liste précédente)."""
        with self._cond:
            self._preferred = list(keys)
            self._idle = False
            self._wakes += 1
            self._cond.notify_all()

    def cache_cleared(self) -> None:
        """Cache vidé par l'utilisateur : les parties préférées peuvent être refaites."""
        self._tried.clear()

    def set_live_busy(self, busy: bool) -> None:
        """Analyse en direct en cours (`True`) : l'arrière-plan cède les cœurs, puis reprend."""
        with self._cond:
            self._live_busy = busy
            self._cond.notify_all()

    def set_paused(self, paused: bool) -> None:
        """Met en pause (ou relance) l'analyse d'arrière-plan."""
        with self._cond:
            self._paused = paused
            self._cond.notify_all()
        self._publish_status()

    def wake(self) -> None:
        """Signale de nouvelles parties (après une synchro) : l'arrière-plan reprend. Stockfish
        qui n'avait pas démarré (PC trop chargé, pas encore installé) est réessayé."""
        with self._cond:
            self._idle = False
            self._wakes += 1
            self._error = None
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
            self._cancel_priority()
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        else:
            self._close_engines()

    # --- Thread de travail ------------------------------------------------------------

    def _run(self) -> None:
        try:
            self._db = GameDatabase(self._db_path)
        except Exception as exc:  # noqa: BLE001 — base occupée, illisible…
            # Le thread sera relancé à la prochaine partie ouverte, au lieu de la laisser
            # attendre pour toujours.
            print(f"Analyse impossible : {exc}", file=sys.stderr)
            with self._cond:
                self._thread = None
                pending, self._priority = self._priority, None
            if pending is not None:
                pending.future.set_exception(exc)
            return
        try:
            self._publish_status()
            while True:
                with self._cond:
                    unused = False  # moteurs à arrêter : rien à analyser depuis longtemps
                    while (
                        not self._stopping
                        and self._priority is None
                        and (self._paused or self._idle or self._error or self._live_busy)
                    ):
                        left = self._idle_s - (time.monotonic() - self._last_used)
                        if self._engines is not None and left <= 0:
                            unused = True
                            break
                        self._cond.wait(None if self._engines is None else left)
                    if self._stopping:
                        break
                    request = self._priority
                    if request is not None:
                        request.started = True
                if unused and request is None:
                    self._close_engines()
                    continue
                if request is not None:
                    self._handle_priority(request)
                else:
                    skipped = len(self._skipped)
                    try:
                        self._background_step()
                    except Exception as exc:  # noqa: BLE001 — le thread doit survivre
                        # Sans lui, la prochaine partie ouverte attendrait pour toujours.
                        print(f"Analyse d'arrière-plan : {exc}", file=sys.stderr)
                        with self._cond:
                            # Partie sautée : on passe à la suivante. Autre erreur (base
                            # occupée…) : reprise au prochain `wake`.
                            self._idle = len(self._skipped) == skipped
                            self._background_running = False
                self._last_used = time.monotonic()
        finally:
            with self._cond:
                self._stopping = True
                pending = self._priority
                self._priority = None
            if pending is not None and not pending.future.done():
                pending.future.set_exception(AnalysisCancelled("Application en cours de fermeture"))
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
        publisher = _LatestPublisher(lambda value: self._publish("analysis", value))
        try:
            game = self._db.get_game(request.site, request.game_id)
            if game is None:
                raise LookupError(f"Partie introuvable : {request.site}/{request.game_id}")
            if (kept := self._rebuild(self._db, game)) is not None:
                request.future.set_result(kept)  # l'arrière-plan vient de la terminer
                return
            if request.cancelled.is_set():
                raise AnalysisCancelled("Une autre partie a été ouverte")
            analyzer = GameAnalyzer(self._ensure_engines())

            def progress(done: int, total: int) -> None:
                publisher.put(_progress_dict(request.key, done, total))

            def stop() -> bool:
                return request.cancelled.is_set() or self._stopping

            analysis = analyzer.analyse_game_detailed(
                game, self._depth, on_progress=progress, should_stop=stop
            )
            publisher.close()  # la dernière progression passe avant le résultat
            try:
                self._save(game.meta, analysis)
            except (ValueError, sqlite3.Error) as exc:
                # Compte retiré entre-temps, disque plein… : l'analyse est affichée quand même.
                print(f"Analyse non gardée : {exc}", file=sys.stderr)
            request.future.set_result(analysis)
        except Exception as exc:  # noqa: BLE001 — toute erreur est transmise à `analyse_now`
            if isinstance(exc, EngineError) and self._engines is not None:
                # Moteur planté : le pool est relancé à la prochaine demande, sinon toutes les
                # parties ouvertes ensuite échoueraient jusqu'au redémarrage de l'application.
                self._close_engines()
            request.future.set_exception(exc)
        finally:
            publisher.close()
            with self._cond:
                if self._priority is request:
                    self._priority = None

    def _next_preferred(self) -> Game | None:
        """Première partie préférée dont l'analyse n'est pas gardée."""
        assert self._db is not None
        while True:
            with self._cond:
                keys = self._preferred
                if not keys:
                    return None
                key = keys[0]
            if key not in self._skipped and key not in self._tried:
                game = self._db.get_game(*key)
                if game is not None and self._rebuild(self._db, game) is None:
                    return game
            with self._cond:
                if self._preferred is keys:  # sinon remplacée entre-temps
                    self._preferred = keys[1:]

    def _background_step(self) -> None:
        assert self._db is not None
        with self._cond:
            wakes = self._wakes
        game = self._next_preferred()
        preferred = game is not None
        if game is not None:
            meta = game.meta
        else:
            candidates = [
                m
                for m in self._db.unanalysed_games(limit=len(self._skipped) + 1)
                if m.key not in self._skipped
            ]
            if not candidates:
                with self._cond:
                    # Parties arrivées pendant la recherche (`wake`, `prefer`) : on recommence.
                    self._idle = self._wakes == wakes
                    self._background_running = False
                self._publish_status()
                return
            meta = candidates[0]
            game = self._db.get_game(meta.site, meta.game_id)
        if game is None:  # pragma: no cover — supprimée entre-temps
            return
        if (kept := self._rebuild(self._db, game)) is not None:
            # Règles de classement changées : reclassée d'après ses positions, sans moteur.
            try:
                self._save_summary(game.meta, kept)
            except ValueError:  # partie supprimée entre-temps (compte retiré)
                pass
            self._publish_status()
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
                if self._stopping:
                    return True
                if self._priority is not None:
                    # C'est cette partie qu'on ouvre : elle se termine (même en pause), au lieu
                    # de repartir de zéro ; `_handle_priority` la relira.
                    return self._priority.key != meta.key
                return self._paused or self._live_busy

        publisher = _LatestPublisher(lambda value: self._publish("analysis", value))

        def progress(done: int, total: int) -> None:
            if self._priority is not None:
                publisher.put(_progress_dict(meta.key, done, total))

        try:
            try:
                analysis = GameAnalyzer(engines).analyse_game_detailed(
                    game, self._depth, on_progress=progress, should_stop=stop
                )
            except (AnalysisCancelled, EngineError, ValueError):
                raise
            except Exception:  # erreur inattendue : affichée par `_run`
                # Sautée pour la session, sinon elle bloquerait toutes les parties suivantes.
                self._skipped.add(meta.key)
                raise
            finally:
                publisher.close()
        except AnalysisCancelled:  # pause, partie ouverte ou analyse en direct : reprise plus tard
            with self._cond:
                self._background_running = False
            self._publish_status()
            return
        except EngineError:
            self._close_engines()  # moteur planté : on le relancera au prochain besoin
            # Une partie qui fait planter le moteur deux fois est sautée pour la session
            # (sinon l'arrière-plan relancerait Stockfish sur elle sans fin).
            self._crashes[meta.key] = self._crashes.get(meta.key, 0) + 1
            if self._crashes[meta.key] >= MAX_CRASHES:
                self._skipped.add(meta.key)
            with self._cond:
                self._background_running = False
            return
        except ValueError:  # PGN illisible : partie sautée pour cette session
            self._skipped.add(meta.key)
            with self._cond:
                self._background_running = False
            return
        if preferred:
            self._tried.add(meta.key)
        try:
            self._save(game.meta, analysis)
        except ValueError:  # partie supprimée pendant l'analyse (compte retiré)
            pass
        with self._cond:
            self._background_running = False
        self._publish_status()

    def _save(self, meta: GameMeta, analysis: GameAnalysis) -> None:
        """Garde l'analyse (résumé et positions) d'une partie qui vient d'être calculée."""
        assert self._db is not None
        self._save_summary(meta, analysis)
        self._db.save_analysis(
            meta.site, meta.game_id, self._format, analysis.positions, self._depth
        )
        self._on_stored(meta.key)

    def _save_summary(self, meta: GameMeta, analysis: GameAnalysis) -> None:
        assert self._db is not None
        summary = self._db.save_report_summary(meta.site, meta.game_id, analysis.report)
        self._publish(
            "summary",
            {
                "site": str(meta.site),
                "game_id": meta.game_id,
                "summary": summary_to_dict(summary, meta),
            },
        )

    def _publish_status(self) -> None:
        try:
            status = self.status()
        except (sqlite3.Error, DatabaseError) as exc:  # base occupée : affichage seulement
            print(f"État de l'analyse : {exc}", file=sys.stderr)
            return
        self._publish("background", status)
