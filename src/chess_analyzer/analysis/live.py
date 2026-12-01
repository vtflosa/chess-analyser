"""Analyse en direct de la position affichée : temps limité, pas de limite de profondeur.

Comme l'analyse locale de Lichess : Stockfish cherche jusqu'à `time_s` secondes (4 à 12, choix
de Florian) et le résultat est publié **à chaque profondeur terminée** (toutes les lignes
reçues), au plus toutes les `MIN_INTERVAL_S` : les flèches évoluent quand la recommandation
change. Une nouvelle position (`request`) arrête la recherche en cours aussitôt.

**Un moteur dédié**, distinct du pool de l'analyse des parties : à limite de temps, plusieurs
threads aident (`Threads` = cœurs choisis, `Hash` = mémoire choisie), alors qu'à profondeur fixe
le pool de moteurs à 1 thread est plus rapide. Démarré au premier besoin, arrêté après
`ENGINE_IDLE_S` sans position à analyser (≈ 280 Mo).

Python pur : le moteur est derrière `LiveEngine` (testé avec un faux moteur). Les infos de
python-chess (`InfoDict`) sont converties par `analysis.engine.to_line`.

Test manuel :

    python -m chess_analyzer.analysis.live [FEN] [--time 8] [--lines 2] [--threads 4] [--hash 64]
"""

import argparse
import contextlib
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

import chess
import chess.engine

from chess_analyzer.analysis.engine import EngineError, open_engine, to_line
from chess_analyzer.config.settings import LIVE_HASH_CHOICES, LiveSettings
from chess_analyzer.models import EngineLine, PositionAnalysis

# Intervalle minimal entre deux publications (les premières profondeurs arrivent en rafale).
MIN_INTERVAL_S = 0.15
# Moteur arrêté après cette durée sans recherche (secondes).
ENGINE_IDLE_S = 300.0


class LiveSearch(Protocol):
    """Recherche en cours : itérable d'infos UCI, arrêtable depuis un autre thread."""

    def __iter__(self) -> Iterator[Mapping[str, Any]]: ...

    def stop(self) -> None: ...


class LiveEngine(Protocol):
    """Ce dont l'analyse en direct a besoin d'un moteur (`StockfishEngine` en pratique)."""

    @property
    def name(self) -> str: ...

    def configure(self, options: Mapping[str, Any]) -> None: ...

    def analysis(
        self, board: chess.Board, limit: chess.engine.Limit, multipv: int = 2
    ) -> LiveSearch: ...

    def close(self) -> None: ...


def hash_choices() -> list[int]:
    """Tailles de mémoire proposées (Mo) : au plus le quart de la RAM de la machine."""
    try:
        ram_mb = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // 2**20
    except (OSError, ValueError, AttributeError):
        ram_mb = 4096
    return [mb for mb in LIVE_HASH_CHOICES if mb <= max(16, ram_mb // 4)]


def open_live_engine(settings: LiveSettings) -> LiveEngine:
    """Stockfish avec les cœurs et la mémoire choisis."""
    return open_engine(threads=settings.threads, hash_mb=settings.hash_mb)


@dataclass(frozen=True, slots=True)
class LiveUpdate:
    """État de l'analyse en direct d'une position.

    `done` : recherche terminée (limite de temps atteinte, ou position finie) ; une recherche
    interrompue (autre position, nouveaux réglages, `stop`) ne publie pas de résultat final :
    il serait gardé comme tel alors qu'il est moins profond. `settings` : les réglages de cette
    recherche (ils ont pu changer depuis).
    """

    fen: str
    chess960: bool
    analysis: PositionAnalysis
    nps: int | None
    elapsed_s: float
    done: bool
    settings: LiveSettings


@dataclass(frozen=True, slots=True)
class _Request:
    fen: str
    chess960: bool


UpdateCallback = Callable[[LiveUpdate], None]


def _stop(search: LiveSearch) -> None:
    """Arrête une recherche ; sans effet si Stockfish s'est arrêté (python-chess lèverait une
    exception, qui tuait le thread de l'analyse en direct ou faisait échouer la demande)."""
    with contextlib.suppress(chess.engine.EngineError):
        search.stop()


class LiveAnalyzer:
    """Un thread de travail qui analyse en direct la dernière position demandée."""

    def __init__(
        self,
        settings: LiveSettings,
        engine_factory: Callable[[LiveSettings], LiveEngine] = open_live_engine,
        on_update: UpdateCallback | None = None,
        on_busy: Callable[[bool], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        min_interval_s: float = MIN_INTERVAL_S,
        idle_s: float = ENGINE_IDLE_S,
    ) -> None:
        self._settings = settings
        self._engine_factory = engine_factory
        self._on_update = on_update or (lambda update: None)
        self._on_busy = on_busy or (lambda busy: None)
        self._on_error = on_error or (lambda message: None)
        self._min_interval_s = min_interval_s
        self._idle_s = idle_s

        self._cond = threading.Condition()
        self._pending: _Request | None = None
        self._current: _Request | None = None
        self._search: LiveSearch | None = None
        self._cancelled = False  # `stop` ou nouvelle demande pendant la recherche en cours
        self._stopping = False
        self._thread: threading.Thread | None = None
        self._engine: LiveEngine | None = None
        self._engine_options: tuple[int, int] | None = None  # (Threads, Hash) appliqués

    # --- Commandes (n'importe quel thread) ------------------------------------------------

    def bind(
        self,
        on_update: UpdateCallback | None = None,
        on_busy: Callable[[bool], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        """Branche les fonctions appelées par le thread de travail (avant la 1re position)."""
        if on_update:
            self._on_update = on_update
        if on_busy:
            self._on_busy = on_busy
        if on_error:
            self._on_error = on_error

    @property
    def settings(self) -> LiveSettings:
        return self._settings

    def request(self, fen: str, chess960: bool = False) -> None:
        """Analyse `fen` (remplace la position en cours, dont la recherche s'arrête)."""
        with self._cond:
            if self._stopping:
                return
            self._pending = _Request(fen, chess960)
            self._interrupt()
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="analyse-direct", daemon=True
                )
                self._thread.start()
            self._cond.notify_all()

    def stop(self) -> None:
        """Arrête la recherche en cours, sans en lancer d'autre (retour à la liste)."""
        with self._cond:
            self._pending = None
            self._interrupt()

    def update_settings(self, settings: LiveSettings) -> None:
        """Nouveaux réglages : la position en cours est relancée avec eux."""
        with self._cond:
            self._settings = settings
            if self._current is not None and self._pending is None:
                self._pending = self._current
            self._interrupt()
            self._cond.notify_all()

    def shutdown(self, timeout: float = 5.0) -> None:
        """Arrête le thread et le moteur (fermeture de l'application)."""
        with self._cond:
            self._stopping = True
            self._pending = None
            self._interrupt()
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        else:
            self._close_engine()

    def _interrupt(self) -> None:
        """Arrête la recherche en cours, même si le moteur ne l'a pas encore commencée (sous
        `_cond`)."""
        self._cancelled = True
        if self._search is not None:
            _stop(self._search)

    # --- Thread de travail -------------------------------------------------------------------

    def _run(self) -> None:
        try:
            while True:
                with self._cond:
                    while self._pending is None and not self._stopping:
                        # Le réveil par `stop` ou `update_settings` relance l'attente.
                        if not self._cond.wait(None if self._engine is None else self._idle_s):
                            break
                    if self._stopping:
                        return
                    request, self._pending = self._pending, None
                    self._current = request
                    self._cancelled = False
                    settings = self._settings
                if request is None:  # rien à faire depuis longtemps
                    self._close_engine()  # relancé à la prochaine position
                    continue
                self._on_busy(True)
                try:
                    self._analyse(request, settings)
                except EngineError as exc:
                    self._close_engine()  # relancé à la prochaine position
                    self._on_error(str(exc))
                except ValueError as exc:  # FEN invalide
                    self._on_error(f"Position invalide : {exc}")
                except Exception as exc:  # noqa: BLE001 — le thread doit survivre
                    # Sans lui, plus aucune analyse en direct jusqu'au redémarrage.
                    self._close_engine()
                    self._on_error(f"Analyse en direct : {exc}")
                finally:
                    with self._cond:
                        self._current = None
                        idle = self._pending is None
                    if idle:
                        self._on_busy(False)
        finally:
            self._close_engine()

    def _engine_for(self, settings: LiveSettings) -> LiveEngine:
        options = (settings.threads, settings.hash_mb)
        if self._engine is None:
            self._engine = self._engine_factory(settings)
        elif options != self._engine_options:
            self._engine.configure({"Threads": settings.threads, "Hash": settings.hash_mb})
        self._engine_options = options
        return self._engine

    def _close_engine(self) -> None:
        if self._engine is not None:
            try:
                self._engine.close()
            except Exception:  # noqa: BLE001, S110 — moteur déjà planté
                pass
        self._engine = None
        self._engine_options = None

    def _analyse(self, request: _Request, settings: LiveSettings) -> None:
        board = chess.Board(request.fen, chess960=request.chess960)
        if not board.is_valid():
            raise ValueError(request.fen)
        started = time.monotonic()
        engine = self._engine_for(settings)
        if board.is_game_over(claim_draw=False):
            final = PositionAnalysis(request.fen, 0, engine.name, ())
            self._on_update(
                LiveUpdate(request.fen, request.chess960, final, None, 0.0, True, settings)
            )
            return
        multipv = max(1, min(settings.lines, board.legal_moves.count()))
        limit = chess.engine.Limit(time=settings.time_s)
        try:
            search = engine.analysis(board, limit, multipv=multipv)
        except chess.engine.EngineError as exc:
            raise EngineError(str(exc)) from exc
        with self._cond:
            self._search = search
            interrupted = self._cancelled or self._stopping
        if interrupted:
            _stop(search)

        lines: dict[int, EngineLine] = {}
        last: LiveUpdate | None = None
        published = 0.0
        try:
            for info in search:
                if "lowerbound" in info or "upperbound" in info:
                    continue  # bornes provisoires de la recherche : les flèches clignoteraient
                rank = int(info.get("multipv", 1))
                line = to_line(rank, info)
                if line is None:
                    continue
                lines[rank] = line
                if rank != multipv or len(lines) < multipv:
                    continue  # profondeur pas encore complète pour toutes les lignes
                ordered = tuple(lines[r] for r in sorted(lines))
                depth = min(line.depth for line in ordered)
                analysis = PositionAnalysis(request.fen, depth, engine.name, ordered)
                elapsed = float(info.get("time", time.monotonic() - started))
                last = LiveUpdate(
                    request.fen,
                    request.chess960,
                    analysis,
                    info.get("nps"),
                    elapsed,
                    False,
                    settings,
                )
                now = time.monotonic()
                if now - published >= self._min_interval_s:
                    published = now
                    self._on_update(last)
        except chess.engine.EngineError as exc:
            raise EngineError(f"Stockfish s'est arrêté pendant l'analyse : {exc}") from exc
        finally:
            _stop(search)
            with self._cond:
                self._search = None
                interrupted = self._cancelled or self._stopping
        if last is not None and not interrupted:  # recherche allée jusqu'au bout du temps
            self._on_update(replace(last, done=True))


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : affiche les lignes au fil des profondeurs."""
    from chess_analyzer.config.settings import cpu_count, load_settings

    defaults = load_settings().live
    parser = argparse.ArgumentParser(description="Analyse en direct d'une position.")
    parser.add_argument("fen", nargs="?", default=chess.STARTING_FEN, help="position (FEN)")
    parser.add_argument("--time", type=int, default=defaults.time_s, help="secondes")
    parser.add_argument("--lines", type=int, default=defaults.lines, help="lignes (1 à 3)")
    parser.add_argument("--threads", type=int, default=defaults.threads, help="cœurs")
    parser.add_argument("--hash", type=int, default=defaults.hash_mb, help="mémoire (Mo)")
    args = parser.parse_args(argv)

    settings = LiveSettings(args.time, args.lines, args.threads, args.hash)
    board = chess.Board(args.fen)
    finished = threading.Event()
    errors: list[str] = []

    def show(update: LiveUpdate) -> None:
        a = update.analysis
        nps = f"{update.nps / 1e6:.1f} Mn/s" if update.nps else ""
        print(f"profondeur {a.depth:>2}  {update.elapsed_s:4.1f} s  {nps}")
        for line in a.lines:
            moves = [chess.Move.from_uci(u) for u in line.pv[:6]]
            print(f"   {line.score.to_text():>7}  {board.variation_san(moves)}")
        if update.done:
            finished.set()

    def error(message: str) -> None:
        errors.append(message)
        finished.set()

    print(
        f"{settings.time_s} s, {settings.lines} ligne(s), {settings.threads} / {cpu_count()} "
        f"cœurs, {settings.hash_mb} Mo",
        file=sys.stderr,
    )
    analyzer = LiveAnalyzer(settings, on_update=show, on_error=error)
    analyzer.request(args.fen)
    finished.wait(settings.time_s + 30)
    analyzer.shutdown()
    if errors:
        print(f"Erreur : {errors[0]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
