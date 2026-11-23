"""Tests de l'installateur de Stockfish, sans réseau.

Une fausse archive (script shell à la place du binaire) est servie par `respx`,
et la table des empreintes est remplacée par celle de cette archive.
"""

import hashlib
import io
import os
import tarfile
from pathlib import Path

import httpx
import pytest
import respx

from chess_analyzer.analysis import stockfish_install as inst
from chess_analyzer.analysis.stockfish_install import (
    InstallError,
    StockfishAsset,
    install_stockfish,
    installed_stockfish,
)

EXE = "stockfish-test-universal"
ARCHIVE = "stockfish-test-universal.tar.gz"
URL = inst.DOWNLOAD_URL.format(tag=inst.RELEASE_TAG, name=ARCHIVE)


def make_archive(extra: dict[str, bytes] | None = None) -> bytes:
    """Archive au format officiel : dossier `stockfish/` avec l'exécutable et la licence."""
    files = {
        f"stockfish/{EXE}": b"#!/bin/sh\necho Stockfish test\n",
        "stockfish/Copying.txt": b"GNU GENERAL PUBLIC LICENSE",
        **(extra or {}),
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644  # non exécutable : l'installateur doit ajouter le droit
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def archive() -> bytes:
    return make_archive()


@pytest.fixture(autouse=True)
def fake_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, archive: bytes) -> None:
    """Données dans `tmp_path` et table d'empreintes réduite à la fausse archive."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    sha = hashlib.sha256(archive).hexdigest()
    asset = StockfishAsset(ARCHIVE, sha, EXE)
    monkeypatch.setattr(inst, "current_asset", lambda: asset)


def test_install_downloads_verifies_and_extracts(tmp_path: Path, archive: bytes) -> None:
    """Installation complète : exécutable présent, exécutable et licence conservée."""
    progress: list[tuple[int, int | None]] = []
    with respx.mock() as router:
        router.get(URL).respond(200, content=archive)
        path = install_stockfish(on_progress=lambda r, t: progress.append((r, t)))

    expected = tmp_path / "chess_analyzer" / "engines" / "stockfish-19" / EXE
    assert path == expected
    assert os.access(path, os.X_OK)
    assert (path.parent / "Copying.txt").is_file()
    assert installed_stockfish() == expected
    assert progress[-1] == (len(archive), len(archive))
    # Aucun fichier temporaire ne reste à côté de l'installation.
    assert [p.name for p in (tmp_path / "chess_analyzer" / "engines").iterdir()] == ["stockfish-19"]


def test_already_installed_skips_download(archive: bytes) -> None:
    """Déjà installé : pas de nouveau téléchargement, sauf avec `force=True`."""
    with respx.mock() as router:
        route = router.get(URL).respond(200, content=archive)
        first = install_stockfish()
        assert install_stockfish() == first
        assert route.call_count == 1
        assert install_stockfish(force=True) == first
        assert route.call_count == 2


def test_wrong_checksum_installs_nothing(archive: bytes) -> None:
    """Empreinte incorrecte : erreur et rien d'installé."""
    with respx.mock() as router:
        router.get(URL).respond(200, content=archive + b"modifie")
        with pytest.raises(InstallError, match="empreinte"):
            install_stockfish()
    assert installed_stockfish() is None


def test_failed_reinstall_keeps_previous_version(archive: bytes) -> None:
    """Une réinstallation qui échoue ne supprime pas la version déjà en place."""
    with respx.mock() as router:
        router.get(URL).mock(
            side_effect=[
                httpx.Response(200, content=archive),
                httpx.Response(200, content=b"corrompu"),
            ]
        )
        path = install_stockfish()
        with pytest.raises(InstallError):
            install_stockfish(force=True)
    assert installed_stockfish() == path


def test_http_error() -> None:
    """Erreur HTTP : `InstallError` avec le code."""
    with respx.mock() as router:
        router.get(URL).respond(404)
        with pytest.raises(InstallError, match="404"):
            install_stockfish()


def test_network_error() -> None:
    """Erreur réseau : `InstallError`."""
    with respx.mock() as router:
        router.get(URL).mock(side_effect=httpx.ConnectError("pas de réseau"))
        with pytest.raises(InstallError, match="impossible"):
            install_stockfish()


def test_follows_github_redirect(archive: bytes) -> None:
    """GitHub redirige vers son stockage : la redirection est suivie."""
    storage = "https://release-assets.githubusercontent.com/fichier"
    with respx.mock() as router:
        router.get(URL).respond(302, headers={"Location": storage})
        router.get(storage).respond(200, content=archive)
        assert install_stockfish().name == EXE


def test_dangerous_archive_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Une archive qui tente d'écrire hors du dossier est refusée."""
    bad = make_archive({"../../evil.sh": b"rm -rf /"})
    asset = StockfishAsset(ARCHIVE, hashlib.sha256(bad).hexdigest(), EXE)
    monkeypatch.setattr(inst, "current_asset", lambda: asset)
    with respx.mock() as router:
        router.get(URL).respond(200, content=bad)
        with pytest.raises(InstallError, match="invalide"):
            install_stockfish()


def test_unsupported_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plateforme sans binaire officiel : message clair, et `installed_stockfish` vaut None."""
    monkeypatch.undo()  # revient au vrai `current_asset`
    monkeypatch.setattr(inst.platform, "system", lambda: "Plan9")
    monkeypatch.setattr(inst.platform, "machine", lambda: "mips")
    with pytest.raises(InstallError, match="Plan9 mips"):
        inst.current_asset()
    assert installed_stockfish() is None


def test_real_table_covers_this_machine() -> None:
    """La vraie table connaît les plateformes principales, avec des empreintes valides."""
    for (system, machine), asset in inst.ASSETS.items():
        assert system in {"Linux", "Windows", "Darwin"}, machine
        assert len(asset.sha256) == 64
        assert asset.archive.startswith("stockfish-")
