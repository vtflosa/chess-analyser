"""Fichiers générés par les outils de `tools/` : à jour avec leur script."""

import importlib.util
import io
import math
import sys
import wave
from pathlib import Path
from types import ModuleType

import pytest
from conftest import GameFactory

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


def test_calibrate_win_curve_fit() -> None:
    """Le calage retrouve la pente de résultats simulés, et la table reste croissante."""
    import random

    from chess_analyzer.analysis.classify import LICHESS_SLOPE, LICHESS_SLOPE_ELO

    tool = _load("calibrate_win_curve")
    rng = random.Random(1)

    def simulate(k: float, n: int) -> list[tuple[int, float]]:
        samples = []
        for _ in range(n):
            cp = rng.randint(-1000, 1000)
            p = 1 / (1 + math.exp(-k * cp))
            samples.append((cp, 1.0 if rng.random() < p else 0.0))
        return samples

    assert tool.fit_slope(simulate(0.0015, 4000)) == pytest.approx(0.0015, rel=0.15)
    assert tool.fit_slope(simulate(0.003, 4000)) == pytest.approx(0.003, rel=0.15)
    # Une nulle à éval nulle ne déplace rien ; tout nul partout : pente minimale.
    assert tool.fit_slope([(300, 0.5), (-300, 0.5)]) == pytest.approx(tool.MIN_SLOPE)

    samples = [
        tool.Sample(f"g{i % 40}", "chesscom", 500, cp, r)
        for i, (cp, r) in enumerate(simulate(0.0015, 2000))
    ] + [
        tool.Sample(f"h{i % 40}", "lichess", 1100, cp, r)
        for i, (cp, r) in enumerate(simulate(0.0025, 2000))
    ]
    fits = tool.fit_bins(samples)
    assert [f.low for f in fits] == [400, 1000]
    assert fits[0].loss <= fits[0].lichess_loss  # mieux que la pente de Lichess
    table = tool.slopes_table(fits)
    assert table[-1] == (LICHESS_SLOPE_ELO, LICHESS_SLOPE)
    assert [elo for elo, _ in table] == [500, 1100, LICHESS_SLOPE_ELO]
    slopes = [k for _, k in table]
    assert slopes == sorted(slopes)
    # Pentes qui se croisent : rendues croissantes (moyenne pondérée).
    crossed = [
        tool.BinFit(400, 40, 100, 0.003, 0, 0),
        tool.BinFit(600, 40, 100, 0.002, 0, 0),
    ]
    assert tool.slopes_table(crossed)[:2] == [
        (500, pytest.approx(0.0025)),
        (700, pytest.approx(0.0025)),
    ]


def test_calibrate_game_rating_fit(tmp_path: Path) -> None:
    """L'ajustement retrouve des constantes connues (plancher et plafond compris) et lit le CSV
    de Florian."""
    tool = _load("calibrate_game_rating")
    truth = {"SCALE": 800.0, "REFERENCE_ACPL": 200.0}
    observations = []
    for acpl, elo in [
        (15, 586),
        (30, 1200),
        (45, 560),
        (60, 900),
        (90, 450),
        (130, 600),
        (300, 500),
    ]:
        rating = tool.predict(tool.Observation(acpl, elo, 0), truth, 750)
        observations.append(tool.Observation(acpl, elo, round(rating)))
    assert observations[0].rating == 586 + 750  # plafond
    assert observations[-1].rating == 100  # plancher
    fitted = tool.fit_constants(observations)
    assert fitted["SCALE"] == pytest.approx(800, rel=0.01)
    assert fitted["REFERENCE_ACPL"] == pytest.approx(200, rel=0.01)
    assert "à ±250 : 7/7" in tool.summary(observations, fitted, 750)
    assert "à ±250 : 7/7" in tool.cross_validation(observations, 750)
    with pytest.raises(ValueError, match="Pas assez"):
        tool.fit_constants(observations[:2])

    path = tmp_path / "classements.csv"
    path.write_text(
        "# relevés sur Chess.com\nid,blancs,noirs\n100000000007,1350,1150\n", encoding="utf-8"
    )
    assert tool.read_csv(path) == [("100000000007", 1350, 1150)]


def test_calibrate_game_rating_finds_chesscom_link(make_game: GameFactory) -> None:
    """Le numéro de l'adresse Chess.com (balise `Link`) retrouve la partie gardée par son uuid."""
    from chess_analyzer.models import Site
    from chess_analyzer.storage.database import GameDatabase

    tool = _load("calibrate_game_rating")
    pgn = '[Link "https://www.chess.com/game/live/100000000007"]\n\n1. e4 e5 *\n'
    game = make_game(game_id="4495220a-uuid", site=Site.CHESSCOM, pgn=pgn)
    with GameDatabase() as db:
        db.add_game(game)
        assert tool.find_game(db, "100000000007") == game
        assert tool.find_game(db, "4495220a-uuid") == game
        assert tool.find_game(db, "1234") is None
