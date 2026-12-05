"""Tests de l'installation et des mises à jour automatiques (faux GitHub, faux pip)."""

import http.client
import io
import json
import sqlite3
import subprocess
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self

import pytest

from chess_analyzer import REPO, __version__
from chess_analyzer import update as up
from chess_analyzer.update import GitHub, Target, UpdateError

C1, C2, C3 = "1" * 40, "2" * 40, "3" * 40


def archive(
    sha: str, deps: Sequence[str] = ("chess",), extra: dict[str, bytes] | None = None
) -> bytes:
    """Archive `.tar.gz` comme celles de GitHub : un dossier `<dépôt>-<sha>/` en tête."""
    top = f"chess-analyser-{sha}"
    files = {
        "pyproject.toml": f"[project]\nname = 'x'\ndependencies = {json.dumps(list(deps))}\n".encode(),
        "src/chess_analyzer/__init__.py": b"__version__ = '0.1.0'\n",
        "src/chess_analyzer/ui/web/img/icon.png": b"png",
    } | (extra or {})
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name if name.startswith("../") else f"{top}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeHub:
    """Faux GitHub : commits (du plus récent au plus ancien), état des tests, archives."""

    def __init__(self) -> None:
        self.commits: list[str] = []
        self.tests: dict[str, str] = {}
        self.archives: dict[str, bytes] = {}
        self.titles: dict[str, str] = {}
        self.calls: list[str] = []
        self.down = False

    def add(self, sha: str, tests: str = "success", **kwargs: Any) -> None:
        self.commits.insert(0, sha)
        self.tests[sha] = tests
        self.archives[sha] = archive(sha, **kwargs)
        self.titles[sha] = f"Commit {sha[0]}"

    def fetch(self, url: str, headers: dict[str, str], max_bytes: int) -> bytes:
        self.calls.append(url)
        if self.down:
            raise UpdateError("GitHub injoignable (test)")
        path = url.removeprefix("https://api.github.com").removeprefix(
            "https://codeload.github.com"
        )
        if path.startswith(f"/repos/{REPO}/commits?"):
            return json.dumps([{"sha": s} for s in self.commits]).encode()
        if "/check-runs" in path:
            sha = path.split("/commits/")[1].split("/")[0]
            state = self.tests.get(sha, "missing")
            runs = (
                []
                if state == "missing"
                else [
                    {
                        "status": "in_progress" if state == "pending" else "completed",
                        "conclusion": None if state == "pending" else state,
                    }
                ]
            )
            return json.dumps({"check_runs": runs}).encode()
        if "/compare/" in path:
            old, new = path.split("/compare/")[1].split("...")
            newer = self.commits[self.commits.index(new) : self.commits.index(old)]
            # GitHub les donne du plus ancien au plus récent.
            commits = [{"commit": {"message": f"{self.titles[s]}\n\ncorps"}} for s in newer[::-1]]
            return json.dumps({"commits": commits}).encode()
        if "/tar.gz/" in path:
            return self.archives[path.rsplit("/", 1)[1]]
        raise AssertionError(f"adresse inattendue : {url}")


class FakeRunner:
    """Faux lanceur de commandes : enregistre, échoue sur demande, répond au schéma."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.fail_on: str | None = None
        self.schema = "4"

    def __call__(self, cmd: Sequence[str], env: dict[str, str], timeout: float) -> tuple[int, str]:
        self.commands.append(list(cmd))
        joined = " ".join(cmd)
        if self.fail_on and self.fail_on in joined:
            return 1, "Traceback…\nImportError: un module manque"
        if "SCHEMA_VERSION" in joined:
            return 0, self.schema + "\n"
        return 0, ""

    def pip_calls(self) -> list[list[str]]:
        return [c for c in self.commands if c[1:4] == ["-m", "pip", "install"]]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Dossier personnel jetable : rien n'est écrit dans le vrai."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(up, "desktop_folder", lambda: None)
    monkeypatch.setattr(
        up.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", "")
    )
    return tmp_path


@pytest.fixture
def root(home: Path) -> Path:
    """Dossier d'installation avec son venv (créé par install.sh)."""
    root = up.default_root()
    python = up.venv_python(root)
    python.parent.mkdir(parents=True)
    python.write_text("")
    return root


@pytest.fixture
def hub() -> FakeHub:
    hub = FakeHub()
    hub.add(C1)
    return hub


def github(hub: FakeHub) -> GitHub:
    return GitHub(fetch=hub.fetch)


def installed(root: Path, hub: FakeHub, runner: FakeRunner) -> None:
    up.install(root, github(hub), runner, desktop=None)


def test_latest_green_picks_the_newest_tested_commit(hub: FakeHub) -> None:
    """Le plus récent dont les tests ont réussi ; un commit en cours ou en échec est sauté ;
    on s'arrête à la version installée."""
    hub.add(C2)
    hub.add(C3, tests="pending")
    assert github(hub).latest_green(stop=[C1]) == Target(C2, waiting=True)
    hub.tests[C3], hub.tests[C2] = "failure", "missing"
    assert github(hub).latest_green(stop=[C1]) == Target(None, failed=True)
    assert github(hub).latest_green(stop=[C3]) == Target(None)  # déjà à jour


def test_installed_root_only_in_an_installation(tmp_path: Path) -> None:
    """Mode installé reconnu au chemin du code et à `install.json` ; dépôt de développement : non."""
    module = tmp_path / "app" / "releases" / "abc" / "src" / "chess_analyzer" / "update.py"
    module.parent.mkdir(parents=True)
    module.write_text("")
    assert up.installed_root(module) is None
    (tmp_path / "app" / "install.json").write_text("{}")
    assert up.installed_root(module) == tmp_path / "app"
    assert up.running_release(module) == "abc"
    assert up.installed_root() is None  # ce dépôt
    assert up.running_release() is None


def test_install_writes_release_launchers_and_state(root: Path, hub: FakeHub, home: Path) -> None:
    """Première installation : version dépaquetée, `current`, dépendances, Stockfish, test de
    démarrage, lanceur, menu, icône et désinstallation."""
    runner = FakeRunner()
    installed(root, hub, runner)
    assert up.current_release(root) == C1[:12]
    assert (root / "releases" / C1[:12] / "src" / "chess_analyzer" / "__init__.py").is_file()
    state = up.load_state(root)
    assert (
        state["current"] == C1 and state["previous"] is None and state["dependencies"] == ["chess"]
    )
    joined = [" ".join(c) for c in runner.commands]
    assert any("pip install" in c and c.endswith("chess") for c in joined)
    assert any("stockfish_install" in c for c in joined)
    assert any("chess_analyzer --version" in c for c in joined)
    launcher = (home / ".local" / "bin" / "chess-analyzer").read_text()
    assert f'APP="{root}"' in launcher and 'readlink -f "$APP/current"' in launcher
    entry = (home / "data" / "applications" / "chess-analyzer.desktop").read_text()
    assert (
        f"Exec={home}/.local/bin/chess-analyzer" in entry
        and "StartupWMClass=chess-analyzer" in entry
    )
    assert (
        home / "data" / "icons" / "hicolor" / "256x256" / "apps" / "chess-analyzer.png"
    ).read_bytes() == b"png"
    assert "chess-analyzer.desktop" in (root / "uninstall.sh").read_text()


def test_update_is_installed_for_the_next_launch(root: Path, hub: FakeHub) -> None:
    """Nouveau commit testé : préparé, `current` bascule, version lancée gardée ; une fois prête,
    plus rien avant le redémarrage ; nouveautés affichées une fois au lancement suivant."""
    runner = FakeRunner()
    installed(root, hub, runner)
    hub.add(C2)
    pip_before = len(runner.pip_calls())
    status = up.check_once(root, github(hub), runner, running=C1[:12])
    assert status.state == "ready" and status.titles == ["Commit 2"]
    assert "1 modification" in status.message
    assert up.current_release(root) == C2[:12]
    assert len(runner.pip_calls()) == pip_before  # mêmes dépendances : pas de pip
    assert {p.name for p in (root / "releases").iterdir()} == {C1[:12], C2[:12]}
    calls = len(hub.calls)
    assert up.check_once(root, github(hub), runner, running=C1[:12]).state == "ready"
    assert len(hub.calls) == calls  # déjà prête : pas de requête
    notes = up.take_notes(root, running=C2[:12])
    assert notes is not None and notes.state == "updated" and notes.titles == ["Commit 2"]
    assert up.take_notes(root, running=C2[:12]) is None  # une seule fois


def test_installation_is_announced_before_it_starts(root: Path, hub: FakeHub) -> None:
    """`on_install` : version trouvée, appelé avant l'installation (une à quelques minutes,
    affichée dans la barre d'état et ⚙ Paramètres), jamais quand il n'y a rien à installer."""
    runner = FakeRunner()
    installed(root, hub, runner)
    seen: list[tuple[str, str | None]] = []
    announce = lambda sha: seen.append((sha, up.current_release(root)))
    assert up.check_once(root, github(hub), runner, C1[:12], on_install=announce).state == (
        "up_to_date"
    )
    assert seen == []
    hub.add(C2)
    assert up.check_once(root, github(hub), runner, C1[:12], on_install=announce).state == "ready"
    assert seen == [(C2, C1[:12])]  # annoncée avant la bascule


def test_dependencies_installed_when_they_change(root: Path, hub: FakeHub) -> None:
    runner = FakeRunner()
    installed(root, hub, runner)
    hub.add(C2, deps=("chess", "httpx"))
    assert up.check_once(root, github(hub), runner, running=C1[:12]).state == "ready"
    assert runner.pip_calls()[-1][-2:] == ["chess", "httpx"]
    assert up.load_state(root)["dependencies"] == ["chess", "httpx"]


def test_failed_start_test_keeps_the_current_version(root: Path, hub: FakeHub) -> None:
    """Test de démarrage en échec : pas de bascule, version préparée effacée, erreur notée."""
    runner = FakeRunner()
    installed(root, hub, runner)
    hub.add(C2)
    runner.fail_on = "import chess_analyzer.ui.api"
    status = up.check_once(root, github(hub), runner, running=C1[:12])
    assert status.state == "error" and "test de démarrage" in status.message
    assert up.current_release(root) == C1[:12]
    assert not (root / "releases" / C2[:12]).exists()
    assert "ImportError" in up.load_state(root)["last_error"]


def test_statuses_without_update(root: Path, hub: FakeHub) -> None:
    """À jour, tests en cours, tests en échec, GitHub injoignable : un état, jamais d'exception."""
    runner = FakeRunner()
    installed(root, hub, runner)
    gh = github(hub)
    assert up.check_once(root, gh, runner, running=C1[:12]).state == "up_to_date"
    hub.add(C2, tests="pending")
    assert up.check_once(root, gh, runner, running=C1[:12]).state == "waiting"
    hub.tests[C2] = "failure"
    assert up.check_once(root, gh, runner, running=C1[:12]).state == "tests_failed"
    hub.down = True
    status = up.check_once(root, gh, runner, running=C1[:12])
    assert status.state == "offline" and "injoignable" in status.message
    assert up.current_release(root) == C1[:12]


def test_unpack_refuses_bad_archives(tmp_path: Path) -> None:
    """Archive sans le programme, chemin qui sort du dossier, archive corrompue : refusées."""
    with pytest.raises(UpdateError, match="inattendue"):
        up.unpack(_without_package(C1), tmp_path, C1)
    with pytest.raises(UpdateError, match="illisible"):
        up.unpack(archive(C1, extra={"../evil.txt": b"x"}), tmp_path, C1)
    with pytest.raises(UpdateError, match="illisible"):
        up.unpack(b"pas une archive", tmp_path, C1)
    with pytest.raises(UpdateError, match="en cours"):
        up.unpack(archive(C1), tmp_path, C1, protected=[C1[:12]])
    assert not (tmp_path / "evil.txt").exists()
    assert list(tmp_path.iterdir()) == []  # aucun dossier temporaire laissé


def _without_package(sha: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo(f"chess-analyser-{sha}/README.md")
        tar.addfile(info, io.BytesIO(b""))
    return buffer.getvalue()


def test_old_releases_are_pruned_but_not_the_running_one(root: Path, hub: FakeHub) -> None:
    runner = FakeRunner()
    installed(root, hub, runner)
    hub.add(C2)
    up.check_once(root, github(hub), runner, running=C1[:12])
    hub.add(C3)
    # Session suivante, lancée en C2 : C3 arrive ; C1 n'est plus utile.
    up.check_once(root, github(hub), runner, running=C2[:12])
    assert {p.name for p in (root / "releases").iterdir()} == {C2[:12], C3[:12]}


def _database(path: Path, version: int) -> None:
    con = sqlite3.connect(path)
    con.execute(f"PRAGMA user_version = {version}")
    con.close()


def _schema(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return int(con.execute("PRAGMA user_version").fetchone()[0])
    finally:
        con.close()


def test_rollback_restores_previous_version_and_database(root: Path, hub: FakeHub) -> None:
    """Retour arrière : version précédente, base remise à son schéma (la récente est gardée) ;
    la version écartée n'est pas réinstallée, un commit plus récent l'est."""
    runner = FakeRunner()
    installed(root, hub, runner)
    hub.add(C2)
    up.check_once(root, github(hub), runner, running=C1[:12])
    db = up.database_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    _database(db, 5)
    _database(db.with_name("games.sqlite.v4.bak"), 4)
    message = up.rollback(root, runner)
    assert up.current_release(root) == C1[:12]
    assert _schema(db) == 4 and _schema(db.with_name("games.sqlite.v5.avant-retour")) == 5
    assert "version 1111111" in message and "version 4" in message
    state = up.load_state(root)
    assert (state["current"], state["previous"], state["held"]) == (C1, C2, C2)
    assert up.check_once(root, github(hub), runner, running=C1[:12]).state == "up_to_date"
    hub.add(C3)
    assert up.check_once(root, github(hub), runner, running=C1[:12]).state == "ready"
    assert up.load_state(root)["held"] is None


def test_rollback_needs_a_previous_version_and_a_backup(root: Path, hub: FakeHub) -> None:
    runner = FakeRunner()
    installed(root, hub, runner)
    with pytest.raises(UpdateError, match="précédente"):
        up.rollback(root, runner)
    hub.add(C2)
    up.check_once(root, github(hub), runner, running=C1[:12])
    db = up.database_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    _database(db, 5)
    with pytest.raises(UpdateError, match="aucune copie"):
        up.rollback(root, runner)
    assert up.current_release(root) == C2[:12]  # rien n'a bougé


def test_install_waits_for_tests_and_refuses_failed_commits(
    root: Path, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Première installation : attend les tests d'un commit tout juste poussé ; refuse si
    aucun commit n'a réussi ses tests."""
    monkeypatch.setattr(up.time, "sleep", lambda s: hub.tests.update({C1: "success"}))
    hub.tests[C1] = "pending"
    installed(root, hub, FakeRunner())
    assert up.current_release(root) == C1[:12]
    other = up.default_root().with_name("autre")
    up.venv_python(other).parent.mkdir(parents=True)
    up.venv_python(other).write_text("")
    hub.tests[C1] = "failure"
    with pytest.raises(UpdateError, match="échoué"):
        up.install(other, github(hub), FakeRunner(), desktop=None)


def test_version_text(root: Path, hub: FakeHub) -> None:
    installed(root, hub, FakeRunner())
    module = root / "releases" / C1[:12] / "src" / "chess_analyzer" / "update.py"
    assert up.version_text(module).startswith(f"v{__version__} (commit 1111111 du ")
    assert up.version_text() == f"v{__version__}"  # dépôt de développement


def test_github_requests() -> None:
    """Adresses de l'API (dernier commit, tests du job `tests`, archives) et faux serveur."""
    seen: list[tuple[str, dict[str, str]]] = []

    def fetch(url: str, headers: dict[str, str], max_bytes: int) -> bytes:
        seen.append((url, headers))
        return b"[]"

    GitHub(fetch=fetch).recent_commits()
    assert seen[0][0] == f"https://api.github.com/repos/{REPO}/commits?sha=main&per_page=10"
    assert seen[0][1]["Accept"] == "application/vnd.github+json"
    gh = GitHub(fetch=fetch)
    gh.archive_bytes(C1)
    assert seen[1][0] == f"https://codeload.github.com/{REPO}/tar.gz/{C1}"


def test_test_server_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(up.SERVER_ENV, "http://127.0.0.1:8765/")
    gh = GitHub.default()
    assert (gh.api, gh.archive) == ("http://127.0.0.1:8765", "http://127.0.0.1:8765")


def test_connection_cut_during_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connexion coupée pendant la réponse : comme hors ligne, pas une erreur affichée."""

    class Cut:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            raise http.client.IncompleteRead(b"")

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Cut())
    with pytest.raises(UpdateError, match="injoignable"):
        up.http_get("https://exemple.invalid", {}, 10)
