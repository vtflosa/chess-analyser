"""Téléchargement et installation d'une version **épinglée** de Stockfish.

Pourquoi une version fixe plutôt que « la dernière » : les évaluations (et donc les
précisions et les catégories des coups) changent d'une version à l'autre, et les noms
des fichiers publiés aussi (ils ont changé entre Stockfish 18 et 19). Passer à une
nouvelle version = mettre à jour les constantes ci-dessous après l'avoir testée.

Le binaire officiel est téléchargé depuis GitHub, son empreinte SHA-256 est vérifiée,
puis l'archive est extraite dans `engines_dir()/stockfish-<version>/` (licence GPL
`Copying.txt` comprise). Aucun droit administrateur n'est nécessaire.

Test manuel :

    python -m chess_analyzer.analysis.stockfish_install [--force]
"""

import argparse
import hashlib
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from chess_analyzer.sources.base import DEFAULT_USER_AGENT

STOCKFISH_VERSION = "19"
RELEASE_TAG = "sf_19"
DOWNLOAD_URL = "https://github.com/official-stockfish/Stockfish/releases/download/{tag}/{name}"


@dataclass(frozen=True, slots=True)
class StockfishAsset:
    """Archive officielle pour une plateforme : nom, empreinte et exécutable contenu."""

    archive: str
    sha256: str
    executable: str


# Empreintes publiées par GitHub pour la release sf_19 (champ `digest` de l'API).
ASSETS: dict[tuple[str, str], StockfishAsset] = {
    ("Linux", "x86_64"): StockfishAsset(
        "stockfish-linux-x86-64-universal.tar.gz",
        "9defc0d4e55d49c65a6d042f3e571a39fcea499ade6dbe741b53b8c65e03611f",
        "stockfish-linux-x86-64-universal",
    ),
    ("Linux", "aarch64"): StockfishAsset(
        "stockfish-linux-arm64-universal.tar.gz",
        "fe26cfd1d9db4c8af3d21e24d9ff34cacb31c1f940085a7583da11796f2bac01",
        "stockfish-linux-arm64-universal",
    ),
    ("Windows", "AMD64"): StockfishAsset(
        "stockfish-windows-x86-64-universal.zip",
        "3c8bf1f9ea66a09350a40df4f632288285ac206d99f33ab5842c408fc30b48a7",
        "stockfish-windows-x86-64-universal.exe",
    ),
    ("Windows", "ARM64"): StockfishAsset(
        "stockfish-windows-arm64-universal.zip",
        "8372ad3f0d7276deb2c70f801f541ec7db463219fc6d9c7592864e542aa4f401",
        "stockfish-windows-arm64-universal.exe",
    ),
    ("Darwin", "x86_64"): StockfishAsset(
        "stockfish-macos-universal.tar.gz",
        "a1f0e3bcc5a6927a11fe6fc8e54a779754645f3c2bae2cf13420fd1957adaa77",
        "stockfish-macos-universal",
    ),
    ("Darwin", "arm64"): StockfishAsset(
        "stockfish-macos-universal.tar.gz",
        "a1f0e3bcc5a6927a11fe6fc8e54a779754645f3c2bae2cf13420fd1957adaa77",
        "stockfish-macos-universal",
    ),
}

# (octets reçus, taille totale ou None si inconnue)
ProgressCallback = Callable[[int, int | None], None]

_CHUNK = 1 << 16


class InstallError(Exception):
    """Échec de l'installation de Stockfish (plateforme, réseau, empreinte…)."""


def engines_dir() -> Path:
    """Dossier des moteurs : `$XDG_DATA_HOME/chess_analyzer/engines`.

    Soit `~/.local/share/chess_analyzer/engines` sous Linux Mint.
    """
    data_home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data_home) / "chess_analyzer" / "engines"


def install_dir() -> Path:
    """Dossier d'installation de la version épinglée."""
    return engines_dir() / f"stockfish-{STOCKFISH_VERSION}"


def current_asset() -> StockfishAsset:
    """Archive à télécharger pour la machine courante."""
    key = (platform.system(), platform.machine())
    asset = ASSETS.get(key)
    if asset is None:
        raise InstallError(
            f"Pas de binaire Stockfish officiel pour cette plateforme ({key[0]} {key[1]}). "
            "Installer Stockfish soi-même et indiquer son chemin dans les paramètres."
        )
    return asset


def installed_stockfish() -> Path | None:
    """Exécutable de la version épinglée s'il est déjà installé, sinon `None`."""
    try:
        asset = current_asset()
    except InstallError:
        return None
    path = install_dir() / asset.executable
    return path if path.is_file() and os.access(path, os.X_OK) else None


def install_stockfish(force: bool = False, on_progress: ProgressCallback | None = None) -> Path:
    """Télécharge, vérifie et installe la version épinglée. Renvoie le chemin de l'exécutable.

    Ne fait rien si elle est déjà installée, sauf avec `force=True`. En cas d'échec
    (réseau, empreinte incorrecte, archive invalide), rien n'est installé.
    """
    asset = current_asset()
    existing = installed_stockfish()
    if existing is not None and not force:
        return existing

    engines_dir().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=engines_dir(), prefix=".install-") as tmp:
        tmp_dir = Path(tmp)
        archive = tmp_dir / asset.archive
        _download(DOWNLOAD_URL.format(tag=RELEASE_TAG, name=asset.archive), archive, on_progress)
        _check_sha256(archive, asset.sha256)

        extracted = tmp_dir / "extrait"
        _extract(archive, extracted)
        executable = _find_executable(extracted, asset.executable)
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        # Remplacement d'une version existante, puis renommage (atomique sur le même disque).
        target = install_dir()
        if target.exists():
            shutil.rmtree(target)
        executable.parent.rename(target)

    path = target / asset.executable
    if not os.access(path, os.X_OK):  # pragma: no cover — garde-fou
        raise InstallError(f"Stockfish installé mais non exécutable : {path}")
    return path


def _download(url: str, dest: Path, on_progress: ProgressCallback | None) -> None:
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    try:
        with httpx.stream(
            "GET", url, headers=headers, follow_redirects=True, timeout=60.0
        ) as response:
            if response.is_error:
                raise InstallError(f"Téléchargement impossible : HTTP {response.status_code}")
            total = (
                int(response.headers["Content-Length"])
                if "Content-Length" in response.headers
                else None
            )
            received = 0
            with dest.open("wb") as f:
                for chunk in response.iter_bytes(_CHUNK):
                    f.write(chunk)
                    received += len(chunk)
                    if on_progress:
                        on_progress(received, total)
    except httpx.HTTPError as exc:
        raise InstallError(f"Téléchargement de Stockfish impossible : {exc}") from exc


def _check_sha256(path: Path, expected: str) -> None:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise InstallError(
            "L'empreinte du fichier téléchargé ne correspond pas : fichier corrompu "
            "ou modifié. Installation annulée."
        )


def _extract(archive: Path, dest: Path) -> None:
    try:
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                z.extractall(dest)  # zipfile neutralise déjà les chemins absolus et « .. »
        else:
            with tarfile.open(archive) as t:
                t.extractall(dest, filter="data")  # refuse liens et chemins dangereux
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as exc:
        raise InstallError(f"Archive Stockfish invalide : {exc}") from exc


def _find_executable(root: Path, name: str) -> Path:
    matches = [p for p in root.rglob(name) if p.is_file()]
    if len(matches) != 1:
        raise InstallError(f"Exécutable {name} introuvable dans l'archive")
    return matches[0]


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : installe Stockfish et affiche son chemin."""
    parser = argparse.ArgumentParser(
        description=f"Installe Stockfish {STOCKFISH_VERSION} (binaire officiel vérifié)."
    )
    parser.add_argument("--force", action="store_true", help="réinstaller même si présent")
    args = parser.parse_args(argv)

    existing = installed_stockfish()
    if existing and not args.force:
        print(f"Stockfish {STOCKFISH_VERSION} déjà installé : {existing}")
        return 0

    last_percent = -1

    def show_progress(received: int, total: int | None) -> None:
        nonlocal last_percent
        if total:
            percent = received * 100 // total
            if percent != last_percent and percent % 10 == 0:
                print(
                    f"  {percent} % ({received / 1e6:.0f} / {total / 1e6:.0f} Mo)", file=sys.stderr
                )
                last_percent = percent

    try:
        print(f"Téléchargement de Stockfish {STOCKFISH_VERSION}…", file=sys.stderr)
        path = install_stockfish(force=args.force, on_progress=show_progress)
    except InstallError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(f"Stockfish {STOCKFISH_VERSION} installé : {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
