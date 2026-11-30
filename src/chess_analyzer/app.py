"""Point d'assemblage de l'application : crée l'API et la fenêtre pywebview.

`python -m chess_analyzer [--db FICHIER] [--debug]` ouvre l'application ;
`--version` affiche la version (et le commit installé) sans ouvrir de fenêtre ;
`--update` / `--rollback` : mise à jour ou retour arrière d'une installation (`update.py`).
"""

import argparse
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
    from chess_analyzer.coach.llm_client import preload as preload_llm
    from chess_analyzer.config.secrets import KeyringStore
    from chess_analyzer.config.settings import default_settings_path, load_settings
    from chess_analyzer.speech.cache import AudioCache
    from chess_analyzer.speech.tts import Speaker
    from chess_analyzer.ui.analysis_service import AnalysisService
    from chess_analyzer.ui.api import Api

    windows: list[Any] = []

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
        if windows:
            windows[0].destroy()

    def publish(key: str, value: Any) -> None:
        """Transmet une valeur au JavaScript via l'état partagé de la fenêtre."""
        if windows:
            setattr(windows[0].state, key, value)

    # Le service d'analyse démarre une fois la fenêtre affichée et s'arrête à sa fermeture.
    service = AnalysisService(args.db, publish=publish)
    # Coach : clés dans le trousseau, chaîne de modèles dans le fichier de paramètres.
    # litellm (≈ 5 s d'import) n'est chargé qu'au premier commentaire.
    keys = KeyringStore()
    settings_path = default_settings_path()
    settings = load_settings(settings_path)
    coach = Coach(settings.coach_models, keys)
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
    windows[0].events.closed += service.shutdown
    windows[0].events.closed += live.shutdown

    def on_start() -> None:
        service.start()
        # litellm s'importe en ≈ 4 s : à l'avance, pour le test des clés et le 1er commentaire.
        threading.Thread(target=preload_llm, name="import-litellm", daemon=True).start()
        api.prepare_standard_audio()  # phrases standards gardées sur disque
        api.start_coach_check()  # modèle du coach en service (repli ?) dans la barre d'état
        api.start_update_check()  # mises à jour automatiques (installation seulement)

    webview.start(on_start, debug=args.debug, http_server=True, icon=str(ICON))
    service.shutdown()
    live.shutdown()
    return 0
