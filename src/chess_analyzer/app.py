"""Point d'assemblage de l'application : crée l'API et la fenêtre pywebview.

`python -m chess_analyzer [--db FICHIER] [--debug]` ouvre l'application ;
`--version` affiche la version (et le commit installé) sans ouvrir de fenêtre ;
`--update` / `--rollback` : mise à jour ou retour arrière d'une installation (`update.py`).
"""

import argparse
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

WEB_DIR = Path(__file__).parent / "ui" / "web"
TITLE = "Analyseur d'échecs"
# Icône de la fenêtre (barre des applications) et nom du programme : sous X11, il donne
# la classe de fenêtre (WM_CLASS), à reprendre dans `StartupWMClass` d'un raccourci .desktop.
ICON = WEB_DIR / "img" / "icon.png"
PROGRAM_NAME = "chess-analyzer"
# Attente de chaque tâche de fond à la fermeture (normalement bien moins de 0,5 s).
SHUTDOWN_TIMEOUT_S = 2.0
# Attente de la fin du chargement de la page avant d'envoyer les valeurs publiées trop tôt.
LOAD_TIMEOUT_S = 10.0


class StatePublisher:
    """Transmet des valeurs au JavaScript via l'état partagé de la fenêtre (`window.state`).

    - **Rien avant la fin du chargement de la page.** pywebview recopie tel quel l'état déjà
      présent dans le script qu'il injecte, entre apostrophes : une apostrophe dans une valeur
      (« jusqu'à 500 Mo » dans les nouveautés d'une mise à jour, « L'installer avec… » sans
      Stockfish) cassait ce script, et l'application s'ouvrait sur une page morte. Les valeurs
      sont gardées (la dernière de chaque clé) et envoyées dès que la page est chargée.
    - **Une valeur identique à la précédente est envoyée quand même.** pywebview la saute : en
      revenant sur une position déjà analysée, l'analyse en direct restait sur « … » et
      l'échiquier libre rouvert n'avait ni flèches ni évaluation.
    - **Plus rien dès que la fenêtre se ferme** : pywebview attendrait pour toujours la réponse
      d'une page qui n'existe plus, et la fermeture attendrait ce thread (10 s mesurées).
    - Ne lève jamais d'exception : les tâches de fond qui publient ne doivent pas s'arrêter.
    """

    def __init__(self, closing: threading.Event) -> None:
        self._closing = closing
        self._window: Any = None
        self._lock = threading.Lock()
        # Valeurs publiées avant le chargement de la page ; `None` une fois qu'il est fini.
        self._early: dict[str, Any] | None = {}

    def attach(self, window: Any) -> None:
        """Fenêtre de l'application (créée après les services qui publient)."""
        self._window = window
        window.events.loaded += self._page_loaded

    def __call__(self, key: str, value: Any) -> None:
        with self._lock:
            if self._early is not None:
                self._early[key] = value
                return
        self._send(key, value)

    def _page_loaded(self) -> None:
        # pywebview appelle les fonctions de `loaded` juste avant de noter la page chargée.
        self._window.events.loaded.wait(LOAD_TIMEOUT_S)
        while True:
            with self._lock:
                if not self._early:
                    self._early = None
                    return
                key = next(iter(self._early))
                value = self._early.pop(key)
            self._send(key, value)

    def _send(self, key: str, value: Any) -> None:
        if self._closing.is_set():
            return
        state = self._window.state
        if isinstance(state, dict):
            dict.pop(state, key, None)  # sans passer par la page : la valeur sera envoyée
        try:
            setattr(state, key, value)
        except Exception as exc:  # noqa: BLE001 — affichage seulement : la tâche continue
            print(f"Publication de « {key} » impossible : {exc}", file=sys.stderr)


def leave() -> None:
    """Termine le processus sans attendre les threads restants.

    Tout ce qui compte est déjà arrêté ou enregistré (base et fichiers audio sont écrits de
    façon atomique). Laisser Python se terminer pendant une synthèse Piper fait planter le
    processus (« terminate called without an active exception » : ses threads C++ sont coupés
    net) et y perd une vingtaine de secondes. Stockfish s'arrête seul avec ses tubes ; les
    commandes du coach (`claude -p`, test des modèles) non : elles sont arrêtées ici.
    """
    from chess_analyzer.coach import processes

    processes.stop_all()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def main(argv: list[str] | None = None) -> int:
    """Lance l'application et renvoie le code de sortie."""
    # Imports ici : `--version` et les tests n'ont pas besoin de GTK ni de la base.
    from chess_analyzer.storage.database import default_db_path

    parser = argparse.ArgumentParser(prog="chess-analyzer", description=TITLE)
    parser.add_argument("--version", action="store_true", help="affiche la version et quitte")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="fichier SQLite")
    parser.add_argument("--debug", action="store_true", help="active l'inspecteur web")
    parser.add_argument(
        "--update", action="store_true", help="cherche et installe une mise à jour, puis quitte"
    )
    parser.add_argument(
        "--rollback", action="store_true", help="revient à la version précédente, puis quitte"
    )
    args = parser.parse_args(argv)

    from chess_analyzer import update

    if args.version:
        print(f"{TITLE} {update.version_text()}")
        return 0
    if args.update or args.rollback:
        return update.main(["--rollback" if args.rollback else "--check"])

    import webview
    from gi.repository import GLib

    GLib.set_prgname(PROGRAM_NAME)  # avant l'initialisation de GTK par pywebview

    from chess_analyzer.analysis.live import LiveAnalyzer
    from chess_analyzer.coach.llm_client import Coach
    from chess_analyzer.config.secrets import KeyringStore
    from chess_analyzer.config.settings import default_settings_path, load_settings
    from chess_analyzer.speech.cache import AudioCache
    from chess_analyzer.speech.tts import Speaker
    from chess_analyzer.ui.analysis_service import AnalysisService
    from chess_analyzer.ui.api import Api

    windows: list[Any] = []
    closing = threading.Event()

    def restart() -> None:
        """Relance par le lanceur (qui prend la version installée par la mise à jour), puis
        ferme cette fenêtre."""
        launcher = update.launcher_path()
        cmd = [str(launcher)] if launcher.exists() else [sys.executable, "-m", "chess_analyzer"]
        subprocess.Popen(
            cmd,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        closing.set()
        if windows:
            windows[0].destroy()

    publish = StatePublisher(closing)

    # Le service d'analyse démarre une fois la fenêtre affichée et s'arrête à sa fermeture.
    service = AnalysisService(args.db, publish=publish)
    # Coach : clés dans le trousseau, chaîne de modèles dans le fichier de paramètres.
    # litellm (≈ 3 s d'import, ≈ 250 Mo) n'est chargé que si un modèle en a besoin.
    keys = KeyringStore()
    settings_path = default_settings_path()
    settings = load_settings(settings_path)
    coach = Coach(settings.coach_models, keys, effort=settings.claude_effort)
    # Synthèse vocale : Piper (voix téléchargée au premier usage) ou edge-tts ; les
    # paramètres sont relus à chaque lecture par l'API.
    speaker = Speaker(settings.speech, cache=AudioCache())
    # Analyse en direct de la position affichée : son propre Stockfish (cœurs et mémoire choisis).
    live = LiveAnalyzer(settings.live)
    api = Api(
        args.db,
        publish=publish,
        analysis=service,
        coach=coach,
        keys=keys,
        settings_path=settings_path,
        speaker=speaker,
        live=live,
        restart=restart,
    )
    windows.append(
        webview.create_window(
            TITLE,
            url=str(WEB_DIR / "index.html"),
            js_api=api,
            width=1400,
            height=900,
            min_size=(1000, 650),
            maximized=True,  # occupe tout l'écran (barre de titre et des tâches gardées)
            background_color="#161512",
        )
    )
    publish.attach(windows[0])
    windows[0].events.closing += closing.set
    windows[0].events.closed += service.shutdown
    windows[0].events.closed += live.shutdown
    windows[0].events.closed += api.shutdown

    def on_start() -> None:
        service.start()
        api.start_maintenance()  # fichiers abandonnés, cache disque sous sa taille
        api.prepare_standard_audio()  # phrases standards gardées sur disque
        api.start_coach_check()  # modèle du coach en service (repli ?) dans la barre d'état
        api.start_update_check()  # mises à jour automatiques (installation seulement)

    webview.start(on_start, debug=args.debug, http_server=True, icon=str(ICON))
    closing.set()
    service.shutdown(SHUTDOWN_TIMEOUT_S)
    live.shutdown(SHUTDOWN_TIMEOUT_S)
    api.shutdown()
    leave()
    return 0
