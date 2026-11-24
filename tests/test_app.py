"""Tests du point d'entrée de l'application (sans ouvrir de fenêtre)."""

import subprocess
import sys

import pytest

from chess_analyzer import __version__
from chess_analyzer.app import WEB_DIR, main


def test_version_option(capsys: pytest.CaptureFixture[str]) -> None:
    """`--version` affiche la version et renvoie 0, sans ouvrir de fenêtre."""
    assert main(["--version"]) == 0
    assert f"v{__version__}" in capsys.readouterr().out


def test_module_entry_point() -> None:
    """`python -m chess_analyzer --version` se termine sans erreur."""
    result = subprocess.run(
        [sys.executable, "-m", "chess_analyzer", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "Analyseur d'échecs" in result.stdout


def test_web_files_are_present() -> None:
    """Les pages web et chessground sont livrés avec le paquet."""
    for name in (
        "index.html",
        "css/app.css",
        "js/main.js",
        "js/mock-data.js",
        "vendor/chessground/chessground.min.js",
        "vendor/chessground/LICENSE",
    ):
        assert (WEB_DIR / name).is_file(), name
