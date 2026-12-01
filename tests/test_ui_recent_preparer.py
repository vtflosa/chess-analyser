"""Tests de la préparation à l'avance des dernières parties (coup par coup, sans interface)."""

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from chess_analyzer.models import Site
from chess_analyzer.ui.recent_preparer import AiUnavailable, GameKey, RecentPreparer, Step


def key(name: str) -> GameKey:
    return (Site.LICHESS, name)


def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("délai dépassé")
        time.sleep(0.005)


class World:
    """Fausses parties : deux coups de l'IA (5, 7) et une phrase (1) chacune."""

    def __init__(self) -> None:
        self.games: dict[str, list[Step] | None] = {}
        self.calls: list[str] = []
        self.states: list[dict[str, Any]] = []
        self.hooks: dict[str, Callable[[], None]] = {}  # appelés pendant l'étape
        self.ai_ok = True
        self.audio_ok = True
        self.now = 1000.0

    def add(self, *names: str) -> None:
        for name in names:
            self.games[name] = [Step(5, True), Step(7, True), Step(1, False)]

    def _called(self, call: str) -> None:
        self.calls.append(call)
        if call in self.hooks:
            self.hooks.pop(call)()

    def load(self, game: GameKey) -> list[Step] | None:
        self._called(f"load {game[1]}")
        if game[1] not in self.games:
            raise LookupError("Partie introuvable")
        return self.games[game[1]]

    def comment(self, game: GameKey, ply: int) -> str:
        self._called(f"{game[1]} {ply}")
        if game[1] not in self.games:
            raise LookupError("Analyse introuvable")
        if ply != 1 and not self.ai_ok:
            raise AiUnavailable("limite atteinte")
        return f"{game[1]} {ply}"

    def audio(self, comment: str) -> None:
        self._called(f"audio {comment}")
        if not self.audio_ok:
            raise RuntimeError("pas de réseau")

    def publish(self, name: str, value: Any) -> None:
        assert name == "recent"
        self.states.append(value)

    def comments(self) -> list[str]:
        return [c for c in self.calls if not c.startswith(("load", "audio"))]

    def idle(self) -> bool:
        return bool(self.states) and not self.states[-1]["running"]


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def preparer(world: World) -> Iterator[RecentPreparer]:
    p = RecentPreparer(
        world.load, world.comment, world.audio, world.publish, 300, clock=lambda: world.now
    )
    yield p
    p.shutdown()


def blocked(world: World, call: str) -> tuple[threading.Event, threading.Event]:
    """Bloque l'étape `call` : (commencée, à libérer)."""
    started, release = threading.Event(), threading.Event()

    def hook() -> None:
        started.set()
        assert release.wait(5)

    world.hooks[call] = hook
    return started, release


def test_newest_game_first_comment_then_audio(world: World, preparer: RecentPreparer) -> None:
    """Une partie après l'autre, dans l'ordre donné ; progression publiée."""
    world.add("g2", "g1")
    preparer.set_targets([key("g2"), key("g1")])
    wait_until(world.idle)
    assert world.calls == [
        "load g2", "g2 5", "audio g2 5", "g2 7", "audio g2 7", "g2 1", "audio g2 1",
        "load g1", "g1 5", "audio g1 5", "g1 7", "audio g1 7", "g1 1", "audio g1 1",
    ]  # fmt: skip
    running = [s for s in world.states if s["running"]]
    assert running[1] == {
        "running": True, "site": "lichess", "game_id": "g2", "done": 0, "total": 3, "games_left": 2
    }  # fmt: skip
    assert [s["done"] for s in running if s["game_id"] == "g2"] == [0, 0, 1, 2]
    assert running[-1]["games_left"] == 1


def test_finished_games_are_not_redone(world: World, preparer: RecentPreparer) -> None:
    """Mêmes parties choisies à nouveau (retour à la liste) : rien à refaire ; autre voix : tout."""
    world.add("g1")
    preparer.set_targets([key("g1")], "denise")
    wait_until(world.idle)
    done = list(world.calls)
    preparer.set_targets([key("g1")], "denise")
    time.sleep(0.1)
    assert world.calls == done
    preparer.set_targets([key("g1")], "henri")
    wait_until(lambda: len(world.calls) == 2 * len(done))


def test_newer_game_passes_first(world: World, preparer: RecentPreparer) -> None:
    """Une partie qui arrive pendant la préparation passe devant ; l'autre est finie ensuite,
    sans refaire ses coups prêts."""
    world.add("old", "new")
    started, release = blocked(world, "old 5")
    preparer.set_targets([key("old")])
    assert started.wait(5)
    preparer.set_targets([key("new"), key("old")])
    release.set()
    wait_until(world.idle)
    assert world.comments() == ["old 5", "new 5", "new 7", "new 1", "old 7", "old 1"]


def test_dropped_game_is_abandoned(world: World, preparer: RecentPreparer) -> None:
    """Plus dans les parties visées (autre compte affiché) : l'étape en cours finit, sans voix."""
    world.add("g1", "g2")
    started, release = blocked(world, "g1 5")
    preparer.set_targets([key("g1")])
    assert started.wait(5)
    preparer.set_targets([key("g2")])
    release.set()
    wait_until(world.idle)
    assert world.comments() == ["g1 5", "g2 5", "g2 7", "g2 1"]
    assert "audio g1 5" not in world.calls


@pytest.mark.parametrize("pause", [False, True])
def test_suspend_and_resume(world: World, preparer: RecentPreparer, pause: bool) -> None:
    """Partie ouverte (ou ⏸) : plus rien n'est lancé ; reprise là où on en était."""
    world.add("g1")
    started, release = blocked(world, "g1 5")
    preparer.set_targets([key("g1")])
    assert started.wait(5)
    preparer.set_paused(True) if pause else preparer.suspend()
    release.set()
    wait_until(world.idle)
    time.sleep(0.1)
    assert world.calls == ["load g1", "g1 5"]  # pas de voix : la partie ouverte s'en charge
    preparer.set_paused(False) if pause else preparer.resume()
    wait_until(lambda: "audio g1 1" in world.calls)
    assert world.comments() == ["g1 5", "g1 5", "g1 7", "g1 1"]  # relu du cache par l'API


def test_waits_for_the_analysis(world: World, preparer: RecentPreparer) -> None:
    """Partie pas encore analysée : la suivante avance ; elle passe devant une fois analysée."""
    world.add("g1")
    world.games["g2"] = None
    started, release = blocked(world, "g1 5")
    preparer.set_targets([key("g2"), key("g1")])
    assert started.wait(5)
    world.add("g2")
    preparer.notify(key("g2"))
    release.set()
    wait_until(world.idle)
    assert world.comments() == ["g1 5", "g2 5", "g2 7", "g2 1", "g1 7", "g1 1"]


def test_analysed_while_loading(world: World, preparer: RecentPreparer) -> None:
    """Analyse gardée juste après la lecture de la base : la partie n'attend pas pour toujours."""
    world.games["g1"] = None

    def analysed_meanwhile() -> None:
        preparer.notify(key("g1"))

    def load(game: GameKey) -> list[Step] | None:
        steps = world.games["g1"]
        if steps is None:
            world.add("g1")
            analysed_meanwhile()  # après la lecture, avant le retour
        return steps

    preparer._load = load
    preparer.set_targets([key("g1")])
    wait_until(lambda: "audio g1 1" in world.calls)


def test_ai_failure_keeps_the_sentences(world: World, preparer: RecentPreparer) -> None:
    """L'IA ne répond pas : un seul appel, les phrases continuent ; réessayée après 5 min, à
    l'occasion suivante."""
    world.add("g2", "g1")
    world.ai_ok = False
    preparer.set_targets([key("g2"), key("g1")])
    wait_until(world.idle)
    assert world.comments() == ["g2 5", "g2 1", "g1 1"]
    preparer.set_targets([key("g2"), key("g1")])  # trop tôt
    time.sleep(0.1)
    assert world.comments() == ["g2 5", "g2 1", "g1 1"]
    world.ai_ok, world.now = True, world.now + 301
    preparer.resume()
    wait_until(lambda: "audio g1 7" in world.calls)
    assert world.comments()[3:] == ["g2 5", "g2 7", "g1 5", "g1 7"]


def test_audio_failure_keeps_the_comments(world: World, preparer: RecentPreparer) -> None:
    """Pas de voix : un seul essai, les textes continuent ; reprise à l'occasion suivante."""
    world.add("g1")
    world.audio_ok = False
    preparer.set_targets([key("g1")])
    wait_until(world.idle)
    assert world.comments() == ["g1 5", "g1 7", "g1 1"]
    assert [c for c in world.calls if c.startswith("audio")] == ["audio g1 5"]
    world.audio_ok, world.now = True, world.now + 301
    preparer.set_targets([key("g1")])
    wait_until(lambda: "audio g1 1" in world.calls)


def test_deleted_game_and_unexpected_error(world: World, preparer: RecentPreparer) -> None:
    """Partie supprimée ou erreur inattendue : abandonnée, les autres continuent."""
    world.add("g1")

    def broken() -> None:
        raise ZeroDivisionError

    world.hooks["g1 7"] = broken
    world.add("g0")
    preparer.set_targets([key("absente"), key("g1"), key("g0")])
    wait_until(lambda: "audio g0 1" in world.calls)
    assert world.comments() == ["g1 5", "g1 7", "g0 5", "g0 7", "g0 1"]


def test_forgotten_analysis_is_reloaded(world: World, preparer: RecentPreparer) -> None:
    """Analyse sortie de la mémoire (plusieurs parties ouvertes) : rechargée, sans boucle."""
    world.add("g1")

    def forgotten() -> None:
        raise LookupError("Analyse de la partie introuvable")

    world.hooks["g1 7"] = forgotten
    preparer.set_targets([key("g1")])
    wait_until(lambda: "audio g1 1" in world.calls)
    assert world.calls.count("load g1") == 2

    def always(game: GameKey, ply: int) -> str:
        world.calls.append("perdue")
        raise LookupError

    preparer._make_comment = always
    preparer.set_targets([key("g1")], "autre voix")
    wait_until(lambda: "perdue" in world.calls)
    time.sleep(0.1)
    assert world.calls.count("perdue") <= 4


def test_clear(world: World, preparer: RecentPreparer) -> None:
    """Cache vidé : rien n'est refait aussitôt."""
    world.add("g1")
    started, release = blocked(world, "g1 5")
    preparer.set_targets([key("g1")])
    assert started.wait(5)
    preparer.clear()
    release.set()
    wait_until(world.idle)
    assert world.calls == ["load g1", "g1 5"]


def test_shutdown_during_a_step(world: World, preparer: RecentPreparer) -> None:
    world.add("g1")
    started, release = blocked(world, "g1 5")
    preparer.set_targets([key("g1")])
    assert started.wait(5)
    threading.Timer(0.05, release.set).start()
    preparer.shutdown()
    assert preparer._thread is not None and not preparer._thread.is_alive()
    assert world.calls == ["load g1", "g1 5"]
    preparer.set_targets([key("g1")])  # après l'arrêt : sans effet


def test_no_target_starts_no_thread(preparer: RecentPreparer) -> None:
    preparer.set_targets([])
    assert preparer._thread is None


def test_unexpected_need_of_the_ai_does_not_loop(world: World, preparer: RecentPreparer) -> None:
    """Coup annoncé sans IA mais qui la demande, IA en panne : il n'est pas redemandé sans fin."""
    world.games["g1"] = [Step(5, False)]
    world.ai_ok = False
    preparer.set_targets([key("g1")])
    wait_until(world.idle)
    assert world.comments() == ["g1 5"]
