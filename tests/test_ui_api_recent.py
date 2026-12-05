"""Dernières parties préparées à l'avance, de bout en bout (vraie base, vrai service d'analyse ;
faux moteur, faux coach, fausse voix, fausses sources)."""

import threading
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeEngine, GameFactory

from chess_analyzer.coach.llm_client import CoachError
from chess_analyzer.config.secrets import MemoryKeyStore
from chess_analyzer.config.settings import Settings, load_settings, save_settings
from chess_analyzer.models import (
    CoachModel,
    CoachResponse,
    Game,
    Site,
    SpeechAudio,
    SpeechEngine,
)
from chess_analyzer.sources import InMemorySource
from chess_analyzer.sources.base import GameSource, SourceError
from chess_analyzer.speech.cache import AudioCache
from chess_analyzer.speech.tts import Speaker
from chess_analyzer.storage.database import GameDatabase
from chess_analyzer.ui.analysis_service import AnalysisService
from chess_analyzer.ui.api import Api

SCHOLAR = '[Result "1-0"]\n\n1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'
WHITE, BLACK = ["e4", "Bc4", "Qh5", "Qxf7#"], ["e5", "Nc6", "Nf6"]
START = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def wait_until(predicate: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("délai dépassé")
        time.sleep(0.01)


class Coach:
    """Faux coach : note les appels ; peut être bloqué sur un coup ou en panne."""

    def __init__(self) -> None:
        self.requests: list[Any] = []
        self.modes: list[bool] = []
        self.block: dict[str, tuple[threading.Event, threading.Event]] = {}
        self.down = False

    def preferred(self) -> CoachModel:
        return CoachModel("gemini", "gemini/test")

    def comment(self, request: Any, only_preferred: bool = False) -> CoachResponse:
        self.requests.append(request)
        self.modes.append(only_preferred)
        if request.san in self.block:
            started, release = self.block[request.san]
            started.set()
            assert release.wait(5)
        if self.down:
            raise CoachError("limite de l'abonnement atteinte")
        text = f"Coup {request.san}, numéro {len(self.requests)}."
        return CoachResponse(text, "gemini", "gemini/test", 0.5, ())

    def sans(self) -> list[str]:
        return [r.san for r in self.requests]


class Synth:
    texts: list[str]

    def __init__(self, texts: list[str], voice: str) -> None:
        self.texts, self.voice = texts, voice

    def synthesize(self, text: str) -> SpeechAudio:
        self.texts.append(text)
        return SpeechAudio(text.encode(), "audio/mpeg", SpeechEngine.EDGE, self.voice)


class Slow(InMemorySource):
    """Source qui attend un feu vert avant d'envoyer ses parties."""

    gate: threading.Event

    def fetch_games(self, username: str, since: datetime | None = None) -> Any:
        assert self.gate.wait(5)
        return super().fetch_games(username, since)


class App:
    """L'application : `launch` la (re)lance sur la même base."""

    def __init__(self, tmp_path: Path, make_game: GameFactory) -> None:
        self.tmp_path, self.make_game = tmp_path, make_game
        self.db_path = tmp_path / "games.sqlite"
        self.settings = tmp_path / "config.toml"
        self.remote: list[Game] = []
        self.sources: list[GameSource] = []
        self.coach = Coach()
        self.spoken: list[str] = []
        self.events: list[tuple[str, Any]] = []
        self.engine = FakeEngine()
        self.running: list[tuple[Api, AnalysisService]] = []
        save_settings(Settings(), self.settings)

    def game(self, n: int, site: Site = Site.LICHESS, **meta: Any) -> Game:
        meta = {"white": "moi", "black": f"adv{n}"} | meta
        date = START + timedelta(hours=n)
        return self.make_game(game_id=f"g{n}", site=site, date=date, pgn=SCHOLAR, **meta)

    def known(self, *games: Game) -> None:
        """Parties déjà en base avant le lancement."""
        with GameDatabase(self.db_path) as db:
            db.add_games(games)
            db._conn.execute("UPDATE games SET added_at = '2026-11-01T00:00:00.000+00:00'")
            db._conn.commit()

    def launch(self) -> Api:
        def sources() -> Sequence[GameSource]:
            default = [
                InMemorySource(site, self.remote, known_users=["moi", "autre"]) for site in Site
            ]
            return self.sources or default

        def publish(key: str, value: Any) -> None:
            self.events.append((key, value))

        service = AnalysisService(self.db_path, lambda: [self.engine], publish, depth=6)
        api = Api(
            self.db_path,
            sources_factory=sources,
            publish=publish,
            analysis=service,
            coach=self.coach,  # type: ignore[arg-type]
            keys=MemoryKeyStore({}),
            settings_path=self.settings,
            speaker=Speaker(
                load_settings(self.settings).speech,
                lambda engine, voice, progress: Synth(self.spoken, voice),
                cache=AudioCache(self.tmp_path / "audio"),
            ),
        )
        service.start()
        self.running.append((api, service))
        return api

    def close(self) -> None:
        for api, service in self.running:
            api.shutdown()
            service.shutdown()
        self.running.clear()

    def prepared(self) -> list[str]:
        """Parties préparées (nom de la partie), dans l'ordre de leur premier commentaire."""
        with GameDatabase(self.db_path) as db:
            rows = db._conn.execute("SELECT game_id FROM comments ORDER BY rowid").fetchall()
        return list(dict.fromkeys(name for (name,) in rows))

    def audios(self) -> int:
        folder = self.tmp_path / "audio" / "comments"
        return len(list(folder.glob("*.mp3"))) if folder.is_dir() else 0

    def done(self, games: int) -> bool:
        """`games` parties prêtes (7 coups chacune : ceux du joueur et de l'adversaire), plus
        rien en cours."""
        states = [v for k, v in self.events if k == "recent"]
        return self.audios() == 7 * games and bool(states) and not states[-1]["running"]

    def settle(self) -> None:
        """Laisse le temps à un travail indésirable de commencer."""
        time.sleep(0.3)


@pytest.fixture
def app(tmp_path: Path, make_game: GameFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[App]:
    # Tous les coups passent par l'IA (le faux moteur les classerait « meilleur »).
    monkeypatch.setattr("chess_analyzer.ui.api.standard_comment_for", lambda *a, **k: None)
    monkeypatch.setattr("chess_analyzer.ui.api.STANDARD_CATEGORIES", frozenset())
    a = App(tmp_path, make_game)
    yield a
    for started, release in a.coach.block.values():
        started.set()
        release.set()
    a.close()


ME = [{"site": "lichess", "username": "moi"}]
BOTH = [*ME, {"site": "chesscom", "username": "moi"}]


def block(app: App, san: str) -> tuple[threading.Event, threading.Event]:
    app.coach.block[san] = (threading.Event(), threading.Event())
    return app.coach.block[san]


# --- Quelles parties ----------------------------------------------------------------------------


def test_last_game_at_startup(app: App) -> None:
    """Rien à télécharger : la dernière partie, et elle seule ; coups du joueur d'abord, puis
    ceux de l'adversaire (« Ton adversaire… »)."""
    app.known(*(app.game(n) for n in range(1, 6)))
    api = app.launch()
    api.save_player(None, "moi", None)
    app.settle()
    assert app.coach.requests == []  # rien avant que la page le demande
    api.prepare_recent()
    wait_until(lambda: app.done(1))
    app.settle()
    assert app.prepared() == ["g5"]
    assert app.coach.sans() == WHITE + BLACK
    assert [r.by_opponent for r in app.coach.requests] == [False] * 4 + [True] * 3
    assert all(app.coach.modes)  # modèle privilégié seul


def test_opening_a_prepared_game_needs_nothing(app: App) -> None:
    """Le but : à l'ouverture, ni moteur, ni appel à l'IA, ni synthèse."""
    app.known(app.game(1), app.game(2))
    api = app.launch()
    api.save_player(None, "moi", None)
    api.prepare_recent()
    wait_until(lambda: app.done(1))
    before = (app.engine.calls, len(app.coach.requests), len(app.spoken))

    api.set_screen("game", 1)
    api.open_game("lichess", "g2")
    assert api.analyse_game("lichess", "g2") is not None
    assert api.prepare_comments("lichess", "g2", "white") == {"plies": [1, 3, 5, 7, 2, 4, 6]}
    for ply in range(1, 8):
        assert api.comment("lichess", "g2", ply, "white")["provider"] == "gemini"
        assert api.speak("lichess", "g2", ply, "white")["audio"].startswith("data:audio/mpeg")
    assert before[1:] == (len(app.coach.requests), len(app.spoken))
    with GameDatabase(app.db_path) as db:
        assert db.count_unanalysed() == 0  # g1 analysée en arrière-plan, sans l'IA
    assert app.prepared() == ["g2"]


def test_relaunch_asks_nothing_again(app: App) -> None:
    app.known(app.game(1))
    app.launch().save_player(None, "moi", None)
    app.running[0][0].prepare_recent()
    wait_until(lambda: app.done(1))
    app.close()
    before = (app.engine.calls, len(app.coach.requests), len(app.spoken))
    app.events.clear()
    app.launch().prepare_recent()
    wait_until(lambda: app.done(1))
    assert before == (app.engine.calls, len(app.coach.requests), len(app.spoken))


def test_first_launch_prepares_three_games_only(app: App) -> None:
    """60 parties téléchargées (par lots, des plus anciennes aux plus récentes) : les 3
    dernières seulement ; toutes sont analysées."""
    app.remote = [app.game(n) for n in range(1, 61)]
    api = app.launch()
    player = api.save_player(None, "moi", None)
    api.set_last_player(player["player_id"])
    api.sync(ME)
    wait_until(lambda: app.done(3), timeout=20)
    with GameDatabase(app.db_path) as db:
        wait_until(lambda: db.count_unanalysed() == 0, timeout=20)
    app.settle()
    assert sorted(app.prepared()) == ["g58", "g59", "g60"]
    assert len(app.coach.requests) == 21


def test_new_games_after_an_update(app: App) -> None:
    """Deux parties jouées depuis : préparées toutes les deux, l'ancienne dernière non."""
    app.known(app.game(1), app.game(2))
    api = app.launch()
    api.save_player(None, "moi", None)
    app.remote = [app.game(n) for n in range(1, 5)]
    api.sync(ME)
    wait_until(lambda: app.done(2))
    app.settle()
    assert sorted(app.prepared()) == ["g3", "g4"]


def test_games_are_handled_before_the_other_accounts(app: App) -> None:
    """Analyse, IA et voix commencent dès que les parties d'un compte sont là, sans attendre la
    fin de la mise à jour."""
    api = app.launch()
    api.save_player(None, "moi", "moi")
    slow = Slow(Site.CHESSCOM, [app.game(9, Site.CHESSCOM)], known_users=["moi"])
    slow.gate = threading.Event()
    app.sources = [InMemorySource(Site.LICHESS, [app.game(1)], known_users=["moi"]), slow]
    sync = threading.Thread(target=api.sync, args=(BOTH,), daemon=True)
    sync.start()
    wait_until(lambda: app.done(1))
    assert sync.is_alive() and app.prepared() == ["g1"]
    slow.gate.set()
    sync.join(5)
    wait_until(lambda: app.done(2))
    assert app.prepared() == ["g1", "g9"]


def test_failed_update_prepares_the_last_game(app: App) -> None:
    """Hors ligne (ou pseudo refusé, ou annulation) : la dernière partie connue."""

    class Offline(InMemorySource):
        def fetch_games(self, username: str, since: datetime | None = None) -> Any:
            raise SourceError("injoignable")

    app.known(app.game(1))
    app.sources = [Offline(Site.LICHESS, [])]
    api = app.launch()
    api.save_player(None, "moi", None)
    assert api.sync(ME)["reports"][0]["error"]
    wait_until(lambda: app.done(1))


def test_shown_account_only(app: App) -> None:
    """Parties du compte affiché ; « Tous les comptes » : la plus récente de tous."""
    app.known(app.game(1), app.game(2, white="autre"))
    api = app.launch()
    mine = api.save_player(None, "moi", None)
    api.save_player(None, "autre", None)
    api.set_last_player(mine["player_id"])
    api.prepare_recent()
    wait_until(lambda: app.done(1))
    app.settle()
    assert app.prepared() == ["g1"]
    api.set_last_player(None)
    api.prepare_recent()
    wait_until(lambda: app.done(2))
    assert app.prepared() == ["g1", "g2"]


def test_game_between_two_accounts_is_seen_from_the_shown_one(app: App) -> None:
    """Partie entre deux comptes enregistrés : commentée pour le compte affiché (comme l'écran de
    partie, sinon rien ne servirait à l'ouverture)."""
    app.known(app.game(1, white="autre", black="moi"))
    api = app.launch()
    api.save_player(None, "autre", None)
    mine = api.save_player(None, "moi", None)
    api.set_last_player(mine["player_id"])
    api.prepare_recent()
    wait_until(lambda: len(app.coach.requests) == 7)
    wait_until(lambda: app.audios() == 7)
    assert app.coach.sans() == BLACK + WHITE
    assert [r.by_opponent for r in app.coach.requests] == [False] * 3 + [True] * 4


def test_last_game_analysed_before_the_cache_existed(app: App) -> None:
    """Résumé en base mais analyse absente : elle est refaite, puis la partie préparée."""
    app.known(app.game(1), app.game(2))
    api = app.launch()
    api.save_player(None, "moi", None)
    with GameDatabase(app.db_path) as db:
        wait_until(lambda: db.count_unanalysed() == 0)
        wait_until(lambda: db.storage_sizes()["games"] > 0)
        db.clear_cache()
    api.prepare_recent()
    wait_until(lambda: app.done(1))
    with GameDatabase(app.db_path) as db:
        rows = db._conn.execute("SELECT game_id FROM analyses").fetchall()
    assert rows == [("g2",)]  # les autres le seront à leur ouverture


def test_setting_off(app: App) -> None:
    """Case décochée : rien ; cochée : la préparation commence ; décochée en cours : elle cesse."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    assert api.get_settings()["prepare"] is True
    assert api.set_prepare(False)["prepare"] is False
    api.prepare_recent()
    api.sync(ME)
    app.settle()
    assert app.coach.requests == []
    started, release = block(app, "e4")
    assert api.set_prepare(True)["prepare"] is True
    assert started.wait(5)
    api.set_prepare(False)
    release.set()
    app.settle()
    assert app.coach.sans() == ["e4"]


def test_deleted_account(app: App) -> None:
    """Compte retiré pendant la préparation : elle cesse, sans erreur."""
    app.known(app.game(1))
    api = app.launch()
    player = api.save_player(None, "moi", None)
    started, release = block(app, "e4")
    api.prepare_recent()
    assert started.wait(5)
    api.delete_player(player["player_id"])
    release.set()
    app.settle()
    assert app.coach.sans() == ["e4"]


def test_next_account_after_a_deletion(app: App) -> None:
    """Compte affiché retiré : la dernière partie des comptes restants est préparée."""
    app.known(app.game(1, white="autre"), app.game(2))
    api = app.launch()
    api.save_player(None, "autre", None)
    mine = api.save_player(None, "moi", None)
    api.set_last_player(mine["player_id"])
    api.prepare_recent()
    wait_until(lambda: app.done(1))
    api.delete_player(mine["player_id"])
    wait_until(lambda: app.prepared() == ["g1"])


def test_games_are_analysed_while_the_others_arrive(app: App) -> None:
    """Long téléchargement : Stockfish commence dès le premier lot, sans attendre la fin."""
    first, rest = [app.game(n) for n in range(1, 51)], [app.game(99)]
    gate = threading.Event()

    class Long(InMemorySource):
        def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
            yield from first
            assert gate.wait(5)
            yield from rest

    app.sources = [Long(Site.LICHESS, [])]
    api = app.launch()
    api.save_player(None, "moi", None)
    with GameDatabase(app.db_path) as db:
        wait_until(lambda: app.running[0][1]._idle)  # au repos, base vide
        sync = threading.Thread(target=api.sync, args=(ME,), daemon=True)
        sync.start()
        try:
            wait_until(lambda: db.count_games() == 50 and db.count_unanalysed() == 0, 5)
            app.settle()
            assert app.coach.requests == []  # les dernières ne sont pas encore connues
        finally:
            gate.set()
        sync.join(5)
    wait_until(lambda: app.done(3))
    # g50, déjà analysée, peut commencer pendant l'analyse de g99
    assert sorted(app.prepared()) == ["g49", "g50", "g99"]


# --- Partie ouverte -----------------------------------------------------------------------------


def test_opening_the_same_game_redoes_nothing(app: App) -> None:
    """Partie ouverte pendant sa préparation : le commentaire en cours est récupéré, la suite
    continue ; aucun coup demandé deux fois à l'IA."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    started, release = block(app, "Bc4")
    api.prepare_recent()
    assert started.wait(5)
    api.set_screen("game", 1)
    api.stop_comments()
    api.open_game("lichess", "g1")
    api.analyse_game("lichess", "g1")
    api.prepare_comments("lichess", "g1", "white")
    time.sleep(0.1)
    release.set()
    wait_until(lambda: app.audios() == 7)
    assert app.coach.sans() == WHITE + BLACK
    assert app.coach.modes == [True, True] + [False] * 5  # ensuite, chaîne complète
    assert api.comment("lichess", "g1", 3, "white")["text"] == "Coup Bc4, numéro 2."


def test_opening_another_game_does_not_wait(app: App) -> None:
    """Autre partie ouverte : elle n'attend pas l'appel en cours ; l'avance s'arrête, puis reprend
    au retour à la liste là où elle en était."""
    app.known(app.game(1), app.game(2))
    api = app.launch()
    api.save_player(None, "moi", None)
    started, release = block(app, "Bc4")
    api.prepare_recent()
    assert started.wait(5)
    del app.coach.block["Bc4"]  # seul l'appel en cours (g2) reste bloqué
    api.set_screen("game", 1)
    api.analyse_game("lichess", "g1")
    api.prepare_comments("lichess", "g1", "white")

    def ready() -> bool:
        seen = [v for k, v in app.events if k == "comments" and v["game_id"] == "g1"]
        return bool(seen) and not seen[-1]["running"] and seen[-1]["ready"] == [*range(1, 8)]

    wait_until(ready)  # pendant que l'appel de g2 est toujours bloqué
    release.set()
    app.settle()
    assert app.coach.sans() == ["e4", "Bc4", *WHITE, *BLACK]  # g2 n'a pas continué
    api.stop_comments()
    api.set_screen("home", 2)
    wait_until(lambda: app.done(2))
    assert app.coach.sans() == ["e4", "Bc4", *WHITE, *BLACK, "Qh5", "Qxf7#", *BLACK]


def test_leaving_the_last_game_before_it_is_ready(app: App) -> None:
    """Dernière partie quittée trop tôt : la liste termine sa préparation."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    api.set_screen("game", 1)
    api.prepare_recent()
    app.settle()
    assert app.coach.requests == []  # partie ouverte : rien n'est lancé
    started, release = block(app, "Bc4")
    api.analyse_game("lichess", "g1")
    api.prepare_comments("lichess", "g1", "white")
    assert started.wait(5)
    api.stop_comments()
    api.set_screen("home", 2)
    release.set()
    wait_until(lambda: app.done(1))
    assert app.coach.sans() == WHITE + BLACK


def test_update_while_a_game_is_open(app: App) -> None:
    """Parties arrivées pendant qu'on en regarde une : analysées, préparées au retour."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    api.set_screen("game", 1)
    app.remote = [app.game(1), app.game(2)]
    api.sync(ME)
    with GameDatabase(app.db_path) as db:
        wait_until(lambda: db.count_unanalysed() == 0)
    app.settle()
    assert app.coach.requests == []
    api.set_screen("home", 2)
    wait_until(lambda: app.done(1))
    assert app.prepared() == ["g2"]


def test_open_game_is_not_disturbed_by_the_last_one(app: App) -> None:
    """Partie ouverte : la dernière partie n'est pas réanalysée (l'analyse en direct la ferait
    repartir de zéro à chaque coup), même après une mise à jour ; elle l'est au retour."""
    app.known(app.game(1), app.game(2))
    app.launch().save_player(None, "moi", None)
    api, service = app.running[0]
    with GameDatabase(app.db_path) as db:
        wait_until(lambda: db.count_unanalysed() == 0 and service._idle)
        db.clear_cache()
    app.engine.delay = 0.05
    calls = app.engine.calls
    api.prepare_recent()
    wait_until(lambda: app.engine.calls > calls)
    api.set_screen("game", 1)
    service.set_live_busy(True)
    wait_until(lambda: not service._background_running)
    service.set_live_busy(False)
    calls = app.engine.calls
    api.sync(ME)
    app.settle()
    assert app.engine.calls == calls
    api.set_screen("home", 2)
    wait_until(lambda: app.done(1))


def test_screens_out_of_order(app: App) -> None:
    """Deux annonces de la page qui se doublent : la plus récente l'emporte."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    api.set_screen("game", 2)
    api.set_screen("home", 1)  # plus ancienne, arrivée après
    api.prepare_recent()
    app.settle()
    assert app.coach.requests == []
    api.set_screen("free", 3)  # échiquier libre : la préparation continue
    wait_until(lambda: app.done(1))


# --- Pannes, pause, cache -----------------------------------------------------------------------


def test_ai_down_leaves_no_trace(app: App) -> None:
    """Modèle privilégié en panne : un seul appel, ni phrase de repli ni état « indisponible »
    gardés ; à l'ouverture, l'IA est demandée normalement."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    app.coach.down = True
    api.prepare_recent()
    wait_until(lambda: len(app.coach.requests) == 1)
    app.settle()
    assert app.coach.sans() == ["e4"]
    assert not any(k == "coach" for k, _ in app.events)
    app.coach.down = False
    api.set_screen("game", 1)
    api.analyse_game("lichess", "g1")
    assert api.comment("lichess", "g1", 1, "white")["provider"] == "gemini"
    assert app.coach.modes == [True, False]


def test_reopening_retries_the_ai(app: App) -> None:
    """Phrase prise parce que l'IA ne répondait pas : réessayée en rouvrant la partie (elle
    restait affichée jusqu'à la fin de la session)."""
    app.known(app.game(1))
    api = app.launch()
    app.coach.down = True
    api.analyse_game("lichess", "g1")
    assert "fallback_error" in api.comment("lichess", "g1", 3, "white")
    app.coach.down = False
    assert "fallback_error" in api.comment("lichess", "g1", 3, "white")
    api.analyse_game("lichess", "g1")
    assert api.comment("lichess", "g1", 3, "white")["provider"] == "gemini"


def test_pause(app: App) -> None:
    """⏸ suspend aussi la préparation à l'avance."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    with GameDatabase(app.db_path) as db:
        wait_until(lambda: db.count_unanalysed() == 0)
    api.set_background_paused(True)
    api.prepare_recent()
    app.settle()
    assert app.coach.requests == []
    api.set_background_paused(False)
    wait_until(lambda: app.done(1))


def test_cleared_cache_is_not_refilled_at_once(app: App) -> None:
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    api.prepare_recent()
    wait_until(lambda: app.done(1))
    api.clear_cache()
    app.settle()
    assert app.audios() == 0 and len(app.coach.requests) == 7
    for seq in (1, 2):  # au retour suivant à la liste (même deux fois de suite)
        if seq == 2:
            api.clear_cache()
        api.set_screen("home", seq)
        wait_until(lambda: app.done(1))
    assert len(app.coach.requests) == 21


def test_background_audio_does_not_hold_a_reading(app: App) -> None:
    """Une synthèse à l'avance qui traîne ne fait pas attendre une lecture demandée."""
    app.known(app.game(1), app.game(2))
    api = app.launch()
    api.save_player(None, "moi", None)
    started, release = threading.Event(), threading.Event()
    original = Synth.synthesize

    def slow(self: Synth, text: str) -> SpeechAudio:
        if text.startswith("Coup e") and not started.is_set():
            started.set()
            assert release.wait(5)
        return original(self, text)

    Synth.synthesize = slow  # type: ignore[method-assign]
    try:
        api.prepare_recent()
        assert started.wait(5)
        api.set_screen("game", 1)
        api.analyse_game("lichess", "g1")
        api.comment("lichess", "g1", 3, "white")
        before = time.monotonic()
        api.speak("lichess", "g1", 3, "white")
        assert time.monotonic() - before < 1
    finally:
        release.set()
        Synth.synthesize = original  # type: ignore[method-assign]


def test_memory_of_readings_is_left_alone(app: App) -> None:
    """Les audios préparés vont sur le disque, pas à la place des lectures gardées en mémoire."""
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    api.prepare_recent()
    wait_until(lambda: app.done(1))
    assert len(api._audio) == 0


def test_shutdown_during_the_preparation(app: App) -> None:
    app.known(app.game(1))
    api = app.launch()
    api.save_player(None, "moi", None)
    started, release = block(app, "e4")
    api.prepare_recent()
    assert started.wait(5)
    before = time.monotonic()
    api.shutdown()
    assert time.monotonic() - before < 2
    release.set()
    app.settle()
    assert app.coach.sans() == ["e4"]
