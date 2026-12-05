"""Préparation à l'avance des dernières parties : commentaires et voix, sans les avoir ouvertes.

Dès que l'application est au repos sur la liste (démarrage, fin d'une mise à jour), les coups des
**3 dernières parties** au plus, ceux du joueur et ceux de son adversaire, sont commentés et lus
d'avance : à l'ouverture, tout est déjà en cache. Les parties visées sont choisies par l'API (`set_targets`).

- **Un thread à part** de `CommentPreparer` (partie ouverte) : celle-ci n'attend jamais la fin
  d'un appel lancé ici. Un commentaire en cours pour la même partie n'est pas redemandé (verrou
  par commentaire de l'API) : la partie ouverte le récupère.
- **Coup par coup** : la partie est rechoisie après chaque coup. Une partie plus récente qui
  arrive passe donc devant, et celle qui attend son analyse Stockfish laisse sa place.
- `suspend` (une partie est ouverte) / `resume` (retour à la liste) : reprise là où on en était.
- Échec de l'IA (quota, connexion…) : plus d'appel à l'IA pendant `retry_s`, les phrases
  continuent ; échec de la voix : plus de voix pendant `retry_s`, les textes continuent. Pas de
  minuterie : on réessaie à l'occasion suivante (retour à la liste, mise à jour).

Progression publiée dans `state.recent` :
`{running, site, game_id, done, total, games_left}`.
"""

import sys
import threading
import time
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from typing import Any

from chess_analyzer.models import Site

# Nombre de parties préparées à l'avance (choix de Florian) ; les autres le sont à l'ouverture.
RECENT_GAMES = 3
# Rechargements d'une partie oubliée en cours de route avant de l'abandonner.
MAX_RELOADS = 3

GameKey = tuple[Site, str]
Publish = Callable[[str, Any], None]


class AiUnavailable(Exception):
    """L'IA n'a pas répondu : les phrases continuent, sans elle."""


@dataclass(frozen=True, slots=True)
class Step:
    """Un coup à préparer ; `ai` : son commentaire demande un appel à l'IA."""

    ply: int
    ai: bool


# Coups à préparer d'une partie ; `None` si elle n'est pas encore analysée ; `LookupError` si
# elle n'existe plus.
Load = Callable[[GameKey], Sequence[Step] | None]


@dataclass
class _Work:
    """Avancement d'une partie."""

    todo: list[Step] | None = None  # `None` : à charger
    waiting: bool = False  # pas encore analysée : on attend `notify`
    total: int = 0
    silent: bool = False  # incomplète (voix manquante, erreur) : reprise au `set_targets` suivant
    reloads: int = 0

    @property
    def finished(self) -> bool:
        return self.todo is not None and not self.todo


class RecentPreparer:
    """Un thread de fond qui prépare les parties visées, de la plus récente à la plus ancienne."""

    def __init__(
        self,
        load: Load,
        make_comment: Callable[[GameKey, int], Any],
        make_audio: Callable[[Any], None],
        publish: Publish,
        retry_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._load = load
        self._make_comment = make_comment
        self._make_audio = make_audio
        self._publish = publish
        self._retry_s = retry_s
        self._clock = clock
        self._cond = threading.Condition()
        self._targets: list[GameKey] = []
        self._work: dict[GameKey, _Work] = {}
        self._signature: Hashable = None
        self._notified = 0  # change à chaque `notify` (partie analysée pendant un chargement)
        self._suspended = False
        self._paused = False
        self._stopping = False
        self._ai_off: float | None = None  # instant du dernier échec
        self._audio_off: float | None = None
        self._thread: threading.Thread | None = None
        self._published: dict[str, Any] | None = None

    # --- Commandes ----------------------------------------------------------------------

    def set_targets(self, targets: Sequence[GameKey], signature: Hashable = None) -> None:
        """Parties à préparer, dans l'ordre. `signature` : ce dont dépend ce qui est préparé
        (style, voix) ; si elle change, tout est revu (le prêt est relu du cache)."""
        with self._cond:
            if signature != self._signature:
                self._work.clear()
                self._signature = signature
            self._targets = list(targets)
            kept = {}
            for key in self._targets:
                work = self._work.get(key, _Work())
                if work.finished and work.silent:
                    work = _Work()
                work.waiting = False
                kept[key] = work
            self._work = kept
            if self._targets and self._thread is None and not self._stopping:
                self._thread = threading.Thread(target=self._run, name="avance", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def notify(self, key: GameKey) -> None:
        """La partie vient d'être analysée."""
        with self._cond:
            self._notified += 1
            if key in self._work:
                self._work[key].waiting = False
            self._cond.notify_all()

    def suspend(self) -> None:
        """Une partie est ouverte : plus rien n'est lancé (une étape déjà lancée se termine)."""
        with self._cond:
            self._suspended = True
            self._cond.notify_all()

    def resume(self) -> None:
        """Retour à la liste : reprise là où on en était."""
        with self._cond:
            self._suspended = False
            self._cond.notify_all()

    def set_paused(self, paused: bool) -> None:
        """Pause de l'arrière-plan (⏸)."""
        with self._cond:
            self._paused = paused
            self._cond.notify_all()

    def clear(self) -> None:
        """Plus rien à préparer, jusqu'au prochain `set_targets`."""
        with self._cond:
            self._targets = []
            self._work = {}
            self._cond.notify_all()

    def shutdown(self, timeout: float = 5.0) -> None:
        """Arrête le thread (fermeture de l'application, tests)."""
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    # --- Thread de fond -------------------------------------------------------------------

    def _off(self, since: float | None) -> bool:
        return since is not None and self._clock() - since < self._retry_s

    def _next(self) -> tuple[GameKey, _Work, Step | None] | None:
        """Prochaine étape (sous `_cond`) : partie à charger (`Step` nul) ou coup à préparer."""
        if self._suspended or self._paused:
            return None
        ai_off = self._off(self._ai_off)
        for key in self._targets:
            work = self._work[key]
            if work.waiting:
                continue
            if work.todo is None:
                return key, work, None
            for step in work.todo:
                if not (step.ai and ai_off):
                    return key, work, step
        return None

    def _wanted(self, key: GameKey, work: _Work) -> bool:
        """L'étape en cours vaut-elle encore la peine d'être poursuivie ? (sous `_cond`)"""
        return (
            not self._stopping
            and not self._suspended
            and not self._paused
            and self._work.get(key) is work
        )

    def _run(self) -> None:
        while True:
            with self._cond:
                found = self._next()
                notified = self._notified
                if self._stopping:
                    return
                state = self._state(found)
            if state != self._published:
                self._published = state
                self._publish("recent", state)  # hors verrou : attend la réponse de la page
            if found is None:
                with self._cond:
                    while not self._stopping and self._next() is None:
                        self._cond.wait()
                continue
            key, work, step = found
            try:
                if step is None:
                    self._do_load(key, work, notified)
                else:
                    self._do_step(key, work, step)
            except LookupError:
                self._reload(key, work, gone=step is None)
            except Exception as exc:  # noqa: BLE001 — le thread doit survivre
                print(f"Préparation à l'avance : {exc}", file=sys.stderr)
                self._reload(key, work, gone=True)

    def _do_load(self, key: GameKey, work: _Work, notified: int) -> None:
        steps = self._load(key)
        with self._cond:
            if steps is None:
                # Analysée pendant le chargement : `notify` est déjà passé, on recharge.
                work.waiting = self._notified == notified
            else:
                work.todo, work.total = list(steps), len(steps)

    def _do_step(self, key: GameKey, work: _Work, step: Step) -> None:
        with self._cond:
            if not self._wanted(key, work):
                return
        try:
            comment = self._make_comment(key, step.ply)
        except AiUnavailable:
            with self._cond:
                self._ai_off = self._clock()
                if work.todo is not None and step in work.todo:  # reste à faire, avec l'IA
                    work.todo[work.todo.index(step)] = Step(step.ply, True)
            return
        with self._cond:
            if not self._wanted(key, work):
                return  # sa voix attendra la reprise (le commentaire est gardé)
            audible = not self._off(self._audio_off)
        if audible:
            try:
                self._make_audio(comment)
            except Exception:  # noqa: BLE001 — la voix se refera à la lecture
                audible = False
                with self._cond:
                    self._audio_off = self._clock()
        with self._cond:
            work.silent |= not audible
            if work.todo is not None and step in work.todo:
                work.todo.remove(step)

    def _reload(self, key: GameKey, work: _Work, gone: bool) -> None:
        """Analyse oubliée en cours de route : rechargée ; partie disparue : abandonnée."""
        with self._cond:
            if self._work.get(key) is not work:
                return
            work.reloads += 1
            if gone or work.reloads > MAX_RELOADS:
                work.todo, work.silent = [], True  # base occupée… : reprise à l'occasion suivante
            else:
                work.todo = None

    def _state(self, found: tuple[GameKey, _Work, Step | None] | None) -> dict[str, Any]:
        """Progression à publier (sous `_cond`)."""
        if found is None:
            return {
                "running": False,
                "site": None,
                "game_id": None,
                "done": 0,
                "total": 0,
                "games_left": 0,
            }
        (site, game_id), work, _ = found
        left = sum(1 for w in self._work.values() if not w.finished)
        return {
            "running": True,
            "site": str(site),
            "game_id": game_id,
            "done": work.total - len(work.todo or []) if work.todo is not None else 0,
            "total": work.total,
            "games_left": left,
        }
