"""Tests de la préparation des commentaires et de leur voix en tâche de fond."""

import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from chess_analyzer.ui.comment_preparer import CommentPreparer


class Steps:
    """Fausses étapes : enregistrent les appels ; un demi-coup peut être bloqué ou échouer."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        self.events: list[dict[str, Any]] = []
        self.block: dict[int, threading.Event] = {}
        self.started: dict[int, threading.Event] = {}
        self.fail_comment: set[int] = set()
        self.fail_audio: set[int] = set()

    def comment(self, site: str, game_id: str, ply: int) -> None:
        self.calls.append(("comment", ply))
        if ply in self.started:
            self.started[ply].set()
        if ply in self.block:
            assert self.block[ply].wait(5)
        if ply in self.fail_comment:
            raise RuntimeError("Commentaire impossible — Gemini : quota dépassé")

    def audio(self, site: str, game_id: str, ply: int) -> None:
        self.calls.append(("audio", ply))
        if ply in self.fail_audio:
            raise RuntimeError("pas de réseau")

    def publish(self, key: str, value: Any) -> None:
        assert key == "comments"
        self.events.append(value)

    def wait_done(self, game_id: str = "g1") -> dict[str, Any]:
        for _ in range(500):
            last = [e for e in self.events if e["game_id"] == game_id]
            if last and not last[-1]["running"]:
                return last[-1]
            time.sleep(0.01)
        raise AssertionError("préparation trop longue")


@pytest.fixture
def steps() -> Steps:
    return Steps()


@pytest.fixture
def preparer(steps: Steps) -> Iterator[CommentPreparer]:
    p = CommentPreparer(steps.comment, steps.audio, steps.publish)
    yield p
    p.shutdown()


def test_prepares_comment_then_audio_in_order(steps: Steps, preparer: CommentPreparer) -> None:
    preparer.start("lichess", "g1", [3, 7, 12])
    done = steps.wait_done()
    assert steps.calls == [
        ("comment", 3), ("audio", 3), ("comment", 7), ("audio", 7), ("comment", 12), ("audio", 12),
    ]  # fmt: skip
    assert done == {
        "site": "lichess", "game_id": "g1", "ready": [3, 7, 12], "total": 3,
        "running": False, "error": None,
    }  # fmt: skip
    assert [e["ready"] for e in steps.events if e["running"]] == [[], [3], [3, 7], [3, 7, 12]]


def test_user_request_has_priority(steps: Steps, preparer: CommentPreparer) -> None:
    """Pendant une demande de l'utilisateur, la tâche de fond attend, puis reprend."""
    steps.block[3] = threading.Event()
    steps.started[3] = threading.Event()
    preparer.start("lichess", "g1", [3, 7])
    assert steps.started[3].wait(5)
    with preparer.priority():
        steps.block[3].set()  # le commentaire 3, déjà lancé, se termine…
        time.sleep(0.2)
        assert ("audio", 3) not in steps.calls  # …mais la suite attend la fin de la demande
    done = steps.wait_done()
    assert done["ready"] == [3, 7]


def test_stop_and_restart_cancel_previous_game(steps: Steps, preparer: CommentPreparer) -> None:
    """`stop` et une autre partie annulent la préparation en cours (entre deux étapes)."""
    steps.block[3] = threading.Event()
    steps.started[3] = threading.Event()
    preparer.start("lichess", "g1", [3, 7])
    assert steps.started[3].wait(5)
    preparer.start("lichess", "g2", [5])
    steps.block[3].set()
    done = steps.wait_done("g2")
    assert done["ready"] == [5]
    assert ("comment", 7) not in steps.calls  # g1 abandonnée

    steps.calls.clear()
    steps.block[5] = threading.Event()
    steps.started[5] = threading.Event()
    preparer.start("lichess", "g3", [5, 9])
    assert steps.started[5].wait(5)
    preparer.stop()
    steps.block[5].set()
    time.sleep(0.2)
    assert ("comment", 9) not in steps.calls


def test_comment_failure_stops_audio_failure_does_not(
    steps: Steps, preparer: CommentPreparer
) -> None:
    """Coach en échec (quota…) : arrêt et erreur publiée ; voix en échec : on continue."""
    steps.fail_audio = {3}
    steps.fail_comment = {7}
    preparer.start("lichess", "g1", [3, 7, 12])
    done = steps.wait_done()
    assert done["ready"] == [3]
    assert done["error"] is not None and "quota" in done["error"]
    assert ("comment", 12) not in steps.calls
