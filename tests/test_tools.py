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


def test_move_sound_file() -> None:
    """`ui/web/sound/move.wav` (son fait par Florian) : un WAV bref et lisible."""
    tool = _load("make_move_sound")
    with wave.open(str(tool.OUT)) as wav:
        assert wav.getnchannels() in (1, 2) and wav.getsampwidth() == 2
        assert 0.02 < wav.getnframes() / wav.getframerate() < 0.5  # un son bref


def test_generated_move_sound() -> None:
    """Le son de secours synthétisé par le script est un WAV bref, déterministe."""
    tool = _load("make_move_sound")
    sound = tool.move_sound()
    assert sound == tool.move_sound()
    with wave.open(io.BytesIO(sound)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 22050)
        assert 0.05 < wav.getnframes() / wav.getframerate() < 0.2
