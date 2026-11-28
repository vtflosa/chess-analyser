"""Fichiers générés par les outils de `tools/` : à jour avec leur script."""

import importlib.util
import io
import sys
import wave
from pathlib import Path
from types import ModuleType

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_move_sound_is_up_to_date() -> None:
    """`ui/web/sound/move.wav` correspond au script (sinon : python tools/make_move_sound.py)."""
    tool = _load("make_move_sound")
    expected = tool.move_sound()
    assert tool.OUT.read_bytes() == expected
    with wave.open(io.BytesIO(expected)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 22050)
        assert 0.05 < wav.getnframes() / wav.getframerate() < 0.2  # un son bref
