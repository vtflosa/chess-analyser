"""Processus lancés par le coach : `run` (comme `subprocess.run`) et `stop_all` (fermeture)."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from chess_analyzer.coach.processes import ClosingError, Processes

# Écrit son numéro de processus dans le fichier donné, puis dort.
SLEEPER = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(30)"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for_pid(path: Path, timeout: float = 10.0) -> int:
    deadline = time.monotonic() + timeout
    while not (path.exists() and path.read_text()):
        assert time.monotonic() < deadline, "le processus n'a pas démarré"
        time.sleep(0.01)
    return int(path.read_text())


def test_run_like_subprocess_run(tmp_path: Path) -> None:
    """Entrée standard, dossier, environnement, sorties et code de sortie."""
    code = (
        "import os, sys; print(sys.stdin.read().upper()); print(os.getcwd()); "
        "print(os.environ['ESSAI']); print('erreur', file=sys.stderr); sys.exit(3)"
    )
    children = Processes()
    env = {**os.environ, "ESSAI": "valeur"}
    done = children.run(
        [sys.executable, "-c", code], input="faits", timeout=15, cwd=tmp_path, env=env
    )
    assert done.returncode == 3
    assert done.stdout.splitlines() == ["FAITS", str(tmp_path), "valeur"]
    assert done.stderr.strip() == "erreur"
    with pytest.raises(subprocess.CalledProcessError):
        children.run([sys.executable, "-c", code], input="", timeout=15, env=env, check=True)
    assert children.running() == 0


def test_timeout_stops_the_process(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    children = Processes()
    with pytest.raises(subprocess.TimeoutExpired):
        children.run([sys.executable, "-c", SLEEPER, str(pid_file)], input="", timeout=1.0)
    assert not alive(wait_for_pid(pid_file))
    assert children.running() == 0


def test_unknown_command(tmp_path: Path) -> None:
    children = Processes()
    with pytest.raises(OSError):
        children.run([str(tmp_path / "absente")], input="", timeout=5)
    assert children.running() == 0


def test_stop_all_stops_running_processes(tmp_path: Path) -> None:
    """Fermeture pendant un `claude -p` : il continuait seul plus de 40 s (vu le 06/12/2026)."""
    children = Processes()
    pid_file = tmp_path / "pid"
    results: list[subprocess.CompletedProcess[str]] = []

    def call() -> None:
        args = [sys.executable, "-c", SLEEPER, str(pid_file)]
        results.append(children.run(args, input="", timeout=60))

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    pid = wait_for_pid(pid_file)
    assert children.running() == 1
    started = time.monotonic()
    assert children.stop_all() == 1
    thread.join(5)
    assert not thread.is_alive() and time.monotonic() - started < 5
    assert results[0].returncode < 0  # arrêté par un signal
    assert not alive(pid)
    assert children.running() == 0
    with pytest.raises(ClosingError):  # plus rien n'est lancé ensuite
        children.run([sys.executable, "-c", "pass"], input="", timeout=5)


def test_cli() -> None:
    from chess_analyzer.coach.processes import main

    assert main() == 0
