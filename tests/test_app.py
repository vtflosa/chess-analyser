"""Tests du point d'entrée de l'application."""

import subprocess
import sys

import pytest

from chess_analyzer import __version__
from chess_analyzer.app import main


def test_main_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    """`main()` affiche le nom et la version, et renvoie 0."""
    assert main([]) == 0
    assert f"v{__version__}" in capsys.readouterr().out


def test_module_entry_point() -> None:
    """`python -m chess_analyzer` se termine sans erreur."""
    result = subprocess.run(
        [sys.executable, "-m", "chess_analyzer"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert "Analyseur de parties d'échecs" in result.stdout
