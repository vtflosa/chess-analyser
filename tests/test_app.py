"""Tests du point d'entrée de l'application (sans ouvrir de fenêtre)."""

import subprocess
import sys
import types
from pathlib import Path
from typing import Any, Self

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


class FakeEvent:
    """Événement de pywebview : `+=` ajoute une fonction, appelée par `fire`."""

    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def __iadd__(self, handler: Any) -> Self:
        self.handlers.append(handler)
        return self

    def fire(self) -> None:
        for handler in self.handlers:
            assert handler() is not False  # `False` annulerait la fermeture


def test_nothing_is_published_to_a_closing_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publier vers une fenêtre fermée bloquait le thread pour toujours, et la fermeture avec
    lui ; une fois tout arrêté, le processus se termine sans attendre les autres threads."""
    from chess_analyzer import app
    from chess_analyzer.ui import api as api_module

    published: list[str] = []
    steps: list[str] = []

    class State:
        def __setattr__(self, key: str, value: Any) -> None:
            published.append(key)

    window = types.SimpleNamespace(
        state=State(), events=types.SimpleNamespace(closing=FakeEvent(), closed=FakeEvent())
    )
    apis: list[Any] = []
    init = api_module.Api.__init__

    def remember(self: Any, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **kwargs)
        apis.append(self)

    def start(*args: Any, **kwargs: Any) -> None:
        apis[0]._publish("speech", {})
        window.events.closing.fire()
        apis[0]._publish("live", {})
        window.events.closed.fire()

    shutdown = api_module.Api.shutdown
    monkeypatch.setattr(api_module.Api, "__init__", remember)
    monkeypatch.setattr(
        api_module.Api, "shutdown", lambda self: (steps.append("arrêt"), shutdown(self))[1]
    )
    monkeypatch.setattr(app, "leave", lambda: steps.append("fin"))
    monkeypatch.setitem(
        sys.modules,
        "webview",
        types.SimpleNamespace(create_window=lambda *a, **k: window, start=start),
    )
    glib = types.SimpleNamespace(set_prgname=lambda name: None)
    monkeypatch.setitem(sys.modules, "gi", types.ModuleType("gi"))
    monkeypatch.setitem(sys.modules, "gi.repository", types.SimpleNamespace(GLib=glib))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    assert main(["--db", str(tmp_path / "games.sqlite")]) == 0
    assert published == ["speech"]
    assert "arrêt" in steps and steps[-1] == "fin"
