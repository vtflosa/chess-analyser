"""Paramètres de l'application, dans un fichier TOML.

Emplacement : `$XDG_CONFIG_HOME/chess_analyzer/config.toml` (soit
`~/.config/chess_analyzer/config.toml`). Lecture avec `tomllib`, écriture avec `tomli-w`.
Fichier absent ou valeur invalide → valeurs par défaut, sans planter.

Exemple :

    [coach]
    style = "coach"   # coach | short | detailed
    models = [
      { provider = "gemini", model = "gemini/gemini-flash-latest" },
      { provider = "gemini", model = "gemini/gemini-flash-lite-latest" },
    ]

    [speech]
    engine = "edge"                     # edge (en ligne, edge-tts) | piper (local)
    piper_voice = "fr_FR-siwis-medium"
    edge_voice = "fr-FR-DeniseNeural"
    autoplay = true                     # lecture automatique du commentaire

    [sound]
    move = true                         # petit son « poc » à chaque coup affiché
    volume = 50                         # 0 à 100

Les clés API ne sont **jamais** ici : voir `config/secrets.py`.

Test manuel :

    python -m chess_analyzer.config.settings
"""

import os
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import tomli_w

from chess_analyzer.config.secrets import PROVIDER_IDS
from chess_analyzer.models import CoachModel, CoachStyle, SpeechEngine

# Chaîne par défaut (gratuite) : on passe au suivant sur 429, clé absente ou panne.
DEFAULT_COACH_MODELS: tuple[CoachModel, ...] = (
    CoachModel("gemini", "gemini/gemini-flash-latest"),
    # Plus léger, même clé : prend le relais quand gemini-flash est surchargé (503).
    CoachModel("gemini", "gemini/gemini-flash-lite-latest"),
    CoachModel("groq", "groq/openai/gpt-oss-120b"),
)

DEFAULT_PIPER_VOICE = "fr_FR-siwis-medium"
DEFAULT_EDGE_VOICE = "fr-FR-DeniseNeural"


@dataclass(frozen=True, slots=True)
class SpeechSettings:
    """Lecture à voix haute : moteur, voix de chaque moteur, lecture automatique.

    Les noms de voix ne sont pas vérifiés ici (voir `speech/`) : une voix inconnue donne
    une erreur claire à la lecture, sans empêcher l'application de démarrer.
    """

    # edge-tts par défaut (choix de Florian) ; repli automatique sur Piper en cas d'échec.
    engine: SpeechEngine = SpeechEngine.EDGE
    piper_voice: str = DEFAULT_PIPER_VOICE
    edge_voice: str = DEFAULT_EDGE_VOICE
    autoplay: bool = True


# Volume par défaut du son des coups (0 à 100).
DEFAULT_MOVE_VOLUME = 50


@dataclass(frozen=True, slots=True)
class SoundSettings:
    """Son des pièces : un « poc » à chaque coup affiché (joué à la main ou en lecture)."""

    move: bool = True
    volume: int = DEFAULT_MOVE_VOLUME  # 0 à 100


@dataclass(frozen=True, slots=True)
class Settings:
    """Paramètres modifiables par l'utilisateur."""

    coach_style: CoachStyle = CoachStyle.COACH
    coach_models: tuple[CoachModel, ...] = field(default=DEFAULT_COACH_MODELS)
    speech: SpeechSettings = field(default_factory=SpeechSettings)
    sound: SoundSettings = field(default_factory=SoundSettings)
    # Compte affiché à la dernière utilisation (`None` : tous les comptes).
    last_player: int | None = None

    def with_style(self, style: CoachStyle) -> "Settings":
        """Copie avec un autre style de commentaire."""
        return replace(self, coach_style=style)

    def with_models(self, models: Sequence[CoachModel]) -> "Settings":
        """Copie avec une autre chaîne de modèles (ordre d'essai)."""
        return replace(self, coach_models=tuple(models))

    def with_speech(self, **changes: Any) -> "Settings":
        """Copie avec des paramètres de lecture modifiés (`engine`, `piper_voice`…)."""
        return replace(self, speech=replace(self.speech, **changes))

    def with_sound(self, **changes: Any) -> "Settings":
        """Copie avec le son des pièces modifié (`move`, `volume`)."""
        return replace(self, sound=replace(self.sound, **changes))


def default_settings_path() -> Path:
    """`$XDG_CONFIG_HOME/chess_analyzer/config.toml` (ou `~/.config/...`)."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config_home) / "chess_analyzer" / "config.toml"


def _parse_models(value: Any) -> tuple[CoachModel, ...]:
    if not isinstance(value, list):
        return DEFAULT_COACH_MODELS
    # Un fournisseur retiré de l'application (ex. Mistral, devenu payant) est ignoré.
    models = tuple(
        CoachModel(str(item["provider"]), str(item["model"]))
        for item in value
        if isinstance(item, dict) and item.get("provider") in PROVIDER_IDS and item.get("model")
    )
    return models or DEFAULT_COACH_MODELS


def _parse_speech(value: Any) -> SpeechSettings:
    if not isinstance(value, dict):
        return SpeechSettings()
    defaults = SpeechSettings()
    try:
        engine = SpeechEngine(value.get("engine", defaults.engine))
    except ValueError:
        engine = defaults.engine

    def text(name: str, default: str) -> str:
        item = value.get(name)
        return item.strip() if isinstance(item, str) and item.strip() else default

    autoplay = value.get("autoplay", defaults.autoplay)
    return SpeechSettings(
        engine=engine,
        piper_voice=text("piper_voice", defaults.piper_voice),
        edge_voice=text("edge_voice", defaults.edge_voice),
        autoplay=autoplay if isinstance(autoplay, bool) else defaults.autoplay,
    )


def _parse_sound(value: Any) -> SoundSettings:
    if not isinstance(value, dict):
        return SoundSettings()
    move = value.get("move")
    volume = value.get("volume")
    valid_volume = isinstance(volume, int) and not isinstance(volume, bool) and 0 <= volume <= 100
    return SoundSettings(
        move=move if isinstance(move, bool) else True,
        volume=volume if valid_volume else DEFAULT_MOVE_VOLUME,
    )


def load_settings(path: Path | None = None) -> Settings:
    """Lit les paramètres ; valeurs par défaut pour tout ce qui manque ou est invalide."""
    path = path or default_settings_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return Settings()
    coach = data.get("coach") if isinstance(data.get("coach"), dict) else {}
    try:
        style = CoachStyle(coach.get("style", CoachStyle.COACH))
    except ValueError:
        style = CoachStyle.COACH
    return Settings(
        coach_style=style,
        coach_models=_parse_models(coach.get("models")),
        speech=_parse_speech(data.get("speech")),
        sound=_parse_sound(data.get("sound")),
        last_player=_parse_last_player(data.get("ui")),
    )


def _parse_last_player(value: Any) -> int | None:
    player = value.get("last_player") if isinstance(value, dict) else None
    return (
        player if isinstance(player, int) and not isinstance(player, bool) and player > 0 else None
    )


def save_settings(settings: Settings, path: Path | None = None) -> Path:
    """Écrit les paramètres (crée le dossier si besoin) ; renvoie le chemin du fichier."""
    path = path or default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "coach": {
            "style": str(settings.coach_style),
            "models": [{"provider": m.provider, "model": m.model} for m in settings.coach_models],
        },
        "speech": {
            "engine": str(settings.speech.engine),
            "piper_voice": settings.speech.piper_voice,
            "edge_voice": settings.speech.edge_voice,
            "autoplay": settings.speech.autoplay,
        },
        "sound": {"move": settings.sound.move, "volume": settings.sound.volume},
    }
    if settings.last_player is not None:  # TOML n'a pas de valeur nulle
        data["ui"] = {"last_player": settings.last_player}
    path.write_text(tomli_w.dumps(data), encoding="utf-8")
    return path


def main() -> int:
    """Point d'entrée CLI : affiche le fichier de paramètres et les valeurs effectives."""
    path = default_settings_path()
    settings = load_settings(path)
    print(f"Fichier : {path} ({'présent' if path.exists() else 'absent, valeurs par défaut'})")
    print(f"Style du commentaire : {settings.coach_style} ({settings.coach_style.label})")
    print("Chaîne de modèles :")
    for m in settings.coach_models:
        print(f"  {m.provider:<8} {m.model}")
    sp = settings.speech
    voice = sp.piper_voice if sp.engine == SpeechEngine.PIPER else sp.edge_voice
    autoplay = "automatique" if sp.autoplay else "au clic"
    print(f"Lecture à voix haute : {sp.engine.label}, voix {voice}, {autoplay}")
    sound = f"volume {settings.sound.volume}" if settings.sound.move else "coupé"
    print(f"Son des pièces : {sound}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
