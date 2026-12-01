"""Fixtures partagées par les tests."""

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

import chess
import chess.engine
import pytest

from chess_analyzer.models import (
    EngineLine,
    Game,
    GameMeta,
    PositionAnalysis,
    Result,
    Score,
    Site,
)

PGN = '[Event "Test"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0\n'


@pytest.fixture(autouse=True)
def isolated_settings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jamais les vrais réglages : un test qui retirait le compte n° 1 effaçait le compte affiché
    (`last_player`) de l'utilisateur à chaque lancement des tests."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("config")))


MetaFactory = Callable[..., GameMeta]
GameFactory = Callable[..., Game]


def _make_meta(**overrides: object) -> GameMeta:
    fields: dict[str, object] = {
        "game_id": "abcd1234",
        "site": Site.LICHESS,
        "date": datetime(2026, 11, 1, 20, 30, tzinfo=UTC),
        "white": "vtflosa",
        "black": "Opponent",
        "white_elo": 1500,
        "black_elo": 1480,
        "time_control": "600+5",
        "result": Result.WHITE_WIN,
        "eco": "C20",
        "opening": "King's Pawn Game",
    }
    fields.update(overrides)
    return GameMeta(**fields)  # type: ignore[arg-type]


@pytest.fixture
def make_meta() -> MetaFactory:
    """Fabrique de `GameMeta` valides ; chaque champ peut être remplacé."""
    return _make_meta


@pytest.fixture
def make_game() -> GameFactory:
    """Fabrique de `Game` valides ; accepte `pgn=` et les champs de `GameMeta`."""

    def factory(pgn: str = PGN, **meta_overrides: object) -> Game:
        return Game(meta=_make_meta(**meta_overrides), pgn=pgn)

    return factory


class FakeEngine:
    """Faux moteur : éval nulle, premier coup légal, avec un délai par position."""

    name = "Faux moteur"

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls = 0
        self.closed = False

    def analyse(
        self,
        fen: str,
        depth: int | None = None,
        time_s: float | None = None,
        multipv: int = 2,
        chess960: bool = False,
    ) -> PositionAnalysis:
        time.sleep(self.delay)
        self.calls += 1
        board = chess.Board(fen)
        if board.is_game_over():
            return PositionAnalysis(fen, 0, self.name, ())
        best = next(iter(board.legal_moves)).uci()
        return PositionAnalysis(
            fen, depth or 0, self.name, (EngineLine(1, Score(cp=0), (best,), 1),)
        )

    def close(self) -> None:
        self.closed = True


# --- Analyse en direct (analysis/live.py) -------------------------------------------------


class FakeSearch:
    """Recherche factice : `depths` profondeurs, une info par ligne, `delay` entre profondeurs."""

    def __init__(self, board: chess.Board, multipv: int, depths: int, delay: float) -> None:
        self.board, self.multipv, self.depths, self.delay = board, multipv, depths, delay
        self.stopped = threading.Event()

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        moves = list(self.board.legal_moves)
        for depth in range(1, self.depths + 1):
            if self.stopped.wait(self.delay):
                return
            # La recommandation change à la profondeur 3 (le 2e coup légal passe devant).
            order = moves if depth < 3 or len(moves) < 2 else [moves[1], moves[0], *moves[2:]]
            yield {"depth": depth, "currmove": order[0]}  # info sans variante : ignorée
            yield {
                "depth": depth,
                "multipv": 1,
                "lowerbound": True,
                "score": chess.engine.PovScore(chess.engine.Cp(999), chess.WHITE),
                "pv": [order[-1]],
            }  # borne provisoire : ignorée
            for rank in range(1, self.multipv + 1):
                yield {
                    "depth": depth,
                    "multipv": rank,
                    "score": chess.engine.PovScore(chess.engine.Cp(50 - 10 * rank), chess.WHITE),
                    "pv": [order[rank - 1]],
                    "nps": 1_000_000,
                    "time": depth * 0.01,
                }

    def stop(self) -> None:
        self.stopped.set()


class FakeLiveEngine:
    name = "Faux Stockfish"

    def __init__(self, depths: int = 5, delay: float = 0.0) -> None:
        self.depths, self.delay = depths, delay
        self.calls: list[tuple[str, float | None, int]] = []
        self.configured: list[dict[str, Any]] = []
        self.closed = False

    def configure(self, options: Mapping[str, Any]) -> None:
        self.configured.append(dict(options))

    def analysis(
        self, board: chess.Board, limit: chess.engine.Limit, multipv: int = 2
    ) -> FakeSearch:
        self.calls.append((board.fen(), limit.time, multipv))
        return FakeSearch(board, multipv, self.depths, self.delay)

    def close(self) -> None:
        self.closed = True
