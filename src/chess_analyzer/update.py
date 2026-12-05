"""Installation et mises à jour automatiques depuis GitHub (branche `main`).

Disposition installée, tout dans le dossier personnel :

    $XDG_DATA_HOME/chess_analyzer/app/
        releases/<sha12>/   archive d'un commit, dépaquetée (le code lancé)
        current             lien vers la version active, basculé de façon atomique
        venv/               environnement Python (--system-site-packages : PyGObject, WebKitGTK)
        install.json        état : versions active et précédente, dépendances, nouveautés…
        update.log          journal court des mises à jour
        uninstall.sh
    ~/.local/bin/chess-analyzer                    lanceur
    $XDG_DATA_HOME/applications/chess-analyzer.desktop
    $XDG_DATA_HOME/icons/hicolor/256x256/apps/chess-analyzer.png

Le lanceur résout `current` au démarrage (`readlink -f`) : une session garde **sa** version
même si `current` bascule pendant qu'elle tourne (les imports différés ne mélangent jamais
deux versions).

Mise à jour (`check_once`) : le commit le plus récent de `main` dont les tests GitHub (job
`tests` de `.github/workflows/tests.yml`) ont réussi est téléchargé ; ses dépendances sont
installées si leur liste a changé ; Stockfish est vérifié ; un test de démarrage est lancé ;
si tout passe, `current` bascule : la version est active au prochain lancement. Au plus une
mise à jour préparée par session. Retour arrière : `rollback` (base de données restaurée si
la version précédente ne connaît pas son schéma).

Bibliothèque standard uniquement : le module marche même si une dépendance du programme est
cassée. Hors installation (dépôt de développement), rien ne se passe : `installed_root()` est
`None`.

CLI : `python -m chess_analyzer.update --install | --check | --rollback | --status`
"""

import argparse
import contextlib
import fcntl
import http.client
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chess_analyzer import PROJECT_URL, REPO, __version__

BRANCH = "main"
# Nom du job GitHub Actions dont la réussite autorise l'installation d'un commit.
CHECK_NAME = "tests"
API_URL = "https://api.github.com"
ARCHIVE_URL = "https://codeload.github.com"
# Réservé aux tests de bout en bout : adresse d'un faux GitHub local (API et archives).
SERVER_ENV = "CHESS_ANALYZER_UPDATE_SERVER"
USER_AGENT = f"chess-analyzer/{__version__} (+{PROJECT_URL})"

TIMEOUT_S = 15.0
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 60 * 1024 * 1024
# Commits récents examinés pour trouver le dernier dont les tests ont réussi.
RECENT_COMMITS = 10
FIRST_CHECK_DELAY_S = 30
CHECK_INTERVAL_S = 30 * 60
PIP_TIMEOUT_S = 30 * 60
STOCKFISH_TIMEOUT_S = 10 * 60
SMOKE_TIMEOUT_S = 120
# Attente des tests GitHub à la première installation (commit tout juste poussé).
INSTALL_WAIT_S = 20 * 60
INSTALL_POLL_S = 30
LOG_MAX_LINES = 500
SHORT = 12

STATE_FILE = "install.json"
PROGRAM = "chess-analyzer"
TITLE = "Analyseur d'échecs"

# fetch(url, en-têtes, taille maximale) -> octets ; run(commande, environnement, délai) ->
# (code de retour, sortie). Remplaçables dans les tests.
Fetch = Callable[[str, dict[str, str], int], bytes]
Runner = Callable[[Sequence[str], dict[str, str], float], tuple[int, str]]


class UpdateError(Exception):
    """Échec d'une étape (réseau, archive, dépendances, test de démarrage), dit en français."""


# --- Accès à GitHub ---------------------------------------------------------------------


def http_get(url: str, headers: dict[str, str], max_bytes: int) -> bytes:
    """GET HTTPS avec un délai court et une taille plafonnée ; `UpdateError` sinon."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            data: bytes = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise UpdateError("GitHub limite les requêtes, nouvel essai plus tard") from exc
        raise UpdateError(f"GitHub a répondu {exc.code} ({url})") from exc
    # URLError, délai dépassé, adresse invalide, connexion coupée pendant la réponse
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise UpdateError(f"GitHub injoignable ({exc})") from exc
    if len(data) > max_bytes:
        raise UpdateError(f"réponse trop grosse ({url})")
    return data


@dataclass(frozen=True, slots=True)
class Target:
    """Résultat de la recherche d'une mise à jour : `sha` à installer (le plus récent dont les
    tests ont réussi), ou `None` ; `waiting` : un commit plus récent attend ses tests ;
    `failed` : un commit plus récent a échoué à ses tests."""

    sha: str | None
    waiting: bool = False
    failed: bool = False


@dataclass
class GitHub:
    """Le dépôt sur GitHub : derniers commits, état de leurs tests, nouveautés, archives."""

    repo: str = REPO
    fetch: Fetch = http_get
    api: str = API_URL
    archive: str = ARCHIVE_URL

    @classmethod
    def default(cls) -> "GitHub":
        server = os.environ.get(SERVER_ENV, "").rstrip("/")
        return cls(api=server, archive=server) if server else cls()

    def _json(self, path: str) -> Any:
        data = self.fetch(
            f"{self.api}{path}", {"Accept": "application/vnd.github+json"}, MAX_JSON_BYTES
        )
        try:
            return json.loads(data)
        except ValueError as exc:
            raise UpdateError(f"réponse illisible de GitHub ({path})") from exc

    def recent_commits(self, branch: str = BRANCH) -> list[str]:
        """Identifiants des derniers commits de `branch`, du plus récent au plus ancien."""
        data = self._json(f"/repos/{self.repo}/commits?sha={branch}&per_page={RECENT_COMMITS}")
        try:
            return [str(commit["sha"]) for commit in data]
        except (KeyError, TypeError) as exc:
            raise UpdateError("liste des commits illisible") from exc

    def tests_state(self, sha: str) -> str:
        """`success`, `failure`, `pending` (en cours) ou `missing` (pas de tests pour ce
        commit : GitHub ne teste que le dernier commit de chaque envoi)."""
        data = self._json(f"/repos/{self.repo}/commits/{sha}/check-runs?check_name={CHECK_NAME}")
        runs = data.get("check_runs", []) if isinstance(data, dict) else []
        if not runs:
            return "missing"
        if any(run.get("status") != "completed" for run in runs):
            return "pending"
        if all(run.get("conclusion") == "success" for run in runs):
            return "success"
        return "failure"

    def latest_green(self, stop: Sequence[str | None] = (), branch: str = BRANCH) -> Target:
        """Le commit le plus récent dont les tests ont réussi, plus récent que ceux de `stop`
        (version installée, version écartée par un retour arrière)."""
        waiting = failed = False
        for sha in self.recent_commits(branch):
            if sha in stop:
                break
            state = self.tests_state(sha)
            if state == "success":
                return Target(sha, waiting, failed)
            waiting = waiting or state == "pending"
            failed = failed or state == "failure"
        return Target(None, waiting, failed)

    def titles(self, old: str, new: str) -> list[str]:
        """Titres des commits entre `old` et `new` (nouveautés à afficher), `[]` en cas d'échec."""
        try:
            data = self._json(f"/repos/{self.repo}/compare/{old}...{new}")
            commits = data.get("commits", []) if isinstance(data, dict) else []
            titles = [str(c["commit"]["message"]).splitlines()[0] for c in commits]
        except (UpdateError, KeyError, TypeError, IndexError):
            return []
        return titles[::-1][:20]  # le plus récent d'abord

    def archive_bytes(self, sha: str) -> bytes:
        """Archive `.tar.gz` du dépôt au commit `sha` (fichiers suivis seulement)."""
        return self.fetch(f"{self.archive}/{self.repo}/tar.gz/{sha}", {}, MAX_ARCHIVE_BYTES)


# --- Emplacements et état ---------------------------------------------------------------


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def default_root() -> Path:
    """Dossier d'installation : `$XDG_DATA_HOME/chess_analyzer/app`."""
    return data_home() / "chess_analyzer" / "app"


def installed_root(module_file: str | Path | None = None) -> Path | None:
    """Dossier d'installation si ce code tourne depuis une installation
    (`…/app/releases/<sha>/src/chess_analyzer/update.py`), sinon `None`."""
    here = Path(module_file or __file__).resolve()
    if len(here.parents) < 5:
        return None
    release = here.parents[2]
    root = release.parent.parent
    if release.parent.name == "releases" and (root / STATE_FILE).is_file():
        return root
    return None


def running_release(module_file: str | Path | None = None) -> str | None:
    """Nom du dossier de la version en cours d'exécution (`<sha12>`), `None` hors installation."""
    if installed_root(module_file) is None:
        return None
    return Path(module_file or __file__).resolve().parents[2].name


def load_state(root: Path) -> dict[str, Any]:
    try:
        state = json.loads((root / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(root: Path, state: dict[str, Any]) -> None:
    """Écriture atomique (fichier temporaire puis renommage)."""
    tmp = root / f"{STATE_FILE}.tmp"
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, root / STATE_FILE)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def log(root: Path, message: str) -> None:
    """Ajoute une ligne datée à `update.log` (les `LOG_MAX_LINES` dernières sont gardées)."""
    path = root / "update.log"
    try:
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        lines.append(f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S} {message}")
        path.write_text("\n".join(lines[-LOG_MAX_LINES:]) + "\n", encoding="utf-8")
    except OSError:
        pass


@contextlib.contextmanager
def locked(root: Path) -> Iterator[None]:
    """Une seule installation ou mise à jour à la fois (deux fenêtres ouvertes…)."""
    root.mkdir(parents=True, exist_ok=True)
    with open(root / "update.lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UpdateError("une autre mise à jour est en cours") from exc
        yield


# --- Préparation d'une version ----------------------------------------------------------


def subprocess_runner(cmd: Sequence[str], env: dict[str, str], timeout: float) -> tuple[int, str]:
    """Lance une commande ; (code de retour, sortie standard et d'erreur)."""
    try:
        result = subprocess.run(
            list(cmd), env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return result.returncode, result.stdout + result.stderr


def release_env(release: Path) -> dict[str, str]:
    """Environnement d'une commande lancée avec le code de `release` (et pas celui de la
    session en cours, que le lanceur a mis dans PYTHONPATH)."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(release / "src")
    env.pop("PYTHONHOME", None)
    return env


def _call(run: Runner, cmd: Sequence[str], env: dict[str, str], timeout: float, what: str) -> str:
    code, output = run(cmd, env, timeout)
    if code != 0:
        tail = "\n".join(output.strip().splitlines()[-6:])
        raise UpdateError(f"{what} : échec" + (f"\n{tail}" if tail else ""))
    return output


def unpack(data: bytes, releases: Path, sha: str, protected: Sequence[str] = ()) -> Path:
    """Dépaquette l'archive dans `releases/<sha12>` (dossier temporaire puis renommage).
    `protected` : dossiers à ne jamais remplacer (version en cours d'exécution)."""
    short = sha[:SHORT]
    final = releases / short
    if short in protected:
        raise UpdateError(f"la version {short} est en cours d'exécution")
    releases.mkdir(parents=True, exist_ok=True)
    part = releases / f"{short}.part"
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir()
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            tar.extractall(part, filter="data")  # refuse chemins absolus, « .. », fichiers spéciaux
        tops = [p for p in part.iterdir() if p.is_dir()]
        if len(tops) != 1 or not (tops[0] / "src" / "chess_analyzer" / "__init__.py").is_file():
            raise UpdateError("archive inattendue (pas de src/chess_analyzer)")
        shutil.rmtree(final, ignore_errors=True)
        tops[0].rename(final)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise UpdateError(f"archive illisible ({exc})") from exc
    finally:
        shutil.rmtree(part, ignore_errors=True)
    return final


def read_dependencies(release: Path) -> list[str]:
    """Dépendances (`project.dependencies`) du `pyproject.toml` de la version."""
    try:
        project = tomllib.loads((release / "pyproject.toml").read_text(encoding="utf-8"))
        return [str(d) for d in project["project"]["dependencies"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UpdateError(f"pyproject.toml illisible ({exc})") from exc


def venv_python(root: Path) -> Path:
    return root / "venv" / "bin" / "python"


def install_dependencies(root: Path, release: Path, deps: Sequence[str], run: Runner) -> None:
    cmd = [str(venv_python(root)), "-m", "pip", "install", "--disable-pip-version-check"]
    cmd += ["--upgrade-strategy", "only-if-needed", *deps]
    _call(run, cmd, release_env(release), PIP_TIMEOUT_S, "installation des dépendances")


def check_release(root: Path, release: Path, run: Runner) -> None:
    """Stockfish de la version (téléchargé seulement si sa version épinglée manque), puis test
    de démarrage : `--version` et import de l'API (tous les modules du cœur)."""
    python = str(venv_python(root))
    env = release_env(release)
    stockfish = [python, "-m", "chess_analyzer.analysis.stockfish_install"]
    _call(run, stockfish, env, STOCKFISH_TIMEOUT_S, "installation de Stockfish")
    _call(run, [python, "-m", "chess_analyzer", "--version"], env, SMOKE_TIMEOUT_S, "démarrage")
    imports = [python, "-c", "import chess_analyzer.ui.api"]
    _call(run, imports, env, SMOKE_TIMEOUT_S, "test de démarrage")


def current_release(root: Path) -> str | None:
    try:
        return Path(os.readlink(root / "current")).name
    except OSError:
        return None


def switch(root: Path, short: str) -> None:
    """Bascule `current` vers `releases/<short>` de façon atomique (lien relatif)."""
    tmp = root / "current.new"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(Path("releases") / short)
    os.replace(tmp, root / "current")


def prune(root: Path, keep: Sequence[str | None]) -> None:
    """Efface les versions dépaquetées qui ne servent plus (active, précédente et en cours
    d'exécution gardées)."""
    releases = root / "releases"
    if not releases.is_dir():
        return
    for release in releases.iterdir():
        if release.is_dir() and release.name not in keep:
            shutil.rmtree(release, ignore_errors=True)


def install_release(
    root: Path,
    github: GitHub,
    sha: str,
    run: Runner,
    running: str | None,
    *,
    force_deps: bool = False,
) -> list[str]:
    """Télécharge et prépare la version `sha`, puis bascule dessus. Renvoie les nouveautés
    (titres des commits depuis la version précédente). `UpdateError` : rien n'a basculé."""
    state = load_state(root)
    old: str | None = state.get("current")
    log(root, f"préparation de {sha[:SHORT]}")
    release = unpack(github.archive_bytes(sha), root / "releases", sha, protected=[running or ""])
    try:
        deps = read_dependencies(release)
        if force_deps or deps != state.get("dependencies"):
            log(root, "installation des dépendances")
            install_dependencies(root, release, deps, run)
        check_release(root, release, run)
    except UpdateError:
        if release.name not in (
            running,
            (old or "")[:SHORT],
            (state.get("previous") or "")[:SHORT],
        ):
            shutil.rmtree(release, ignore_errors=True)
        raise
    switch(root, release.name)
    titles = github.titles(old, sha) if old else []
    state.update(
        repo=github.repo,
        branch=BRANCH,
        current=sha,
        previous=old,
        dependencies=deps,
        installed_at=_now(),
        last_error=None,
        held=None,  # une version plus récente que celle écartée par un retour arrière
        notes={"from": old, "to": sha, "titles": titles, "shown": False} if old else None,
    )
    save_state(root, state)
    prune(root, [sha[:SHORT], (old or "")[:SHORT], running])
    write_launchers(root)
    log(root, f"version {sha[:SHORT]} installée")
    return titles


# --- Vérification périodique (dans l'application) --------------------------------------


@dataclass
class Status:
    """État de la mise à jour pour la barre d'état. `state` : `up_to_date`, `waiting` (tests en
    cours sur GitHub), `offline` (GitHub injoignable : nouvel essai plus tard), `tests_failed`,
    `error` (préparation en échec), `ready` (installée, active au prochain lancement) ou
    `updated` (nouveautés de la version lancée, une fois)."""

    state: str
    message: str = ""
    current: str | None = None
    titles: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "message": self.message,
            "current": self.current[:7] if self.current else None,
            "titles": self.titles,
        }


def _modifications(n: int) -> str:
    return f"{n} modification{'s' if n > 1 else ''}"


def check_once(
    root: Path,
    github: GitHub,
    run: Runner,
    running: str | None,
    on_install: Callable[[str], None] | None = None,
) -> Status:
    """Cherche et installe la mise à jour, sans jamais lever d'exception. `on_install(sha)` est
    appelé quand une version est trouvée, avant de l'installer (une à quelques minutes)."""
    state = load_state(root)
    current: str | None = state.get("current")
    notes = state.get("notes") or {}
    if running and current and running != current[:SHORT]:
        # Déjà préparée pendant cette session : rien de plus avant le redémarrage.
        titles = list(notes.get("titles", []))
        return Status("ready", _ready_message(titles), current, titles)
    state["last_check"] = _now()
    save_state(root, state)
    try:
        target = github.latest_green(stop=[current, state.get("held")])
    except UpdateError as exc:  # hors ligne, GitHub indisponible : silencieux, nouvel essai
        return Status("offline", f"Mise à jour : {exc}", current)
    if target.sha is None:
        if target.failed:
            message = "Les tests du dernier commit ont échoué sur GitHub : version actuelle gardée."
            return Status("tests_failed", message, current)
        if target.waiting:
            return Status("waiting", "Tests en cours sur GitHub.", current)
        return Status("up_to_date", "", current)
    if on_install is not None:
        on_install(target.sha)
    try:
        with locked(root):
            titles = install_release(root, github, target.sha, run, running)
    except UpdateError as exc:
        state = load_state(root)
        state["last_error"] = str(exc)
        save_state(root, state)
        log(root, f"échec : {exc}")
        return Status("error", f"Mise à jour impossible : {exc}", current)
    return Status("ready", _ready_message(titles), target.sha, titles)


def _ready_message(titles: Sequence[str]) -> str:
    what = _modifications(len(titles)) if titles else "nouvelle version"
    return f"Mise à jour installée ({what}) : active au prochain lancement."


def take_notes(root: Path, running: str | None) -> Status | None:
    """Nouveautés de la version lancée, une seule fois après une mise à jour."""
    state = load_state(root)
    notes = state.get("notes") or {}
    if (
        not notes
        or notes.get("shown")
        or not running
        or str(notes.get("to", ""))[:SHORT] != running
    ):
        return None
    notes["shown"] = True
    save_state(root, state)
    titles = list(notes.get("titles", []))
    what = _modifications(len(titles)) if titles else "nouvelle version"
    return Status("updated", f"Mis à jour ({what}).", state.get("current"), titles)


# --- Retour arrière ---------------------------------------------------------------------


def database_path() -> Path:
    """Même emplacement que `storage.database.default_db_path` (sans l'importer)."""
    return data_home() / "chess_analyzer" / "games.sqlite"


def _schema_of(root: Path, release: Path, run: Runner) -> int:
    code = "from chess_analyzer.storage.database import SCHEMA_VERSION; print(SCHEMA_VERSION)"
    output = _call(
        run, [str(venv_python(root)), "-c", code], release_env(release), SMOKE_TIMEOUT_S, "schéma"
    )
    try:
        return int(output.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise UpdateError("version du schéma illisible") from exc


def restore_database(db: Path, schema: int) -> str:
    """Si la base est plus récente que `schema`, remet la copie faite avant sa migration
    (la base actuelle est gardée à côté). Renvoie ce qui a été fait."""
    if not db.exists():
        return ""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        version = int(con.execute("PRAGMA user_version").fetchone()[0])
    finally:
        con.close()
    if version <= schema:
        return ""
    backup = db.with_name(f"{db.name}.v{schema}.bak")
    if not backup.exists():
        raise UpdateError(
            f"la base est en version {version} et aucune copie en version {schema} n'existe"
        )
    kept = db.with_name(f"{db.name}.v{version}.avant-retour")
    source, target = sqlite3.connect(db), sqlite3.connect(kept)
    try:
        source.backup(target)  # journal WAL compris
    finally:
        source.close()
        target.close()
    for suffix in ("", "-wal", "-shm"):
        db.with_name(db.name + suffix).unlink(missing_ok=True)
    shutil.copy2(backup, db)
    return f"Base remise en version {schema} ; la base récente est gardée dans {kept.name}."


def rollback(root: Path, run: Runner) -> str:
    """Revient à la version précédente, qui ne sera pas remplacée par la version écartée
    (`held`) ; seul un commit plus récent sera installé. À lancer application fermée."""
    with locked(root):
        state = load_state(root)
        previous, current = state.get("previous"), state.get("current")
        release = root / "releases" / str(previous or "")[:SHORT]
        if not previous or not release.is_dir():
            raise UpdateError("aucune version précédente n'est gardée")
        message = restore_database(database_path(), _schema_of(root, release, run))
        switch(root, release.name)
        state.update(
            current=previous,
            previous=current,
            held=current,
            dependencies=read_dependencies(release),
            notes=None,
            installed_at=_now(),
        )
        save_state(root, state)
        write_launchers(root)
        log(root, f"retour à {release.name} (version {str(current)[:SHORT]} écartée)")
    return " ".join(m for m in (f"Retour à la version {release.name[:7]}.", message) if m)


# --- Installation : lanceur, menu, icône, désinstallation -------------------------------


def launcher_path() -> Path:
    return Path.home() / ".local" / "bin" / PROGRAM


def desktop_entry_path() -> Path:
    return data_home() / "applications" / f"{PROGRAM}.desktop"


def icon_path() -> Path:
    return data_home() / "icons" / "hicolor" / "256x256" / "apps" / f"{PROGRAM}.png"


def desktop_folder() -> Path | None:
    """Dossier du Bureau (`xdg-user-dir DESKTOP`), `None` s'il n'existe pas."""
    try:
        out = subprocess.run(
            ["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5, check=False
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    for candidate in (out, str(Path.home() / "Bureau"), str(Path.home() / "Desktop")):
        if candidate and Path(candidate).is_dir() and Path(candidate) != Path.home():
            return Path(candidate)
    return None


def launcher_script(root: Path) -> str:
    return f"""#!/bin/sh
# Lanceur de l'{TITLE} (écrit par l'installation, réécrit à chaque mise à jour).
# La version active est résolue ici : la session garde la sienne même si une mise à jour
# bascule `current` pendant qu'elle tourne.
APP="{root}"
RELEASE="$(readlink -f "$APP/current")" || exit 1
export PYTHONPATH="$RELEASE/src"
exec "$APP/venv/bin/python" -m chess_analyzer "$@"
"""


def desktop_entry(launcher: Path, icon: Path) -> str:
    return f"""[Desktop Entry]
Type=Application
Version=1.0
Name={TITLE}
Comment=Analyse des parties Lichess et Chess.com avec Stockfish
Exec={launcher}
Icon={icon}
Terminal=false
Categories=Game;BoardGame;
Keywords=échecs;chess;stockfish;lichess;
StartupNotify=true
StartupWMClass={PROGRAM}
"""


def uninstall_script(root: Path, files: Sequence[Path]) -> str:
    data = root.parent
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "chess_analyzer"
    rm_files = "\n".join(f'rm -f "{f}"' for f in files)
    clear_keys = (
        "from chess_analyzer.config.secrets import PROVIDERS, KeyringStore\n"
        "s = KeyringStore()\n"
        "for p in PROVIDERS:\n"
        "    s.delete(p.id)\n"
    )
    return f"""#!/bin/bash
# Désinstallation de l'{TITLE}.
set -u
APP="{root}"
echo "Désinstallation de l'{TITLE}."
read -rp "Effacer aussi tes parties, Stockfish, les voix, les réglages et les clés API ? [o/N] " ans
if [[ "${{ans:-n}}" =~ ^[oOyY] ]]; then
    RELEASE="$(readlink -f "$APP/current")"
    PYTHONPATH="$RELEASE/src" "$APP/venv/bin/python" -c '{clear_keys}' 2>/dev/null \\
        && echo "Clés API effacées du trousseau."
    rm -rf "{data}" "{config}"
    echo "Parties, Stockfish, voix et réglages effacés."
else
    rm -rf "$APP"
    echo "Parties et réglages gardés dans {data} et {config}."
fi
{rm_files}
command -v update-desktop-database >/dev/null && update-desktop-database "{desktop_entry_path().parent}" 2>/dev/null
echo "{TITLE} désinstallé."
"""


def write_launchers(root: Path, desktop: Path | None = None) -> list[Path]:
    """Lanceur, entrée du menu, icône (copiée depuis la version active), raccourci sur le
    Bureau (si `desktop`) et `uninstall.sh`. Renvoie les fichiers écrits hors de `root`."""
    release = root / "current"
    launcher, entry, icon = launcher_path(), desktop_entry_path(), icon_path()
    for path in (launcher, entry, icon):
        path.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(launcher_script(root), encoding="utf-8")
    launcher.chmod(0o755)
    shutil.copyfile(release / "src" / "chess_analyzer" / "ui" / "web" / "img" / "icon.png", icon)
    entry.write_text(desktop_entry(launcher, icon), encoding="utf-8")
    files = [launcher, entry, icon]
    shortcut = desktop / f"{PROGRAM}.desktop" if desktop else None
    if shortcut is None:
        # Mise à jour : le raccourci du Bureau existant est réécrit (adresse du lanceur).
        existing = desktop_folder()
        candidate = existing / f"{PROGRAM}.desktop" if existing else None
        shortcut = candidate if candidate and candidate.exists() else None
    if shortcut is not None:
        shortcut.write_text(desktop_entry(launcher, icon), encoding="utf-8")
        shortcut.chmod(0o755)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["gio", "set", str(shortcut), "metadata::trusted", "true"],
                capture_output=True,
                timeout=5,
                check=False,
            )
        files.append(shortcut)
    uninstall = root / "uninstall.sh"
    uninstall.write_text(uninstall_script(root, files), encoding="utf-8")
    uninstall.chmod(0o755)
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            ["update-desktop-database", str(entry.parent)],
            capture_output=True,
            timeout=10,
            check=False,
        )
    return files


def install(root: Path, github: GitHub, run: Runner, *, desktop: Path | None) -> str:
    """Première installation ou réparation : installe le dernier commit dont les tests ont
    réussi (en attendant les tests d'un commit tout juste poussé), puis les lanceurs."""
    if not venv_python(root).exists():
        raise UpdateError(f"environnement Python absent : {root / 'venv'} (lancer install.sh)")
    with locked(root):
        state = load_state(root)
        if not state:
            save_state(root, {"repo": github.repo, "branch": BRANCH, "created_at": _now()})
        current = state.get("current")
        deadline = time.monotonic() + INSTALL_WAIT_S
        while True:
            target = github.latest_green(stop=[current])
            if target.sha or current or not target.waiting or time.monotonic() > deadline:
                break
            print("Tests en cours sur GitHub pour le dernier commit : attente…", flush=True)
            time.sleep(INSTALL_POLL_S)
        if target.sha:
            print(f"Installation de la version {target.sha[:7]}…", flush=True)
            install_release(root, github, target.sha, run, None, force_deps=True)
        elif current:
            print("Déjà à jour : réparation (dépendances, Stockfish, lanceurs)…", flush=True)
            release = root / "current"
            install_dependencies(root, release, read_dependencies(release), run)
            check_release(root, release, run)
        elif target.failed:
            raise UpdateError(
                "les tests du dernier commit ont échoué sur GitHub : réessaie plus tard"
            )
        else:
            raise UpdateError("aucun commit testé avec succès sur GitHub pour l'instant")
        files = write_launchers(root, desktop)
    lines = [f"{TITLE} installé dans {root}."] + [f"  {f}" for f in files]
    return "\n".join(lines)


def version_text(module_file: str | Path | None = None) -> str:
    """« v1.0.1 (commit a1b2c3d du 30/11/2026) » une fois installé, sinon « v1.0.1 »."""
    root = installed_root(module_file)
    state = load_state(root) if root else {}
    sha, when = state.get("current"), state.get("installed_at")
    if not sha:
        return f"v{__version__}"
    try:
        date = datetime.fromisoformat(str(when)).astimezone().strftime(" du %d/%m/%Y")
    except ValueError:
        date = ""
    return f"v{__version__} (commit {sha[:7]}{date})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=f"{PROGRAM}-update", description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true", help="installer ou réparer")
    group.add_argument("--check", action="store_true", help="chercher et installer une mise à jour")
    group.add_argument("--rollback", action="store_true", help="revenir à la version précédente")
    group.add_argument("--status", action="store_true", help="afficher la version installée")
    parser.add_argument("--no-desktop", action="store_true", help="sans raccourci sur le Bureau")
    args = parser.parse_args(argv)

    root = installed_root()
    if args.install:
        root = root or default_root()
        try:
            desktop = None if args.no_desktop else desktop_folder()
            print(install(root, GitHub.default(), subprocess_runner, desktop=desktop))
        except UpdateError as exc:
            print(f"Erreur : {exc}", file=sys.stderr)
            return 1
        return 0
    if root is None:
        print("Ce programme n'est pas lancé depuis une installation (dépôt de développement).")
        return 1
    if args.status:
        state = load_state(root)
        print(f"{TITLE} {version_text()}")
        print(f"Dossier : {root}")
        if state.get("previous"):
            print(f"Version précédente gardée : {str(state['previous'])[:7]}")
        if state.get("held"):
            print(f"Version écartée par un retour arrière : {str(state['held'])[:7]}")
        if state.get("last_error"):
            print(f"Dernière erreur : {state['last_error']}")
        return 0
    if args.rollback:
        try:
            print(rollback(root, subprocess_runner))
        except UpdateError as exc:
            print(f"Erreur : {exc}", file=sys.stderr)
            return 1
        return 0
    status = check_once(root, GitHub.default(), subprocess_runner, running_release())
    if status.state == "up_to_date":
        print("Déjà à jour.")
    else:
        print(status.message)
        for title in status.titles:
            print(f"  • {title}")
    return 1 if status.state == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
