"""Tests de `downloads.py` (réseau simulé par respx)."""

import hashlib
from pathlib import Path

import httpx
import pytest
import respx

from chess_analyzer.downloads import DownloadError, check_sha256, download_file, sha256_of

URL = "https://example.org/fichier.bin"


def test_download_reports_progress(tmp_path: Path) -> None:
    content = b"x" * 200_000
    seen: list[tuple[int, int | None]] = []
    with respx.mock() as router:
        router.get(URL).mock(return_value=httpx.Response(200, content=content))
        download_file(URL, tmp_path / "f", lambda r, t: seen.append((r, t)))
    assert (tmp_path / "f").read_bytes() == content
    assert seen[-1] == (len(content), len(content))


def test_download_http_error(tmp_path: Path) -> None:
    with respx.mock() as router:
        router.get(URL).mock(return_value=httpx.Response(404))
        with pytest.raises(DownloadError, match="de la voix impossible : HTTP 404"):
            download_file(URL, tmp_path / "f", what="de la voix")


def test_download_network_error(tmp_path: Path) -> None:
    with respx.mock() as router:
        router.get(URL).mock(side_effect=httpx.ConnectError("pas de réseau"))
        with pytest.raises(DownloadError, match="impossible"):
            download_file(URL, tmp_path / "f")


def test_check_sha256(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"contenu")
    expected = hashlib.sha256(b"contenu").hexdigest()
    assert sha256_of(path) == expected
    check_sha256(path, expected)
    with pytest.raises(DownloadError, match="empreinte"):
        check_sha256(path, "0" * 64)
