"""Préparation en tâche de fond des commentaires du coach et de leur voix.

Juste après l'analyse Stockfish de la partie ouverte, le JS demande la préparation des
coups de la partie, ceux du joueur et ceux de son adversaire (`Api.prepare_comments`) : pour
chaque demi-coup, dans l'ordre donné, le commentaire (phrase ou LLM) puis sa voix, gardés dans
les caches de l'API. En arrivant sur le coup, tout est prêt.

- **Priorité** : une demande de l'utilisateur (`Api.comment` / `Api.speak`) s'exécute dans
  `priority()` ; la tâche de fond attend qu'aucune ne soit en cours avant chaque étape, puis
  reprend. Un appel déjà lancé (LLM, synthèse) se termine.
- **Une partie à la fois** : `start` remplace la préparation en cours, `stop` l'annule
  (retour à la liste, autre partie) ; ce qui est prêt reste en cache.
- Échec d'un commentaire (quota, aucune clé…) : arrêt pour cette partie, pour ne pas
  enchaîner les appels refusés. Échec d'une voix : le commentaire est gardé, on continue.

Progression publiée dans `state.comments` :
`{site, game_id, ready: [demi-coups prêts], total, running, error}`.
"""

import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

Step = Callable[[str, str, int], Any]
Publish = Callable[[str, Any], None]


@dataclass
class _Job:
    generation: int
    site: str
    game_id: str
    plies: list[int]
    ready: list[int] = field(default_factory=list)


class CommentPreparer:
    """Un thread de fond qui prépare commentaires et voix d'une partie, demi-coup par demi-coup."""

    def __init__(self, make_comment: Step, make_audio: Step, publish: Publish) -> None:
        self._make_comment = make_comment
        self._make_audio = make_audio
        self._publish = publish
        self._cond = threading.Condition()
        self._job: _Job | None = None
        self._generation = 0
        self._priority = 0
        self._stopping = False
        self._thread: threading.Thread | None = None

    # --- Commandes ----------------------------------------------------------------------

    def start(self, site: str, game_id: str, plies: Sequence[int]) -> None:
        """Prépare les `plies` de la partie (remplace la préparation en cours)."""
        with self._cond:
            self._generation += 1
            self._job = _Job(self._generation, site, game_id, list(plies))
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="commentaires", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def stop(self) -> None:
        """Annule la préparation en cours (vérifié entre deux étapes)."""
        with self._cond:
            self._generation += 1
            self._job = None
            self._cond.notify_all()

    def shutdown(self, timeout: float = 5.0) -> None:
        """Arrête le thread (fermeture de l'application, tests)."""
        with self._cond:
            self._stopping = True
            self._generation += 1
            self._job = None
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    @contextmanager
    def priority(self) -> Iterator[None]:
        """Demande de l'utilisateur : la tâche de fond attend qu'elle soit terminée."""
        with self._cond:
            self._priority += 1
        try:
            yield
        finally:
            with self._cond:
                self._priority -= 1
                self._cond.notify_all()

    # --- Thread de fond -------------------------------------------------------------------

    def _current(self, job: _Job) -> bool:
        return not self._stopping and self._generation == job.generation

    def _wait_turn(self, job: _Job) -> bool:
        """Attend qu'aucune demande prioritaire ne soit en cours ; `False` si annulé."""
        with self._cond:
            while self._priority > 0 and self._current(job):
                self._cond.wait()
            return self._current(job)

    def _report(self, job: _Job, running: bool, error: str | None = None) -> None:
        self._publish(
            "comments",
            {
                "site": job.site,
                "game_id": job.game_id,
                "ready": sorted(job.ready),
                "total": len(job.plies),
                "running": running,
                "error": error,
            },
        )

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._job is None and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                job = self._job
            assert job is not None
            self._prepare(job)
            with self._cond:
                if self._job is job:
                    self._job = None

    def _prepare(self, job: _Job) -> None:
        self._report(job, running=True)
        for ply in job.plies:
            if not self._wait_turn(job):
                return
            try:
                self._make_comment(job.site, job.game_id, ply)
            except Exception as exc:  # noqa: BLE001 — quota, clé, réseau : on s'arrête là
                if self._current(job):
                    self._report(job, running=False, error=str(exc))
                return
            if not self._wait_turn(job):
                return
            try:
                self._make_audio(job.site, job.game_id, ply)
            except Exception:  # noqa: BLE001, S110 — la voix se refera à la lecture
                pass
            job.ready.append(ply)
            if self._current(job):
                self._report(job, running=True)
        if self._current(job):
            self._report(job, running=False)
