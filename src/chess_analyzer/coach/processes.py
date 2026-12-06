"""Processus lancés par le coach (`claude -p`, test des modèles) : arrêtés à la fermeture.

L'application se termine par `os._exit` (`app.leave`), qui n'arrête pas les processus qu'elle
a lancés : un `claude -p` en cours (commentaire préparé en tâche de fond) continuait seul après
la fermeture, plus de 40 s sans réseau (vu le 06/12/2026), et pouvait consommer pour rien un
appel de la limite de 5 h de l'abonnement. `run` remplace `subprocess.run` et tient la liste
des processus en cours ; `stop_all`, appelé juste avant de quitter, les arrête et refuse les
suivants.

Test manuel : `python -m chess_analyzer.coach.processes` (un processus arrêté par `stop_all`).
"""

import contextlib
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path


class ClosingError(RuntimeError):
    """L'application se ferme : plus aucun processus n'est lancé."""


class Processes:
    """Processus enfants en cours, pour les arrêter tous d'un coup (fermeture)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: set[subprocess.Popen[str]] = set()
        self._closing = False

    def run(
        self,
        args: Sequence[str],
        *,
        input: str,
        timeout: float,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        check: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Comme `subprocess.run(args, input=…, capture_output=True, text=True, timeout=…)`.

        Lève `subprocess.TimeoutExpired` après `timeout` (le processus est arrêté),
        `subprocess.CalledProcessError` si `check` et que le code de sortie n'est pas nul,
        `OSError` si la commande ne se lance pas, `ClosingError` après `stop_all`.
        """
        with self._lock:  # lancé et noté d'un seul tenant : `stop_all` ne peut pas le rater
            if self._closing:
                raise ClosingError("application en cours de fermeture")
            process = subprocess.Popen(
                list(args),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=cwd,
                env=env,
            )
            self._running.add(process)
        try:
            try:
                stdout, stderr = process.communicate(input, timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
            except BaseException:
                process.kill()
                process.wait()
                raise
        finally:
            with self._lock:
                self._running.discard(process)
        if check and process.returncode:
            raise subprocess.CalledProcessError(process.returncode, list(args), stdout, stderr)
        return subprocess.CompletedProcess(list(args), process.returncode, stdout, stderr)

    def stop_all(self) -> int:
        """Arrête les processus en cours et refuse les suivants. Renvoie leur nombre.

        Sans attendre : l'application quitte juste après ; `run` récupère le code de sortie
        dans le thread qui l'attendait.
        """
        with self._lock:
            self._closing = True
            running = list(self._running)
        for process in running:
            with contextlib.suppress(OSError):
                process.kill()
        return len(running)

    def running(self) -> int:
        """Nombre de processus en cours."""
        with self._lock:
            return len(self._running)


# Ceux de l'application : `claude_code` et `check_worker` lancent leurs commandes par `run`,
# `app.leave` appelle `stop_all` avant `os._exit`.
CHILDREN = Processes()
run = CHILDREN.run
stop_all = CHILDREN.stop_all


def main() -> int:
    """Point d'entrée CLI : lance un processus qui dort 30 s, l'arrête par `stop_all`."""
    children = Processes()
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    result: list[subprocess.CompletedProcess[str]] = []
    thread = threading.Thread(
        target=lambda: result.append(children.run(sleeper, input="", timeout=60))
    )
    started = time.monotonic()
    thread.start()
    while not children.running():
        time.sleep(0.01)
    print(f"En cours : {children.running()} processus ; stop_all → {children.stop_all()} arrêté")
    thread.join(5)
    code = result[0].returncode if result else None
    print(f"Code de sortie {code} après {time.monotonic() - started:.2f} s")
    return 0 if code is not None and code < 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
