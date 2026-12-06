"""Tests de l'API appelée depuis le JavaScript (sans fenêtre)."""

import base64
import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import chess
import pytest
from conftest import FakeEngine, FakeLiveEngine, GameFactory

from chess_analyzer import __version__
from chess_analyzer.analysis.live import LiveAnalyzer
from chess_analyzer.config.secrets import MemoryKeyStore
from chess_analyzer.config.settings import (
    LiveSettings,
    Settings,
    SpeechSettings,
    load_settings,
    save_settings,
)
from chess_analyzer.downloads import ProgressCallback
from chess_analyzer.models import (
    CoachModel,
    CoachStyle,
    Game,
    MoveCategory,
    Site,
    SpeechAudio,
    SpeechEngine,
)
from chess_analyzer.sources import InMemorySource
from chess_analyzer.speech.tts import Speaker, SpeechError, Synthesizer
from chess_analyzer.storage.database import GameDatabase
from chess_analyzer.ui.analysis_service import AnalysisService
from chess_analyzer.ui.api import Api

SCHOLAR = '[Result "1-0"]\n\n1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'


def day(n: int) -> datetime:
    return datetime(2026, 11, n, 12, 0, tzinfo=UTC)


class Recorder:
    """Faux `publish` : enregistre ce qui serait envoyé à `window.state`."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    def __call__(self, key: str, value: Any) -> None:
        json.dumps(value)  # doit passer en JSON
        self.events.append((key, value))


@pytest.fixture
def remote_games(make_game: GameFactory) -> list[Game]:
    """Parties « sur les sites » : 3 Lichess de Pionnier, 1 Chess.com."""
    return [
        make_game(game_id="l1", date=day(1), pgn=SCHOLAR, white="Pionnier", black="a"),
        make_game(game_id="l2", date=day(2), pgn=SCHOLAR, white="b", black="Pionnier"),
        make_game(game_id="l3", date=day(3), pgn=SCHOLAR, white="Pionnier", black="c"),
        make_game(
            game_id="c1", site=Site.CHESSCOM, date=day(4), pgn=SCHOLAR, white="pionnier", black="d"
        ),
    ]


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "games.sqlite"


@pytest.fixture
def publish() -> Recorder:
    return Recorder()


@pytest.fixture
def api(db_path: Path, remote_games: list[Game], publish: Recorder) -> Api:
    def sources() -> list[InMemorySource]:
        return [
            InMemorySource(Site.LICHESS, remote_games, known_users=["Pionnier"]),
            InMemorySource(Site.CHESSCOM, remote_games, known_users=["pionnier"]),
        ]

    return Api(db_path, sources_factory=sources, publish=publish)


ACCOUNTS = [
    {"site": "lichess", "username": "Pionnier"},
    {"site": "chesscom", "username": "pionnier"},
]


# --- Synchronisation --------------------------------------------------------------------


def test_sync_downloads_and_reports(api: Api, publish: Recorder) -> None:
    """La synchro remplit la base, publie la progression et renvoie les bilans."""
    result = api.sync(ACCOUNTS)
    assert result["cancelled"] is False
    assert [(r["site"], r["added"], r["completed"]) for r in result["reports"]] == [
        ("lichess", 3, True),
        ("chesscom", 1, True),
    ]
    states = [value for key, value in publish.events if key == "sync"]
    assert states[0] == {"running": True, "report": None}
    assert states[-1]["running"] is False
    assert any(s["running"] and s["report"] for s in states)  # progression intermédiaire


def test_players_and_their_accounts(api: Api) -> None:
    """Un joueur a un pseudo par site (différents possibles) ; ses comptes portent l'état
    de synchronisation et le nombre de parties."""
    assert api.get_players() == []
    created = api.save_player(None, "Pionnier", "")
    assert created["chesscom"] is None
    assert created["accounts"] == [
        {
            "site": "lichess",
            "username": "Pionnier",
            "last_game_date": None,
            "synced_at": None,
            "game_count": 0,
        }
    ]
    player = api.save_player(created["player_id"], "Pionnier", "pionnier")
    api.sync(player["accounts"])
    [player] = api.get_players()
    accounts = {a["site"]: a for a in player["accounts"]}
    assert player["game_count"] == 4
    assert accounts["lichess"]["game_count"] == 3
    assert accounts["chesscom"]["game_count"] == 1
    assert accounts["lichess"]["last_game_date"].startswith("2026-11-03")
    json.dumps(player)


def test_delete_player(api: Api, publish: Recorder) -> None:
    """Retirer un compte supprime ses parties ; refusé pendant une mise à jour."""
    player = api.save_player(None, "Pionnier", "pionnier")
    api.sync(player["accounts"])
    assert api.delete_player(player["player_id"]) == {"deleted_games": 4}
    assert api.get_players() == []
    assert api.list_games()["total"] == 0
    with pytest.raises(LookupError, match="introuvable"):
        api.delete_player(player["player_id"])

    other = api.save_player(None, "Pionnier", None)
    api._sync_lock.acquire()
    try:
        with pytest.raises(RuntimeError, match="fin de la mise à jour"):
            api.delete_player(other["player_id"])
    finally:
        api._sync_lock.release()


def test_last_player(db_path: Path, tmp_path: Path) -> None:
    """Le dernier compte affiché est mémorisé, et oublié si le compte est retiré."""
    api = Api(db_path, sources_factory=list, settings_path=tmp_path / "config.toml")
    assert api.get_last_player() is None
    player = api.save_player(None, "Pionnier", None)
    api.set_last_player(player["player_id"])
    assert api.get_last_player() == player["player_id"]
    api.set_last_player(None)
    assert api.get_last_player() is None
    api.set_last_player(player["player_id"])
    api.delete_player(player["player_id"])
    assert api.get_last_player() is None


def test_save_player_errors(api: Api) -> None:
    """Aucun pseudo ou pseudo déjà pris : message en français."""
    with pytest.raises(ValueError, match="au moins un pseudo"):
        api.save_player(None, " ", None)
    api.save_player(None, "Pionnier", None)
    with pytest.raises(ValueError, match="déjà dans un autre compte"):
        api.save_player(None, "pionnier", "x")


def test_unknown_account_error_does_not_stop_others(api: Api) -> None:
    """Un pseudo inconnu donne une erreur dans son bilan, les autres comptes passent."""
    result = api.sync([{"site": "lichess", "username": "personne"}, ACCOUNTS[1]])
    first, second = result["reports"]
    assert first["error"] == "Joueur « personne » introuvable sur Lichess"
    assert second["added"] == 1


def test_invalid_sync_requests(api: Api) -> None:
    """Site inconnu ou pseudo vide : erreur claire, avant tout téléchargement."""
    with pytest.raises(ValueError, match="Site inconnu"):
        api.sync([{"site": "fics", "username": "x"}])
    with pytest.raises(ValueError, match="Pseudo vide"):
        api.sync([{"site": "lichess", "username": "  "}])


def test_only_one_sync_at_a_time(db_path: Path, remote_games: list[Game]) -> None:
    """Une deuxième synchro pendant la première est refusée."""
    started, release = threading.Event(), threading.Event()

    class SlowSource(InMemorySource):
        def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
            started.set()
            release.wait(5)
            return super().fetch_games(username, since)

    api = Api(db_path, sources_factory=lambda: [SlowSource(Site.LICHESS, remote_games)])
    worker = threading.Thread(target=api.sync, args=([ACCOUNTS[0]],))
    worker.start()
    assert started.wait(5)
    with pytest.raises(RuntimeError, match="déjà en cours"):
        api.sync([ACCOUNTS[0]])
    release.set()
    worker.join(5)
    assert api.sync([ACCOUNTS[0]])["cancelled"] is False  # le verrou est libéré


def test_cancel_sync(db_path: Path, make_game: GameFactory) -> None:
    """L'annulation arrête la synchro ; les parties reçues sont gardées."""
    many = [make_game(game_id=f"g{i}", date=day(1 + i % 20), white="Pionnier") for i in range(120)]
    api: Api

    class CancellingSource(InMemorySource):
        def fetch_games(self, username: str, since: datetime | None = None) -> Iterator[Game]:
            for i, game in enumerate(super().fetch_games(username, since)):
                if i == 60:
                    api.cancel_sync()
                yield game

    api = Api(db_path, sources_factory=lambda: [CancellingSource(Site.LICHESS, many)])
    result = api.sync([ACCOUNTS[0]])
    assert result["cancelled"] is True
    with GameDatabase(db_path) as db:
        assert 0 < db.count_games() < 120


def test_sources_are_closed(db_path: Path) -> None:
    """Les sources qui ont une méthode `close` sont fermées après la synchro."""
    closed: list[bool] = []

    class ClosableSource(InMemorySource):
        def close(self) -> None:
            closed.append(True)

    api = Api(db_path, sources_factory=lambda: [ClosableSource(Site.LICHESS, [], ["Pionnier"])])
    api.sync([ACCOUNTS[0]])
    assert closed == [True]


# --- Liste et ouverture des parties -----------------------------------------------------


def test_list_games(api: Api) -> None:
    """Liste filtrée par joueur et paginée, de la plus récente à la plus ancienne, en JSON."""
    api.sync(ACCOUNTS)
    everything = api.list_games()
    assert everything["total"] == 4
    assert [g["game_id"] for g in everything["games"]] == ["c1", "l3", "l2", "l1"]
    lichess_only = api.save_player(None, "pionnier", None)
    page = api.list_games(lichess_only["player_id"], limit=2, offset=1)
    assert page["total"] == 3
    assert [g["game_id"] for g in page["games"]] == ["l2", "l1"]
    with pytest.raises(LookupError, match="Compte introuvable"):
        api.list_games(999)
    json.dumps(everything)


def test_list_games_sorted(api: Api) -> None:
    """Tri sur une colonne, vu depuis le compte, avant la pagination."""
    everyone = api.save_player(None, "Pionnier", "pionnier")
    api.sync(ACCOUNTS)
    oldest = api.list_games(sort="date", descending=False)
    assert [g["game_id"] for g in oldest["games"]] == ["l1", "l2", "l3", "c1"]
    page = api.list_games(sort="opponent", descending=False, limit=2, offset=1)
    assert page["total"] == 4
    assert [g["game_id"] for g in page["games"]] == ["l2", "l3"]  # a, [b, c], d
    api.save_player(everyone["player_id"], "Pionnier", None)  # Lichess seulement
    mine = api.list_games(everyone["player_id"], sort="opponent", descending=True)
    assert mine["total"] == 3
    assert [g["game_id"] for g in mine["games"]] == ["l3", "l2", "l1"]
    with pytest.raises(ValueError, match="Tri inconnu"):
        api.list_games(sort="pseudo")


def test_open_game(api: Api) -> None:
    """Ouverture d'une partie : coups, positions, orientation du compte."""
    api.sync(ACCOUNTS)
    view = api.open_game("lichess", "l2", "pionnier")
    assert view["meta"]["game_id"] == "l2"
    assert view["orientation"] == "black"
    assert len(view["plies"]) == 7


def test_open_missing_game(api: Api) -> None:
    with pytest.raises(LookupError, match="introuvable"):
        api.open_game("lichess", "absente")


def test_private_helpers_are_not_exposed() -> None:
    """pywebview n'expose que les méthodes publiques : rien d'interne ne doit l'être."""
    public = {
        name for name in dir(Api) if not name.startswith("_") and callable(getattr(Api, name))
    }
    assert public == {
        "get_players",
        "save_player",
        "delete_player",
        "get_last_player",
        "set_last_player",
        "list_games",
        "open_game",
        "sync",
        "cancel_sync",
        "analyse_game",
        "set_background_paused",
        "background_status",
        "coach_status",
        "start_coach_check",
        "start_update_check",
        "update_status",
        "check_updates",
        "set_auto_update",
        "app_info",
        "restart_app",
        "comment",
        "get_settings",
        "set_coach_style",
        "set_coach_models",
        "set_claude",
        "set_api_key",
        "speak",
        "set_speech",
        "prepare_standard_audio",
        "prepare_comments",
        "prepare_recent",
        "set_prepare",
        "set_screen",
        "stop_comments",
        "test_coach",
        "start_position",
        "explore_move",
        "live_analyse",
        "live_stop",
        "set_live",
        "set_sound",
        "set_arrows",
        "play_line",
        "delete_voice",
        "cache_usage",
        "set_cache_budget",
        "clear_cache",
        "start_maintenance",
        "shutdown",
    }


# --- Analyse ----------------------------------------------------------------------------


@pytest.fixture
def analysed_api(db_path: Path, remote_games: list[Game], publish: Recorder) -> Iterator[Api]:
    """Api avec un service d'analyse à faux moteurs, arrière-plan en pause."""
    service = AnalysisService(db_path, lambda: [FakeEngine()], publish, depth=6)
    service.set_paused(True)

    def sources() -> list[InMemorySource]:
        return [InMemorySource(Site.LICHESS, remote_games, known_users=["Pionnier"])]

    api = Api(db_path, sources_factory=sources, publish=publish, analysis=service)
    api.sync([ACCOUNTS[0]])
    yield api
    service.shutdown()


def test_analyse_game(analysed_api: Api) -> None:
    """L'analyse renvoie positions et coups alignés, en JSON, et remplit le résumé."""
    view = analysed_api.analyse_game("lichess", "l1")
    assert view is not None
    assert (view["site"], view["game_id"], view["engine"]) == ("lichess", "l1", "Faux moteur")
    assert len(view["positions"]) == len(view["moves"]) + 1 == 8
    first = view["positions"][0]
    assert first["win_white"] == 50.0 and first["eval"] == "+0.00"
    assert first["arrows"][0]["rank"] == 1 and len(first["arrows"][0]["orig"]) == 2
    assert view["positions"][-1]["eval"] == "1-0"  # position matée
    assert view["moves"][0]["category_label"]
    # Bilan façon Chess.com : précision par phase, classement de la partie, flèches de
    # l'entraîneur, meilleure suite en UCI pour les branches.
    white = view["white"]
    assert set(white["phases"]) == {"opening", "middlegame", "endgame"}
    assert white["phases"]["opening"]["accuracy"] is not None
    assert "game_rating" in white
    move = view["moves"][0]
    assert {"phrase", "fault", "ep_before", "ep_after", "coach_arrows", "book_end"} <= set(move)
    assert set(move["text"]) == {"self", "opponent"} and move["text"]["self"]
    assert isinstance(first["best_pv"], list)
    json.dumps(view)
    games = {g["game_id"]: g for g in analysed_api.list_games()["games"]}
    assert games["l1"]["summary"]["engine"] == "Faux moteur"
    assert "game_rating" in games["l1"]["summary"]["white"]
    assert games["l2"]["summary"] is None


def test_background_controls(analysed_api: Api) -> None:
    """Pause et état de l'arrière-plan."""
    status = analysed_api.set_background_paused(True)
    assert status["paused"] is True
    assert status["total"] == 3
    background = analysed_api.background_status()
    assert background is not None and background["done"] == 0


def test_analysis_board(analysed_api: Api) -> None:
    """Échiquier d'analyse : départ et coup joué à la main (validé par Python)."""
    start = analysed_api.start_position()
    assert start["turn"] == "white" and len(start["dests"]) == 10
    ply = analysed_api.explore_move(start["fen"], "g1f3")
    assert ply["san"] == "Nf3" and ply["turn"] == "black"
    with pytest.raises(ValueError, match="Coup impossible"):
        analysed_api.explore_move(start["fen"], "e1e2")


def test_play_line(analysed_api: Api) -> None:
    """Branche « Expliquer » / « Meilleur » : une suite UCI jouée par Python."""
    start = analysed_api.start_position()
    plies = analysed_api.play_line(start["fen"], ["e2e4", "e7e5", "g1f3"])
    assert [p["san"] for p in plies] == ["e4", "e5", "Nf3"]
    assert [(p["move_number"], p["is_white"]) for p in plies] == [(1, True), (1, False), (2, True)]
    assert plies[-1]["turn"] == "black" and plies[-1]["dests"]
    assert analysed_api.play_line(start["fen"], []) == []
    with pytest.raises(ValueError, match="Coup impossible dans la suite : e7e5"):
        analysed_api.play_line(start["fen"], ["e2e4", "e7e5", "e7e5"])


@pytest.fixture
def live_api(
    db_path: Path, publish: Recorder, tmp_path: Path
) -> Iterator[tuple[Api, FakeLiveEngine]]:
    """Api avec l'analyse en direct sur un faux moteur (5 profondeurs)."""
    engine = FakeLiveEngine(depths=5)
    settings = LiveSettings(time_s=8, lines=2, threads=2, hash_mb=32)
    save_settings(replace(Settings(), live=settings), tmp_path / "config.toml")
    live = LiveAnalyzer(settings, lambda s: engine, min_interval_s=0)
    service = AnalysisService(db_path, lambda: [FakeEngine()], publish, depth=6)
    service.set_paused(True)
    api = Api(
        db_path,
        publish=publish,
        analysis=service,
        settings_path=tmp_path / "config.toml",
        live=live,
    )
    yield api, engine
    live.shutdown()
    service.shutdown()


def wait_until(predicate: Callable[[], Any], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "délai dépassé"
        time.sleep(0.01)


def finals(publish: Recorder) -> list[dict[str, Any]]:
    return [v for k, v in publish.events if k == "live" and v.get("done")]


def test_live_analysis_publishes_depths_and_caches(
    live_api: tuple[Api, FakeLiveEngine], publish: Recorder
) -> None:
    """Profondeurs publiées dans `live` (flèches selon les lignes), puis résultat final gardé."""
    api, engine = live_api
    api.live_analyse(chess.STARTING_FEN)
    wait_until(lambda: finals(publish))
    updates = [v for k, v in publish.events if k == "live"]
    assert [u["depth"] for u in updates] == [1, 2, 3, 4, 5, 5]
    final = updates[-1]
    assert final["fen"] == chess.STARTING_FEN and final["time_s"] == 8
    assert final["engine"] == "Faux Stockfish" and final["error"] is None
    assert len(final["view"]["arrows"]) == 2 and final["view"]["best_line"]
    json.dumps(final)
    api.live_analyse(chess.STARTING_FEN)  # même position, mêmes réglages : cache
    wait_until(lambda: len(finals(publish)) == 2)
    assert len(engine.calls) == 1


def test_set_live(live_api: tuple[Api, FakeLiveEngine], publish: Recorder) -> None:
    """Réglages bornés, enregistrés, appliqués à la recherche suivante ; erreurs en français."""
    api, engine = live_api
    live = api.get_settings()["live"]
    assert (live["time_s"], live["lines"], live["threads"], live["hash_mb"]) == (8, 2, 2, 32)
    assert live["time_choices"] == [4, 6, 8, 10, 12] and live["max_lines"] == 3
    assert live["cpu_count"] >= 1 and 16 in live["hash_choices"]
    live = api.set_live({"time_s": 4, "lines": 3})["live"]
    assert (live["time_s"], live["lines"]) == (4, 3)
    api.live_analyse(chess.STARTING_FEN)  # réglages différents : pas le même cache
    wait_until(lambda: finals(publish))
    assert engine.calls[-1] == (chess.STARTING_FEN, 4, 3)
    assert len(finals(publish)[-1]["view"]["arrows"]) == 3
    for bad, message in (
        ({"time_s": 5}, "Temps d'analyse invalide"),
        ({"lines": 4}, "Nombre de lignes invalide"),
        ({"threads": 0}, "Nombre de cœurs invalide"),
        ({"hash_mb": 100}, "Mémoire invalide"),
        ({"vitesse": 1}, "inconnu"),
    ):
        with pytest.raises(ValueError, match=message):
            api.set_live(bad)


def test_live_unavailable(api: Api) -> None:
    with pytest.raises(RuntimeError, match="indisponible"):
        api.live_analyse(chess.STARTING_FEN)
    api.live_stop()  # sans effet


def test_analysis_unavailable(api: Api) -> None:
    """Sans service d'analyse, `analyse_game` le dit clairement."""
    assert api.background_status() is None
    with pytest.raises(RuntimeError, match="indisponible"):
        api.analyse_game("lichess", "l1")


# --- Coach et paramètres ------------------------------------------------------------------


class FakeCoach:
    """Faux coach : répond en citant le coup ; compte les appels."""

    def __init__(self) -> None:
        from chess_analyzer.models import ModelCheck

        self.requests: list[Any] = []
        self.checks = 0
        self.main_checks = 0
        self.preloaded: list[CoachModel] = []
        self.results = [
            ModelCheck("gemini", "gemini/a", True, None, "fonctionne", "", 0.6),
            ModelCheck("groq", "groq/b", False, "auth", "clé refusée", "Invalid API Key"),
        ]
        # Modèle qui répond aux commentaires, et ceux sautés avant lui.
        self.answer = ("gemini", "gemini/test")
        self.failures: tuple[str, ...] = ()

    def check(self) -> list[Any]:
        self.checks += 1
        return self.results

    def check_main(self) -> list[Any]:
        self.main_checks += 1
        return self.results

    def preload_if_preferred(self) -> None:
        pass

    def preload_for(self, model: CoachModel) -> None:
        self.preloaded.append(model)

    def preferred(self) -> Any:
        return CoachModel("gemini", "gemini/test")

    def comment(self, request: Any, only_preferred: bool = False) -> Any:
        from chess_analyzer.models import CoachResponse

        self.requests.append(request)
        return CoachResponse(f"Commentaire de {request.san}.", *self.answer, 0.5, self.failures)


class FakeSynth:
    """Faux synthétiseur : simule un téléchargement de voix, puis renvoie le texte encodé."""

    def __init__(
        self, engine: SpeechEngine, voice: str, on_download: ProgressCallback | None
    ) -> None:
        self.engine, self.voice, self.on_download = engine, voice, on_download
        self.texts: list[str] = []

    def synthesize(self, text: str) -> SpeechAudio:
        if self.engine is SpeechEngine.EDGE:
            raise SpeechError("edge-tts : pas de réseau")
        if self.on_download and not self.texts:
            self.on_download(50, 100)
            self.on_download(100, 100)
        self.texts.append(text)
        return SpeechAudio(text.encode(), "audio/wav", self.engine, self.voice)


@pytest.fixture
def synths() -> list[FakeSynth]:
    return []


@pytest.fixture
def coach_api(
    db_path: Path,
    remote_games: list[Game],
    publish: Recorder,
    tmp_path: Path,
    synths: list[FakeSynth],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[Api, FakeCoach, MemoryKeyStore]]:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))  # aucune voix installée
    # Le faux moteur classe tous les coups « meilleur » : sans ce remplacement, ils
    # recevraient tous un commentaire standard et le coach ne serait jamais appelé.
    monkeypatch.setattr("chess_analyzer.ui.api.standard_comment_for", lambda *a, **k: None)
    # Piper explicitement (edge-tts, le défaut, demande le réseau) : tests hors ligne.
    save_settings(Settings().with_speech(engine=SpeechEngine.PIPER), tmp_path / "config.toml")
    service = AnalysisService(db_path, lambda: [FakeEngine()], publish, depth=6)
    service.set_paused(True)
    coach, keys = FakeCoach(), MemoryKeyStore({"gemini": "cle-secrete-de-test"})

    def factory(
        engine: SpeechEngine, voice: str, on_download: ProgressCallback | None
    ) -> Synthesizer:
        synths.append(FakeSynth(engine, voice, on_download))
        return synths[-1]

    def sources() -> list[InMemorySource]:
        return [InMemorySource(Site.LICHESS, remote_games, known_users=["Pionnier"])]

    api = Api(
        db_path,
        sources_factory=sources,
        publish=publish,
        analysis=service,
        coach=coach,  # type: ignore[arg-type]
        keys=keys,
        settings_path=tmp_path / "config.toml",
        speaker=Speaker(SpeechSettings(), factory),
    )
    api.sync([ACCOUNTS[0]])
    yield api, coach, keys
    service.shutdown()


def test_comment_uses_analysis_and_cache(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    """Le commentaire porte sur le bon coup, avec le style courant, et est mis en cache."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    result = api.comment("lichess", "l1", 3)
    assert result == {
        "text": "Commentaire de Bc4.",
        "provider": "gemini",
        "provider_label": "Gemini (Google)",
        "model": "gemini/test",
        "duration_s": 0.5,
        "failures": [],
        "fallback": False,
    }
    assert coach.requests[0].san == "Bc4"
    assert coach.requests[0].style is CoachStyle.COACH
    api.comment("lichess", "l1", 3)
    assert len(coach.requests) == 1  # cache
    api.set_coach_style("short")
    api.comment("lichess", "l1", 3)
    assert coach.requests[-1].style is CoachStyle.SHORT  # autre style : nouvel appel


def test_standard_comment_without_llm(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Coup théorique, meilleur ou bon coup : la phrase du coup (`coach/ideas.py`), sans appel
    au coach."""
    from chess_analyzer.coach import standard

    monkeypatch.setattr("chess_analyzer.ui.api.standard_comment_for", standard.standard_comment_for)
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    result = api.comment("lichess", "l1", 1)  # 1. e4 : coup théorique
    assert result["provider"] == "standard"
    assert result["provider_label"] == "Commentaire standard"
    assert "prend le centre" in result["text"]  # 1. e4 : pion central, fou libéré
    assert coach.requests == []


def test_reanalysis_keeps_comments_of_unchanged_moves(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
) -> None:
    """Partie rouverte, coup classé pareil : le commentaire est gardé (pas de nouvel appel LLM)."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    assert len(coach.requests) == 1


def test_reanalysis_drops_comments_of_changed_moves(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Réanalyse qui classe autrement un coup : son commentaire (contredit) est refait."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    api.comment("lichess", "l1", 4)
    service = api._analysis
    assert service is not None
    original = service.analyse_now

    def reclassified(site: Site, game_id: str) -> Any:
        analysis = original(site, game_id)
        moves = list(analysis.report.moves)
        moves[2] = replace(moves[2], category=MoveCategory.BLUNDER)  # demi-coup 3
        return replace(analysis, report=replace(analysis.report, moves=tuple(moves)))

    monkeypatch.setattr(service, "analyse_now", reclassified)
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    api.comment("lichess", "l1", 4)
    assert len(coach.requests) == 3  # seul le demi-coup 3 est recommenté


def test_comment_of_an_old_analysis_is_not_cached(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
) -> None:
    """Partie reclassée pendant l'appel au LLM : le commentaire n'est pas gardé en cache."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    original = coach.comment
    service = api._analysis
    assert service is not None
    analyse = service.analyse_now

    def reclassified(site: Site, game_id: str) -> Any:
        analysis = analyse(site, game_id)
        moves = list(analysis.report.moves)
        moves[2] = replace(moves[2], category=MoveCategory.BLUNDER)  # demi-coup 3
        return replace(analysis, report=replace(analysis.report, moves=tuple(moves)))

    def reanalysed_meanwhile(request: Any, only_preferred: bool = False) -> Any:
        coach.comment = original  # type: ignore[method-assign]
        service.analyse_now = reclassified  # type: ignore[method-assign]
        api.analyse_game("lichess", "l1")
        return original(request)

    coach.comment = reanalysed_meanwhile  # type: ignore[method-assign]
    assert api.comment("lichess", "l1", 3)["text"] == "Commentaire de Bc4."
    assert api._comments == {}
    api.comment("lichess", "l1", 3)
    assert len(coach.requests) == 2  # recalculé avec la nouvelle analyse


def test_reopening_during_a_comment_does_not_ask_twice(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
) -> None:
    """Partie rouverte (même analyse) pendant l'appel au LLM : un seul appel, gardé. Le verrou
    du commentaire était retiré, et l'IA pouvait être appelée deux fois (quota)."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    original = coach.comment
    started, release = threading.Event(), threading.Event()

    def slow(request: Any, only_preferred: bool = False) -> Any:
        started.set()
        release.wait(5)
        return original(request)

    coach.comment = slow  # type: ignore[method-assign]
    threads = [threading.Thread(target=api.comment, args=("lichess", "l1", 3))]
    threads[0].start()
    started.wait(5)
    api.analyse_game("lichess", "l1")
    threads.append(threading.Thread(target=api.comment, args=("lichess", "l1", 3)))
    threads[1].start()
    time.sleep(0.1)
    release.set()
    for thread in threads:
        thread.join(5)
    assert len(coach.requests) == 1
    (kept,) = api._comments.values()
    assert "stored" not in kept  # le résultat de l'appel en cours, gardé en mémoire


def test_caches_of_forgotten_games_are_dropped(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commentaires, verrous et couleur d'une partie sortie des analyses gardées : oubliés."""
    monkeypatch.setattr("chess_analyzer.ui.api.KEPT_ANALYSES", 1)
    api, _, _ = coach_api
    api.analyse_game("lichess", "l1")
    api.prepare_comments("lichess", "l1", "white")
    api.stop_comments()
    api.comment("lichess", "l1", 3)
    assert api._comments and api._comment_locks and api._viewers
    api.analyse_game("lichess", "l2")
    assert not any(k[1] == "l1" for k in [*api._comments, *api._comment_locks])
    assert ("lichess", "l1") not in api._viewers


def test_comment_requires_analysis(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    api, _, _ = coach_api
    with pytest.raises(LookupError, match="rouvre"):
        api.comment("lichess", "l2", 1)


def test_settings_never_expose_keys(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    """Les paramètres disent si une clé est configurée, jamais sa valeur."""
    api, _, _ = coach_api
    settings = api.get_settings()
    assert "cle-secrete-de-test" not in json.dumps(settings)
    providers = {p["id"]: p for p in settings["providers"]}
    assert providers["gemini"]["configured"] is True
    assert providers["groq"]["configured"] is False
    assert providers["anthropic"]["in_chain"] is True  # chaîne par défaut
    assert providers["claude-code"]["needs_key"] is False
    assert providers["gemini"]["needs_key"] is True
    assert settings["coach_style"] == "coach"
    assert [s["value"] for s in settings["styles"]] == ["coach", "short", "detailed"]


def test_set_api_key(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    """Enregistrer puis effacer une clé ; la réponse ne contient que l'état."""
    api, _, keys = coach_api
    assert api.set_api_key("groq", "cle-groq") == {"provider": "groq", "configured": True}
    assert keys.get("groq") == "cle-groq"
    assert api.set_api_key("groq", "") == {"provider": "groq", "configured": False}
    with pytest.raises(ValueError, match="pas de clé"):
        api.set_api_key("claude-code", "cle")
    with pytest.raises(ValueError, match="inconnu"):
        api.set_api_key("openrouter", "x")


def test_set_coach_style_is_saved(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], tmp_path: Path
) -> None:
    api, _, _ = coach_api
    assert api.set_coach_style("detailed")["coach_style"] == "detailed"
    assert 'style = "detailed"' in (tmp_path / "config.toml").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="Style inconnu"):
        api.set_coach_style("bavard")


def test_set_coach_models_reorders_chain(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], tmp_path: Path
) -> None:
    """L'ordre d'essai est enregistré et appliqué tout de suite au coach."""
    api, coach, _ = coach_api
    models = [m["model"] for m in api.get_settings()["models"]]
    reordered = [models[1], models[0], *models[2:]]
    settings = api.set_coach_models(reordered)
    assert [m["model"] for m in settings["models"]] == reordered
    assert [m.model for m in coach.models] == reordered  # type: ignore[attr-defined]
    saved = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert saved.index(reordered[0]) < saved.index(reordered[1])
    with pytest.raises(ValueError, match="Ordre invalide"):
        api.set_coach_models(reordered[:-1])
    with pytest.raises(ValueError, match="Ordre invalide"):
        api.set_coach_models([*reordered[:-1], "openai/gpt-4o"])


def test_set_claude_model_and_effort(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], tmp_path: Path
) -> None:
    """Modèle et effort de Claude : enregistrés, appliqués tout de suite au coach ; le modèle
    change les deux maillons Claude (abonnement et clé API) ; Sonnet low par défaut."""
    api, coach, _ = coach_api
    claude = api.get_settings()["claude"]
    assert (claude["model"], claude["effort"]) == ("claude-sonnet-5-5", "low")
    assert [m["value"] for m in claude["models"]] == [
        "claude-haiku-5-5",
        "claude-sonnet-5-5",
        "claude-opus-5-5",
        "claude-fable-5-2",
    ]
    assert [e["value"] for e in claude["efforts"]] == ["low", "medium", "high", "xhigh", "max"]
    api._check = (time.monotonic(), {"results": []})  # test des clés gardé

    settings = api.set_claude({"effort": "high"})
    assert settings["claude"]["effort"] == "high"
    assert coach.effort == "high"  # type: ignore[attr-defined]
    assert api._check is not None  # le test des clés est fait en effort faible : toujours bon

    settings = api.set_claude({"model": "claude-opus-5-5"})
    assert (settings["claude"]["model"], settings["claude"]["effort"]) == (
        "claude-opus-5-5",
        "high",
    )
    assert [m["model"] for m in settings["models"]][:2] == [
        "claude-opus-5-5",
        "anthropic/claude-opus-5-5",
    ]
    assert [m.model for m in coach.models][:2] == [  # type: ignore[attr-defined]
        "claude-opus-5-5",
        "anthropic/claude-opus-5-5",
    ]
    assert api._check is None  # autre modèle : à retester
    saved = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert 'claude_effort = "high"' in saved and '"anthropic/claude-opus-5-5"' in saved

    for bad in ({"model": "gpt-5"}, {"effort": "ultra"}, {"model": 3}):
        with pytest.raises(ValueError, match="inconnu"):
            api.set_claude(bad)
    assert api.get_settings()["claude"]["model"] == "claude-opus-5-5"  # rien de changé


# --- Lecture à voix haute -----------------------------------------------------------------


def test_speak_returns_data_uri_and_caches(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], synths: list[FakeSynth], publish: Recorder
) -> None:
    """Le texte lu est celui du commentaire en cache ; l'audio est un data URI, gardé."""
    api, _, _ = coach_api
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    result = api.speak("lichess", "l1", 3)
    encoded = base64.b64encode(b"Commentaire de fou c4.").decode()
    assert result == {
        "audio": f"data:audio/wav;base64,{encoded}",
        "engine": "piper",
        "voice": "fr_FR-siwis-medium",
        "note": None,
    }
    speech_events = [v for k, v in publish.events if k == "speech"]
    assert speech_events[0] == {
        "status": "downloading",
        "voice": "fr_FR-siwis-medium",
        "received": 50,
        "total": 100,
    }
    assert speech_events[-1] == {"status": "idle"}
    api.speak("lichess", "l1", 3)
    assert synths[0].texts == ["Commentaire de fou c4."]  # cache
    # Sans téléchargement, rien n'est publié : publier attend la page (voix retardée).
    publish.events.clear()
    api.comment("lichess", "l1", 5)
    api.speak("lichess", "l1", 5)
    assert len(synths[0].texts) == 2
    assert [v for k, v in publish.events if k == "speech"] == []


def test_speak_requires_comment(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    api, _, _ = coach_api
    api.analyse_game("lichess", "l1")
    with pytest.raises(LookupError, match="Aucun commentaire"):
        api.speak("lichess", "l1", 3)


def test_speak_fallback_is_not_cached(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], synths: list[FakeSynth]
) -> None:
    """edge-tts en échec : Piper avec une note, et on réessaiera edge-tts la fois suivante."""
    api, _, _ = coach_api
    api.set_speech({"engine": "edge"})
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    result = api.speak("lichess", "l1", 3)
    assert result["engine"] == "piper"
    assert "pas de réseau" in result["note"]
    api.speak("lichess", "l1", 3)
    piper = next(s for s in synths if s.engine is SpeechEngine.PIPER)
    assert len(piper.texts) == 2


def test_speech_settings(coach_api: tuple[Api, FakeCoach, MemoryKeyStore], tmp_path: Path) -> None:
    api, _, _ = coach_api
    speech = api.get_settings()["speech"]
    assert speech["engine"] == "piper"
    assert speech["autoplay"] is True
    assert [v["name"] for v in speech["piper_voices"]] == ["fr_FR-siwis-medium", "fr_FR-tom-medium"]
    assert speech["piper_voices"][0]["installed"] is False
    assert speech["piper_voices"][0]["size_mb"] == 63
    assert {e["value"] for e in speech["engines"]} == {"piper", "edge"}
    assert "pip install" in speech["edge_install_hint"]

    speech = api.set_speech({"piper_voice": "fr_FR-tom-medium", "autoplay": False})["speech"]
    assert (speech["piper_voice"], speech["autoplay"]) == ("fr_FR-tom-medium", False)
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert 'piper_voice = "fr_FR-tom-medium"' in text and "autoplay = false" in text
    for bad, match in [
        ({"engine": "robot"}, "Moteur inconnu"),
        ({"piper_voice": "fr_FR-x-low"}, "Voix inconnue"),
        ({"edge_voice": "en-US-X"}, "Voix inconnue"),
        ({"volume": 3}, "Paramètre inconnu"),
    ]:
        with pytest.raises(ValueError, match=match):
            api.set_speech(bad)


def test_sound_settings(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    """Son des pièces : renvoyé avec les paramètres, volume borné, clés inconnues refusées."""
    api, _, _ = coach_api
    assert api.get_settings()["sound"] == {"move": True, "volume": 50}
    assert api.set_sound({"move": False})["sound"] == {"move": False, "volume": 50}
    assert api.set_sound({"volume": 140})["sound"]["volume"] == 100
    assert api.set_sound({"volume": 32.6})["sound"]["volume"] == 33
    with pytest.raises(ValueError, match="Volume invalide"):
        api.set_sound({"volume": "fort"})
    with pytest.raises(ValueError, match="inconnu"):
        api.set_sound({"pitch": 2})


def test_arrow_settings(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    """Flèches sur l'échiquier : 4 choix, enregistrés, valeur inconnue refusée."""
    api, _, _ = coach_api
    board = api.get_settings()["board"]
    assert board["arrows"] == "coach+best"
    assert [m["value"] for m in board["arrow_modes"]] == ["coach+best", "best", "coach", "none"]
    assert api.set_arrows("best")["board"]["arrows"] == "best"
    assert api.get_settings()["board"]["arrows"] == "best"
    with pytest.raises(ValueError, match="flèches"):
        api.set_arrows("partout")


def test_speak_without_speaker(api: Api) -> None:
    with pytest.raises(RuntimeError, match="indisponible"):
        api.speak("lichess", "l1", 1)


def wait_prepared(api: Api) -> None:
    """Attend la fin de la pré-génération des phrases standards (thread de l'API)."""
    import time

    for _ in range(200):
        if api._prepare_thread is None:
            return
        time.sleep(0.01)
    raise AssertionError("pré-génération trop longue")


def test_standard_audio_prepared_and_kept(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    synths: list[FakeSynth],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changer de voix pré-génère les phrases générales fixes ; ensuite, plus de synthèse."""
    # (le faux edge-tts de ces tests est toujours hors ligne)
    from chess_analyzer.coach import standard
    from chess_analyzer.speech.cache import AudioCache

    api, _, _ = coach_api
    assert api.prepare_standard_audio() is False  # pas de cache audio
    assert api._speaker is not None
    api._speaker.cache = AudioCache(tmp_path / "audio")
    # edge-tts est « hors ligne » dans ces tests : voix Piper, supposée installée
    monkeypatch.setattr("chess_analyzer.speech.tts.installed_voice", lambda voice: tmp_path)
    api.set_speech({"piper_voice": "fr_FR-tom-medium"})
    wait_prepared(api)
    standard_dir = tmp_path / "audio" / "standard" / "piper-fr_FR-tom-medium"
    assert len(list(standard_dir.iterdir())) == len(standard.all_standard_texts())

    # Un coup sans idée reconnue : phrase générale fixe, déjà sur disque.
    general = standard.all_standard_texts()[0]
    monkeypatch.setattr("chess_analyzer.ui.api.standard_comment_for", lambda *a, **k: general)
    api.analyse_game("lichess", "l1")
    assert api.comment("lichess", "l1", 1)["provider"] == "standard"
    before = sum(len(s.texts) for s in synths)
    assert api.speak("lichess", "l1", 1)["voice"] == "fr_FR-tom-medium"
    assert sum(len(s.texts) for s in synths) == before  # lu depuis le disque


# --- Préparation des commentaires en tâche de fond -----------------------------------------


def wait_comments(publish: Recorder, game_id: str = "l1") -> dict[str, Any]:
    """Dernière publication `comments` une fois la préparation terminée."""
    import time

    for _ in range(500):
        done = [v for k, v in publish.events if k == "comments" and v["game_id"] == game_id]
        if done and not done[-1]["running"]:
            return done[-1]
        time.sleep(0.01)
    raise AssertionError("préparation trop longue")


def test_prepare_comments_for_both_sides(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    publish: Recorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Les coups du joueur et ceux de son adversaire (« Ton adversaire… », choix de Florian,
    05/12/2026) ; commentaires ensuite servis depuis le cache."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")  # 1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7#
    # (le faux moteur ne trouve aucune faute : l'ordre de la partie)
    assert api.prepare_comments("lichess", "l1", "white") == {"plies": [1, 2, 3, 4, 5, 6, 7]}
    done = wait_comments(publish)
    assert done["ready"] == [1, 2, 3, 4, 5, 6, 7] and done["error"] is None
    assert [(r.san, r.by_opponent) for r in coach.requests] == [
        ("e4", False),
        ("e5", True),
        ("Bc4", False),
        ("Nc6", True),
        ("Qh5", False),
        ("Nf6", True),
        ("Qxf7#", False),
    ]
    api.comment("lichess", "l1", 3)
    api.comment("lichess", "l1", 4)
    assert len(coach.requests) == 7  # déjà prêts
    with pytest.raises(ValueError, match="Couleur"):
        api.prepare_comments("lichess", "l1", "vert")


def test_opponent_moves_are_prepared_in_the_opponent_voice(
    analysed_api: Api, publish: Recorder
) -> None:
    """Sans IA : la phrase d'un coup de l'adversaire est dite à son sujet (« Ton adversaire… »)."""
    view = analysed_api.analyse_game("lichess", "l1")
    assert view is not None
    analysed_api.prepare_comments("lichess", "l1", "white")
    wait_comments(publish)
    texts = [move["text"] for move in view["moves"]]
    assert texts[1]["opponent"] != texts[1]["self"]
    assert analysed_api.comment("lichess", "l1", 2)["text"] == texts[1]["opponent"]
    assert analysed_api.comment("lichess", "l1", 1)["text"] == texts[0]["self"]


def test_user_request_during_preparation_is_not_duplicated(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    publish: Recorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Demander le coup que la tâche de fond génère déjà : un seul appel au coach."""
    from chess_analyzer.models import CoachResponse

    api, coach, _ = coach_api
    started, release = threading.Event(), threading.Event()
    original = coach.comment

    def slow_comment(request: Any, only_preferred: bool = False) -> CoachResponse:
        if request.san == "e5":
            started.set()
            assert release.wait(5)
        return original(request)

    coach.comment = slow_comment  # type: ignore[method-assign]
    api.analyse_game("lichess", "l1")
    api.prepare_comments("lichess", "l1", "black")  # 1...e5 d'abord
    assert started.wait(5)
    user = threading.Thread(target=api.comment, args=("lichess", "l1", 2))
    user.start()
    time.sleep(0.1)
    release.set()
    user.join(5)
    wait_comments(publish)
    assert [r.san for r in coach.requests].count("e5") == 1


def test_stop_comments(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    publish: Recorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retour à la liste : la préparation s'arrête (ce qui est prêt reste en cache)."""
    from chess_analyzer.models import CoachResponse

    api, coach, _ = coach_api
    started, release = threading.Event(), threading.Event()
    original = coach.comment

    def slow_comment(request: Any, only_preferred: bool = False) -> CoachResponse:
        started.set()
        assert release.wait(5)
        return original(request)

    coach.comment = slow_comment  # type: ignore[method-assign]
    api.analyse_game("lichess", "l1")
    api.prepare_comments("lichess", "l1", "white")
    assert started.wait(5)
    api.stop_comments()
    release.set()
    time.sleep(0.3)
    assert len(coach.requests) == 1  # seul le commentaire déjà lancé est allé au bout


def test_test_coach_is_cached_and_reset_by_key_change(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
) -> None:
    """Test des clés : gardé 10 min, refait avec `force` ou quand une clé change."""
    api, coach, _ = coach_api
    result = api.test_coach()
    assert result is not None
    assert [(r["provider"], r["ok"], r["reason"]) for r in result["results"]] == [
        ("gemini", True, "fonctionne"),
        ("groq", False, "clé refusée"),
    ]
    assert "cle-secrete-de-test" not in json.dumps(result)
    api.test_coach()
    assert coach.checks == 1  # cache
    api.test_coach(force=True)
    assert coach.checks == 2
    api.set_api_key("groq", "nouvelle")
    api.test_coach()
    assert coach.checks == 3  # clé changée : nouveau test


def test_comment_from_the_viewer_side(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    """Le même coup vu par chaque camp : deux commentaires, « ton adversaire » pour l'autre."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 1, "white")  # 1. e4 : coup du joueur
    api.comment("lichess", "l1", 1, "black")  # même coup, vu des noirs : celui de l'adversaire
    assert [r.by_opponent for r in coach.requests] == [False, True]
    api.comment("lichess", "l1", 1, "black")
    assert len(coach.requests) == 2  # en cache, par camp
    assert api.speak("lichess", "l1", 1, "black")["audio"].startswith("data:")


# --- Coach en service (barre d'état) ------------------------------------------------------


def coach_states(publish: Recorder) -> list[dict[str, Any]]:
    return [value for key, value in publish.events if key == "coach"]


def test_coach_status_after_check(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], publish: Recorder
) -> None:
    """Test des clés : le premier qui répond est en service ; repli si ce n'est pas le
    premier qui a sa clé (un maillon sans clé ne compte pas)."""
    from chess_analyzer.models import ModelCheck

    api, coach, _ = coach_api
    assert api.coach_status() is None
    coach.results = [
        ModelCheck("claude-code", "claude-sonnet-5-5", False, "no_key", "non installé : sauté"),
        ModelCheck("gemini", "gemini/a", True, None, "fonctionne", "", 0.6),
    ]
    api.test_coach(force=True)
    status = api.coach_status()
    assert status is not None and status["state"] == "ok" and status["reason"] is None
    assert status["active"] == {
        "provider": "gemini",
        "label": "Gemini (Google)",
        "model": "gemini/a",
    }
    coach.results = [
        ModelCheck("claude-code", "claude-sonnet-5-5", False, "auth", "connexion à refaire"),
        ModelCheck("gemini", "gemini/a", True, None, "fonctionne", "", 0.6),
    ]
    api.test_coach(force=True)
    status = coach_states(publish)[-1]
    assert status["state"] == "fallback" and status["source"] == "test"
    assert status["preferred"]["label"] == "Claude Code (abonnement)"
    assert status["reason"] == "Claude Code (abonnement) : connexion à refaire"
    coach.results = [ModelCheck("gemini", "gemini/a", False, "rate_limit", "quota dépassé")]
    api.test_coach(force=True)
    assert coach_states(publish)[-1]["state"] == "none"
    json.dumps(coach_states(publish))


def test_chain_alerts_only_for_main_and_first_fallback() -> None:
    """Alerte rouge si le moteur principal ou le 1er repli ne répond pas ; un moteur
    fonctionne si l'un de ses modèles répond ; un maillon sans clé ne compte pas ; les
    moteurs plus loin dans la chaîne ne sont pas signalés."""
    from chess_analyzer.models import ModelCheck
    from chess_analyzer.ui.serialize import chain_alerts

    def ok(provider_id: str, model: str) -> ModelCheck:
        return ModelCheck(provider_id, model, True, None, "fonctionne", "", 0.5)

    skipped = ModelCheck("anthropic", "anthropic/x", False, "no_key", "sans clé : sauté")
    quota = ModelCheck("gemini", "gemini/flash", False, "rate_limit", "quota dépassé")
    refused = ModelCheck("groq", "groq/b", False, "auth", "clé refusée")
    login = ModelCheck("claude-code", "sonnet", False, "auth", "connexion à refaire")
    # Cas de Florian : gemini-flash en quota, mais gemini-flash-lite répond.
    chain = [ok("claude-code", "sonnet"), skipped, ok("gemini", "gemini/lite"), quota, refused]
    assert chain_alerts(chain) == []
    # Tout le fournisseur Gemini en panne : c'est le 1er repli (Anthropic, sans clé, sauté).
    assert chain_alerts([ok("claude-code", "sonnet"), skipped, quota, refused]) == [
        "Gemini (Google), 1er repli : quota dépassé"
    ]
    assert chain_alerts([login, skipped, ok("gemini", "gemini/lite"), refused]) == [
        "Claude Code (abonnement), principal : connexion à refaire"
    ]
    assert chain_alerts([login, quota, ok("groq", "groq/b")]) == [
        "Claude Code (abonnement), principal : connexion à refaire",
        "Gemini (Google), 1er repli : quota dépassé",
    ]
    assert chain_alerts([skipped]) == []


def test_test_coach_returns_alerts(coach_api: tuple[Api, FakeCoach, MemoryKeyStore]) -> None:
    """Le résultat du test des clés porte les alertes de la barre d'état."""
    api, _, _ = coach_api
    result = api.test_coach()
    assert result is not None
    assert result["alerts"] == ["Groq, 1er repli : clé refusée"]


def test_coach_status_after_comment(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], publish: Recorder
) -> None:
    """Chaque commentaire du LLM met l'état à jour ; un repli est signalé dans le commentaire."""
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    first = api.comment("lichess", "l1", 2)  # commentaire standard remplacé : appel au coach
    assert first["fallback"] is False and coach_states(publish)[-1]["state"] == "ok"
    coach.answer = ("groq", "groq/b")
    coach.failures = ("Gemini (Google) : quota dépassé",)
    second = api.comment("lichess", "l1", 4)
    assert second["fallback"] is True
    status = coach_states(publish)[-1]
    assert (status["state"], status["source"]) == ("fallback", "comment")
    assert status["reason"] == "Gemini (Google) : quota dépassé"


def test_start_coach_check_runs_in_background(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], publish: Recorder
) -> None:
    api, coach, _ = coach_api
    assert api.start_coach_check() is True
    deadline = time.monotonic() + 2
    while not coach_states(publish) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert coach_states(publish)[-1]["state"] == "ok"
    assert (coach.main_checks, coach.checks) == (1, 0)  # test réduit (quota)
    api.test_coach()  # ⚙ Paramètres : toute la chaîne, le test du démarrage ne suffit pas
    assert coach.checks == 1 and coach.preloaded == []


# --- Mises à jour automatiques ------------------------------------------------------------


def test_updates_are_off_outside_an_installation(api: Api) -> None:
    """Dépôt de développement : pas de recherche de mise à jour (aucun appel réseau)."""
    assert api.start_update_check() is False
    assert api.update_status() is None
    assert api.app_info()["version"] == f"v{__version__}"
    assert api.app_info()["url"].startswith("https://github.com/")


def test_restart_app(db_path: Path) -> None:
    """Redémarrage : la fonction donnée par app.py, lancée après la réponse ; refusé sans elle."""
    with pytest.raises(RuntimeError, match="Redémarrage impossible"):
        Api(db_path).restart_app()
    done = threading.Event()
    assert Api(db_path, restart=done.set).restart_app() is True  # répond avant de fermer
    assert done.wait(2)


def test_update_loop_publishes_notes_then_stops_when_ready(
    api: Api, publish: Recorder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nouveautés de la version lancée, puis les états utiles (« à jour » n'est pas publié),
    jusqu'à une mise à jour installée."""
    from chess_analyzer import update

    statuses = iter(
        [
            update.Status("up_to_date"),
            update.Status("waiting", "Tests en cours sur GitHub."),
            update.Status("ready", "Mise à jour installée (1 modification).", "a" * 40, ["Titre"]),
        ]
    )
    monkeypatch.setattr(update, "running_release", lambda: "a" * 12)
    monkeypatch.setattr(
        update,
        "take_notes",
        lambda root, running: update.Status("updated", "Mis à jour.", None, ["X"]),
    )
    monkeypatch.setattr(update, "check_once", lambda *args, **kwargs: next(statuses))
    monkeypatch.setattr(update, "FIRST_CHECK_DELAY_S", 0)
    monkeypatch.setattr(update, "CHECK_INTERVAL_S", 0)
    api._update_loop(tmp_path)
    states = [value["state"] for key, value in publish.events if key == "update"]
    assert states == ["updated", "waiting", "ready"]
    assert api.update_status() == {
        "state": "ready",
        "message": "Mise à jour installée (1 modification).",
        "current": "aaaaaaa",
        "titles": ["Titre"],
    }


@pytest.fixture
def installed_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[threading.Event]:
    """Application « installée » : `check_once` remplacé ; chaque appel attend son feu vert
    (renvoyé) puis répond « à jour »."""
    from chess_analyzer import update

    root = tmp_path / "app"
    root.mkdir()
    update.save_state(root, {"current": "c" * 40, "last_check": "2026-12-05T14:30:00+00:00"})
    calls: list[threading.Event] = []

    def check_once(*args: object, **kwargs: object) -> update.Status:
        go = threading.Event()
        calls.append(go)
        assert go.wait(5)
        return update.Status("up_to_date", "", "c" * 40)

    monkeypatch.setattr(update, "installed_root", lambda module_file=None: root)
    monkeypatch.setattr(update, "running_release", lambda module_file=None: "c" * 12)
    monkeypatch.setattr(update, "take_notes", lambda root, running: None)
    monkeypatch.setattr(update, "check_once", check_once)
    monkeypatch.setattr(update, "FIRST_CHECK_DELAY_S", 0)
    monkeypatch.setattr(update, "CHECK_INTERVAL_S", 3600)
    return calls


def test_settings_show_the_update_section(api: Api, installed_app: list[threading.Event]) -> None:
    info = api.get_settings()["update"]
    assert info["installed"] is True and info["auto"] is True  # activées par défaut
    assert info["version"] == f"v{__version__} (commit ccccccc)"
    assert info["last_check"] == "2026-12-05T14:30:00+00:00"
    assert info["status"] is None


def test_updates_section_outside_an_installation(api: Api) -> None:
    """Dépôt de développement : section affichée, recherche refusée (aucun appel réseau)."""
    info = api.get_settings()["update"]
    assert info["installed"] is False and info["last_check"] is None
    with pytest.raises(RuntimeError, match="application installée"):
        api.check_updates()


def test_disabled_auto_updates_do_not_check_until_reenabled(
    api: Api, installed_app: list[threading.Event]
) -> None:
    """Case décochée : la boucle ne cherche plus ; recochée : recherche tout de suite, sans
    attendre les 30 min suivantes."""
    settings = api.set_auto_update(False)
    assert settings["update"]["auto"] is False
    assert load_settings().auto_update is False  # enregistré dans le TOML
    assert api.start_update_check() is True
    time.sleep(0.3)
    assert installed_app == []  # 1re recherche sautée
    assert api.set_auto_update(True)["update"]["auto"] is True
    wait_until(lambda: len(installed_app) == 1)
    installed_app[0].set()
    time.sleep(0.2)
    assert len(installed_app) == 1  # la suivante dans 30 min
    api.shutdown()


def test_manual_check_works_even_when_auto_updates_are_off(
    api: Api, publish: Recorder, installed_app: list[threading.Event]
) -> None:
    api.set_auto_update(False)
    result: list[dict[str, Any]] = []
    worker = threading.Thread(target=lambda: result.append(api.check_updates()))
    worker.start()
    wait_until(lambda: len(installed_app) == 1)
    installed_app[0].set()
    worker.join(5)
    assert result[0]["result"]["state"] == "up_to_date"
    assert result[0]["auto"] is False and result[0]["installed"] is True
    assert [k for k, _ in publish.events if k == "update"] == []  # « à jour » : rien à afficher


def test_one_update_check_at_a_time(api: Api, installed_app: list[threading.Event]) -> None:
    """Bouton cliqué pendant la recherche automatique : il attend sa fin, puis cherche à son
    tour (le verrou de l'installation aurait sinon répondu « une autre mise à jour est en
    cours »)."""
    api.start_update_check()
    wait_until(lambda: len(installed_app) == 1)  # recherche automatique en cours
    worker = threading.Thread(target=api.check_updates)
    worker.start()
    time.sleep(0.3)
    assert len(installed_app) == 1  # le bouton attend
    installed_app[0].set()
    wait_until(lambda: len(installed_app) == 2)
    installed_app[1].set()
    worker.join(5)
    assert not worker.is_alive()
    api.shutdown()


def test_installation_is_published_then_ready(
    api: Api, publish: Recorder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version trouvée : « installation en cours » (barre d'état, ⚙ Paramètres), puis prête ;
    un souci précédent est effacé par « à jour »."""
    from chess_analyzer import update

    def check_once(root, github, run, running, on_install=None):  # type: ignore[no-untyped-def]
        on_install("d" * 40)
        return update.Status("ready", "Mise à jour installée (1 modification).", "d" * 40, ["T"])

    monkeypatch.setattr(update, "installed_root", lambda module_file=None: tmp_path)
    monkeypatch.setattr(update, "running_release", lambda module_file=None: "c" * 12)
    monkeypatch.setattr(update, "check_once", check_once)
    assert api.check_updates()["result"]["state"] == "ready"
    events = [v for k, v in publish.events if k == "update"]
    assert [e["state"] for e in events] == ["installing", "ready"]
    assert events[0]["current"] == "ddddddd"
    api._update_status = {"state": "error", "message": "x", "current": None, "titles": []}
    monkeypatch.setattr(update, "check_once", lambda *a, **k: update.Status("up_to_date"))
    api.check_updates()
    assert api.update_status()["state"] == "up_to_date"  # l'erreur ne reste pas affichée


# --- Lecture de chaque coup du joueur, repli quand l'IA ne répond pas ----------------------


def test_prepare_comments_without_coach_prepares_the_move_sentences(
    analysed_api: Api, publish: Recorder
) -> None:
    """Sans coach : chaque coup reçoit quand même sa phrase (lue à l'arrivée)."""
    analysed_api.analyse_game("lichess", "l1")
    plies = [1, 2, 3, 4, 5, 6, 7]
    assert analysed_api.prepare_comments("lichess", "l1", "black") == {"plies": plies}
    assert wait_comments(publish)["ready"] == plies
    comment = analysed_api.comment("lichess", "l1", 2, "black")
    assert comment["provider"] == "standard" and comment["text"]


def test_ai_failure_falls_back_to_the_move_sentence(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """L'IA ne répond pas : la phrase du coup la remplace ; la partie est notée « IA
    indisponible » (pas de 2e appel) ; un clic sur 💬 (`retry`) la retente."""
    from chess_analyzer.coach.llm_client import CoachError

    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    original = coach.comment
    calls: list[str] = []

    def broken(request: Any, only_preferred: bool = False) -> Any:
        calls.append(request.san)
        raise CoachError("quota dépassé")

    monkeypatch.setattr(coach, "comment", broken)
    first = api.comment("lichess", "l1", 1, "white")
    assert first["provider"] == "standard" and first["retry"] is True
    assert first["fallback_error"] == "quota dépassé"
    assert first["provider_label"] == "Phrase du coup (IA indisponible)"
    assert first["text"]  # la phrase du coup
    api.comment("lichess", "l1", 3, "white")
    assert calls == ["e4"]  # pas de nouvel appel pour le coup suivant
    monkeypatch.setattr(coach, "comment", original)
    retried = api.comment("lichess", "l1", 1, "white", retry=True)
    assert retried["provider"] == "gemini" and "retry" not in retried
    assert api.comment("lichess", "l1", 3, "white", retry=True)["provider"] == "gemini"


def test_move_sentence_audio_goes_to_the_phrases_cache(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    synths: list[FakeSynth],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La phrase d'un coup est gardée dans `phrases/` et relue ensuite sans synthèse (elle se
    répète d'une partie à l'autre) ; un commentaire de l'IA va dans `comments/`."""
    from chess_analyzer.coach import standard
    from chess_analyzer.speech.cache import AudioCache

    api, _, _ = coach_api
    assert api._speaker is not None
    api._speaker.cache = AudioCache(tmp_path / "audio")
    monkeypatch.setattr("chess_analyzer.speech.tts.installed_voice", lambda voice: tmp_path)
    monkeypatch.setattr("chess_analyzer.ui.api.standard_comment_for", standard.standard_comment_for)
    api.analyse_game("lichess", "l1")
    assert api.comment("lichess", "l1", 1)["provider"] == "standard"
    api.speak("lichess", "l1", 1)
    phrases = list((tmp_path / "audio" / "phrases").iterdir())
    assert len(phrases) == 1
    api._audio.clear()  # cache mémoire vidé : relu depuis le disque
    before = sum(len(s.texts) for s in synths)
    api.speak("lichess", "l1", 1)
    assert sum(len(s.texts) for s in synths) == before


# --- Cache disque : commentaires, direct, budget, voix ------------------------------------------


def second_session(api: Api, db_path: Path, tmp_path: Path, publish: Recorder, coach: Any) -> Api:
    """L'application relancée : même base et mêmes paramètres, mémoire vide, aucun moteur."""

    def no_engine() -> list[FakeEngine]:
        raise AssertionError("aucun moteur ne devait démarrer")

    return Api(
        db_path,
        publish=publish,
        analysis=AnalysisService(db_path, no_engine, publish, depth=6),
        coach=coach,
        keys=MemoryKeyStore({}),
        settings_path=tmp_path / "config.toml",
        speaker=api._speaker,
    )


def test_next_session_asks_nothing_again(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    db_path: Path,
    tmp_path: Path,
    publish: Recorder,
) -> None:
    """Application relancée : ni Stockfish, ni appel à l'IA pour une partie déjà revue."""
    api, _, _ = coach_api
    view = api.analyse_game("lichess", "l1")
    first = api.comment("lichess", "l1", 3, "white")

    other = FakeCoach()
    again = second_session(api, db_path, tmp_path, publish, other)
    states = len(coach_states(publish))
    assert again.analyse_game("lichess", "l1") == view
    assert again.comment("lichess", "l1", 3, "white") == first | {"stored": True}
    assert other.requests == []
    assert len(coach_states(publish)) == states  # l'état du coach ne change pas
    again.comment("lichess", "l1", 3, "black")  # autre joueur : autre commentaire
    again.set_coach_style("short")
    again.comment("lichess", "l1", 3, "white")  # autre style aussi
    assert len(other.requests) == 2


def test_new_prompt_version_asks_again(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    api._comments.clear()
    monkeypatch.setattr("chess_analyzer.ui.api.PROMPT_VERSION", 99)
    api.comment("lichess", "l1", 3)
    assert len(coach.requests) == 2


def test_stored_comment_works_while_the_ai_is_down(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """IA en panne : un commentaire gardé reste affiché ; la phrase de repli n'est pas gardée."""
    from chess_analyzer.coach.llm_client import CoachError

    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    original = coach.comment

    def broken(request: Any, only_preferred: bool = False) -> Any:
        raise CoachError("quota dépassé")

    monkeypatch.setattr(coach, "comment", broken)
    assert "fallback_error" in api.comment("lichess", "l1", 5)
    api._comments.clear()
    assert api.comment("lichess", "l1", 3)["provider"] == "gemini"
    monkeypatch.setattr(coach, "comment", original)
    api._llm_down.clear()
    assert api.comment("lichess", "l1", 5)["provider"] == "gemini"


def test_stored_fallback_comment_can_be_asked_again(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Réponse d'un modèle de repli : relue telle quelle, mais 💬 redemande au privilégié ; en
    cas d'échec, l'ancienne réponse est gardée (pas la phrase du coup)."""
    from chess_analyzer.coach.llm_client import CoachError

    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    coach.answer = ("groq", "groq/b")
    api.comment("lichess", "l1", 3)
    api._comments.clear()
    assert api.comment("lichess", "l1", 3)["provider"] == "groq"
    assert len(coach.requests) == 1

    original = coach.comment

    def broken(request: Any, only_preferred: bool = False) -> Any:
        raise CoachError("quota dépassé")

    monkeypatch.setattr(coach, "comment", broken)
    api._comments.clear()  # partie rouverte : pas encore relu
    assert api.comment("lichess", "l1", 3, retry=True)["provider"] == "groq"
    assert api.speak("lichess", "l1", 3)["audio"]  # gardé : il peut être lu
    monkeypatch.setattr(coach, "comment", original)
    coach.answer = ("gemini", "gemini/test")
    assert api.comment("lichess", "l1", 3, retry=True)["provider"] == "gemini"
    api._comments.clear()
    assert api.comment("lichess", "l1", 3)["provider"] == "gemini"


def test_ai_down_mark_expires(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """« IA indisponible » : réessayée après 5 min, ou en rouvrant la partie (restait jusqu'à la
    fin de la session)."""
    from chess_analyzer.coach.llm_client import CoachError

    api, coach, _ = coach_api
    api.analyse_game("lichess", "l1")
    calls: list[str] = []

    def broken(request: Any, only_preferred: bool = False) -> Any:
        calls.append(request.san)
        raise CoachError("quota dépassé")

    monkeypatch.setattr(coach, "comment", broken)
    api.comment("lichess", "l1", 1)
    api.comment("lichess", "l1", 3)
    assert len(calls) == 1
    monkeypatch.setattr("chess_analyzer.ui.api.LLM_RETRY_S", 0)
    api.comment("lichess", "l1", 5)
    assert len(calls) == 2
    monkeypatch.setattr("chess_analyzer.ui.api.LLM_RETRY_S", 300)
    api.analyse_game("lichess", "l1")  # rouverte
    api.comment("lichess", "l1", 7)
    assert len(calls) == 3


def test_stored_comment_of_a_deleted_game(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compte retiré pendant l'appel à l'IA : le commentaire est renvoyé, sans erreur."""
    api, coach, _ = coach_api
    player = api.save_player(None, "Pionnier", None)
    api.analyse_game("lichess", "l1")
    original = coach.comment

    def deleted_meanwhile(request: Any, only_preferred: bool = False) -> Any:
        api.delete_player(player["player_id"])
        return original(request)

    monkeypatch.setattr(coach, "comment", deleted_meanwhile)
    assert api.comment("lichess", "l1", 3)["text"] == "Commentaire de Bc4."


def test_key_moves_are_prepared_first(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    publish: Recorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coups du joueur commentés par l'IA d'abord (5 et 7), puis ceux de l'adversaire (4), puis
    les phrases des deux camps, chaque groupe dans l'ordre de la partie."""
    api, _, _ = coach_api
    service = api._analysis
    assert service is not None
    original = service.analyse_now

    def with_faults(site: Site, game_id: str) -> Any:
        analysis = original(site, game_id)
        moves = list(analysis.report.moves)
        for i, move in enumerate(moves):
            category = MoveCategory.BLUNDER if i in (3, 4, 6) else MoveCategory.BEST
            moves[i] = replace(move, category=category)
        return replace(analysis, report=replace(analysis.report, moves=tuple(moves)))

    monkeypatch.setattr(service, "analyse_now", with_faults)
    api.analyse_game("lichess", "l1")
    assert api.prepare_comments("lichess", "l1", "white") == {"plies": [5, 7, 4, 1, 2, 3, 6]}
    wait_comments(publish)
    assert api.prepare_comments("lichess", "l1", "black") == {"plies": [4, 5, 7, 1, 2, 3, 6]}
    wait_comments(publish)


def test_check_finished_after_a_key_change_is_not_kept(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
) -> None:
    """Clé changée pendant un test : son résultat (ancienne clé) n'est pas gardé 10 min."""
    api, coach, _ = coach_api
    original = coach.check

    def key_changed_meanwhile() -> Any:
        api.set_api_key("gemini", "nouvelle-cle-de-test")
        return original()

    coach.check = key_changed_meanwhile  # type: ignore[method-assign]
    api.test_coach()
    coach.check = original  # type: ignore[method-assign]
    api.test_coach()
    assert coach.checks == 2


def test_live_result_is_read_from_disk(
    live_api: tuple[Api, FakeLiveEngine], publish: Recorder
) -> None:
    """Position déjà analysée (session précédente) : publiée sans relancer Stockfish, même si
    les numéros de coups diffèrent (même position dans une autre partie)."""
    api, engine = live_api
    api.live_analyse(chess.STARTING_FEN)
    wait_until(lambda: finals(publish))
    with api._db() as db:
        wait_until(lambda: db.storage_sizes()["live"] > 0)
    first = finals(publish)[-1]
    api._positions.clear()  # application relancée

    api.live_analyse(chess.STARTING_FEN)
    assert finals(publish)[-1] == first
    other = chess.STARTING_FEN.replace("0 1", "3 7")
    api.live_analyse(other)
    assert finals(publish)[-1]["fen"] == other
    assert finals(publish)[-1]["view"]["best_line"].startswith("7.")
    assert len(engine.calls) == 1

    api.live_analyse(chess.STARTING_FEN.replace("0 1", "60 90"))  # 50 coups proches : à part
    wait_until(lambda: len(engine.calls) == 2)


def test_live_result_depends_on_the_settings(
    live_api: tuple[Api, FakeLiveEngine], publish: Recorder
) -> None:
    api, engine = live_api

    def finished(count: int) -> None:
        """Recherche finie, gardée et thread au repos : changer un réglage pendant une recherche
        relance la position (voulu), ce qui fausserait le compte."""
        assert api._live is not None
        live = api._live
        wait_until(lambda: len(finals(publish)) == count and live._current is None)

    api.live_analyse(chess.STARTING_FEN)
    finished(1)
    api.set_live({"threads": 1})  # moins de cœurs : moins profond, à refaire
    api._positions.clear()
    api.live_analyse(chess.STARTING_FEN)
    finished(2)
    assert len(engine.calls) == 2
    api.set_live({"threads": 2})
    api._positions.clear()
    api.live_analyse(chess.STARTING_FEN)  # mêmes réglages que la première fois : relue
    finished(3)
    assert len(engine.calls) == 2


def test_strange_fen_is_not_kept(live_api: tuple[Api, FakeLiveEngine], publish: Recorder) -> None:
    api, _ = live_api
    api.live_analyse("n'importe quoi")
    wait_until(lambda: [v for k, v in publish.events if k == "live" and v["error"]])
    with api._db() as db:
        assert db.storage_sizes()["live"] == 0


@pytest.fixture
def cache_api(coach_api: tuple[Api, FakeCoach, MemoryKeyStore], tmp_path: Path) -> tuple[Api, Path]:
    """Api avec un cache audio : 10 commentaires de l'IA, 10 phrases et un audio standard."""
    from chess_analyzer.speech.cache import AudioCache

    api, _, _ = coach_api
    assert api._speaker is not None
    cache = AudioCache(tmp_path / "audio")
    api._speaker.cache = cache
    for i in range(10):
        audio = SpeechAudio(b"x" * 1000, "audio/wav", SpeechEngine.PIPER, "v")
        cache.put(f"commentaire {i}", audio)
        cache.put(f"phrase {i}", audio, phrase=True)
    cache.put("standard", audio, keep=True)
    api.analyse_game("lichess", "l1")
    api.comment("lichess", "l1", 3)
    return api, tmp_path / "audio"


def test_cache_usage(cache_api: tuple[Api, Path]) -> None:
    api, _ = cache_api
    usage = api.cache_usage()
    json.dumps(usage)
    assert usage["max_mb"] == 500 and usage["choices"] == [300, 400, 500, 600, 700, 800, 900, 1000]
    items = {i["key"]: i for i in usage["items"]}
    assert items["comments"]["bytes"] == items["phrases"]["bytes"] == 10_000
    assert items["games"]["bytes"] > 0 and items["live"]["bytes"] == 0
    assert usage["standard_bytes"] == 1000  # hors budget
    assert usage["used_bytes"] == sum(i["bytes"] for i in usage["items"])
    assert sum(i["limit_bytes"] for i in usage["items"]) == 500 * 1024 * 1024


def test_lowering_the_cache_prunes_and_raising_keeps(
    cache_api: tuple[Api, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Baisse : élagage tout de suite selon les parts ; hausse : rien n'est effacé."""
    api, _ = cache_api
    monkeypatch.setattr("chess_analyzer.cache_budget._MB", 30)  # « 300 Mo » = 9 000 octets
    usage = api.set_cache_budget(300)
    items = {i["key"]: i for i in usage["items"]}
    assert usage["max_mb"] == 300
    assert 0 < items["comments"]["bytes"] <= 5400  # 60 %
    assert 0 < items["phrases"]["bytes"] <= 2970  # 33 %
    assert items["games"]["bytes"] <= 450  # 5 %
    assert usage["standard_bytes"] == 1000
    raised = {i["key"]: i["bytes"] for i in api.set_cache_budget(1000)["items"]}
    assert raised == {key: item["bytes"] for key, item in items.items()}
    assert api.cache_usage()["max_mb"] == 1000


@pytest.mark.parametrize("value", [0, 250, 350, 1100, "500", True, None])
def test_invalid_cache_size(cache_api: tuple[Api, Path], value: Any) -> None:
    api, _ = cache_api
    with pytest.raises(ValueError, match="Taille du cache"):
        api.set_cache_budget(value)
    assert api.cache_usage()["max_mb"] == 500


def test_clear_cache(cache_api: tuple[Api, Path], db_path: Path) -> None:
    """Tout est vidé sauf l'audio standard et les parties ; la partie ouverte reste utilisable."""
    api, _ = cache_api
    usage = api.clear_cache()
    assert usage["used_bytes"] == 0 and usage["standard_bytes"] == 1000
    assert api._comments == {} and not api._audio
    with GameDatabase(db_path) as db:
        assert db.count_games() == 3
    assert api.comment("lichess", "l1", 3)["text"]  # redemandé à l'IA


def test_settings_limit_the_audio_cache_from_the_start(db_path: Path, tmp_path: Path) -> None:
    from chess_analyzer.speech.cache import AudioCache

    save_settings(replace(Settings(), cache_mb=300), tmp_path / "config.toml")
    cache = AudioCache(tmp_path / "audio")
    Api(
        db_path,
        settings_path=tmp_path / "config.toml",
        speaker=Speaker(SpeechSettings(), cache=cache),
    )
    assert cache.max_bytes == 180 * 1024 * 1024
    assert cache.max_phrase_bytes == 99 * 1024 * 1024


def test_cache_is_pruned_every_so_often(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, _, _ = coach_api
    pruned = threading.Event()
    monkeypatch.setattr(api, "_apply_cache_budget", pruned.set)
    monkeypatch.setattr("chess_analyzer.ui.api.PRUNE_EVERY_GAMES", 2)
    api.analyse_game("lichess", "l1")
    assert not pruned.wait(0.1)
    api.analyse_game("lichess", "l2")
    assert pruned.wait(2)


def test_startup_maintenance(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore], tmp_path: Path
) -> None:
    """Fichiers abandonnés effacés ; ceux d'une écriture en cours (récents) gardés."""
    import os

    from chess_analyzer.speech.cache import AudioCache

    api, _, _ = coach_api
    assert api._speaker is not None
    api._speaker.cache = AudioCache(tmp_path / "audio")
    old, new = tmp_path / "audio/comments/old.part", tmp_path / "audio/comments/new.part"
    old.parent.mkdir(parents=True)
    staging = [tmp_path / "data/chess_analyzer" / d / ".install-x" for d in ("voices", "engines")]
    for folder in staging:
        folder.mkdir(parents=True)
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    for path in (old, *staging):
        os.utime(path, (time.time() - 7200, time.time() - 7200))
    api.start_maintenance()
    wait_until(lambda: not any(p.exists() for p in (old, *staging)))
    assert new.exists()


def test_delete_voice(coach_api: tuple[Api, FakeCoach, MemoryKeyStore], tmp_path: Path) -> None:
    """Une voix non choisie est supprimée ; la voix choisie est refusée."""
    from chess_analyzer.speech.voices import PIPER_VOICES

    api, _, _ = coach_api
    for voice in PIPER_VOICES.values():
        folder = tmp_path / "data/chess_analyzer/voices" / voice.name
        folder.mkdir(parents=True)
        for f in voice.files:
            (folder / f.name).write_bytes(b"x")
    chosen, other = "fr_FR-siwis-medium", "fr_FR-tom-medium"
    with pytest.raises(ValueError, match="celle choisie"):
        api.delete_voice(chosen)
    with pytest.raises(ValueError, match="inconnue"):
        api.delete_voice("../../etc")
    voices = {v["name"]: v for v in api.delete_voice(other)["speech"]["piper_voices"]}
    assert voices[chosen]["installed"] and not voices[other]["installed"]
    assert not list((tmp_path / "data/chess_analyzer/voices").glob(".install-*"))
    api.delete_voice(other)  # déjà absente : sans effet


def test_shutdown_stops_background_work(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
) -> None:
    """Fermeture pendant la préparation des commentaires : elle s'arrête."""
    api, coach, _ = coach_api
    original = coach.comment

    def slow(request: Any, only_preferred: bool = False) -> Any:
        time.sleep(0.05)
        return original(request)

    coach.comment = slow  # type: ignore[method-assign]
    api.analyse_game("lichess", "l1")
    api.prepare_comments("lichess", "l1", "white")
    started = time.monotonic()
    api.shutdown()
    assert time.monotonic() - started < 2
    thread = api._preparer._thread
    assert thread is not None and not thread.is_alive()
    assert len(coach.requests) < 4


def test_shutdown_stops_the_standard_audio(
    coach_api: tuple[Api, FakeCoach, MemoryKeyStore],
    synths: list[FakeSynth],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chess_analyzer.speech.cache import AudioCache

    api, _, _ = coach_api
    assert api._speaker is not None
    api._speaker.cache = AudioCache(tmp_path / "audio")
    monkeypatch.setattr("chess_analyzer.speech.tts.installed_voice", lambda voice: tmp_path)
    original = FakeSynth.synthesize

    def slow(self: FakeSynth, text: str) -> SpeechAudio:
        time.sleep(0.05)
        return original(self, text)

    monkeypatch.setattr(FakeSynth, "synthesize", slow)
    api.prepare_standard_audio()
    time.sleep(0.12)
    api.shutdown()
    wait_until(lambda: api._prepare_thread is None)
    assert sum(len(s.texts) for s in synths) < 26
    assert not list((tmp_path / "audio").rglob("*.part"))


def test_sync_is_possible_after_a_source_failure(db_path: Path) -> None:
    """Source impossible à créer : l'erreur est dite, et les mises à jour suivantes ne sont pas
    refusées (« une mise à jour est déjà en cours ») jusqu'au redémarrage."""

    def broken() -> list[InMemorySource]:
        raise OSError("certificats illisibles")

    api = Api(db_path, sources_factory=broken)
    for _ in range(2):
        with pytest.raises(OSError, match="certificats"):
            api.sync([ACCOUNTS[0]])
