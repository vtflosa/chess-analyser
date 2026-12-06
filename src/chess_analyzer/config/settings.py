"""Paramètres de l'application, dans un fichier TOML.

Emplacement : `$XDG_CONFIG_HOME/chess_analyzer/config.toml` (soit
`~/.config/chess_analyzer/config.toml`). Lecture avec `tomllib`, écriture avec `tomli-w`.
Fichier absent ou valeur invalide → valeurs par défaut, sans planter.

Exemple :

    [coach]
    style = "coach"   # coach | short | detailed
    models = [
      { provider = "gemini", model = "gemini/gemini-flash-lite-latest" },
      { provider = "groq", model = "groq/openai/gpt-oss-120b" },
    ]
    prepare = true    # commentaires des 3 dernières parties préparés à l'avance
    claude_effort = "low"   # effort de Claude : low | medium | high | xhigh | max

    [speech]
    engine = "edge"                     # edge (en ligne, edge-tts) | piper (local)
    piper_voice = "fr_FR-siwis-medium"
    edge_voice = "fr-FR-DeniseNeural"
    autoplay = true                     # lecture automatique du commentaire

    [sound]
    move = true                         # petit son « poc » à chaque coup affiché
    volume = 50                         # 0 à 100

    [live]                              # analyse en direct de la position affichée
    time_s = 8                          # 4, 6, 8, 10 ou 12 secondes
    lines = 2                           # 1 à 3 lignes (flèches)
    threads = 7                         # cœurs utilisés (1 à os.cpu_count())
    hash_mb = 64                        # mémoire de Stockfish : 16 à 1024 Mo

    [board]
    arrows = "coach+best"               # coach+best | best | coach | none

    [cache]
    max_mb = 500                        # cache disque : 300 à 1000 Mo, par pas de 100

    [update]
    auto = true                         # mises à jour automatiques (application installée)

Les clés API ne sont **jamais** ici : voir `config/secrets.py`.

Test manuel :

    python -m chess_analyzer.config.settings
"""

import os
import tempfile
import threading
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import tomli_w

from chess_analyzer.cache_budget import DEFAULT_CACHE_MB, nearest_choice
from chess_analyzer.config.secrets import ANTHROPIC, CLAUDE_CODE, PROVIDER_IDS
from chess_analyzer.models import CoachModel, CoachStyle, SpeechEngine

# Claude, par l'abonnement (Claude Code) et par clé API : même modèle, même effort, choisis dans
# ⚙ Paramètres. Défaut (choix de Florian, banc d'essai v7 du 29/11/2026, 58 positions, arbitre
# Opus à l'aveugle) : Sonnet effort low, 8,1/10, 3,4 s, aussi juste que medium et qu'Opus low
# (7,5, 6,7 s) ; Haiku low 4,1 (erreurs d'échecs), juste seulement à partir de high (10 à 17 s).
# Fable 5.2 n'a pas été mesuré ; par l'abonnement de Florian, il demande des crédits
# d'utilisation en plus (« requires usage credits », 06/12/2026). Tous acceptent les 5 efforts (`claude --effort`, API
# `output_config.effort`, litellm `reasoning_effort`).
CLAUDE_MODELS: dict[str, str] = {
    "claude-haiku-5-5": "Haiku 5.5 — le plus rapide, moins juste",
    "claude-sonnet-5-5": "Sonnet 5.5 — conseillé (par défaut)",
    "claude-opus-5-5": "Opus 5.5 — plus lent (≈ 9 s)",
    "claude-fable-5-2": "Fable 5.2 — le plus puissant, crédits en plus de l'abonnement",
}
DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"
CLAUDE_EFFORTS: dict[str, str] = {
    "low": "Faible — rapide, conseillé (par défaut)",
    "medium": "Moyen",
    "high": "Élevé",
    "xhigh": "Très élevé",
    "max": "Maximal — le plus lent",
}
DEFAULT_CLAUDE_EFFORT = "low"
# Fournisseurs dont le modèle est un Claude (le modèle de la clé API est préfixé par litellm).
_CLAUDE_PREFIX = {CLAUDE_CODE: "", ANTHROPIC: "anthropic/"}

# Chaîne par défaut : on passe au suivant sur 429, clé absente (Claude Code non installé) ou
# panne. Ordre (choix de Florian : meilleur rapport vitesse / qualité, banc d'essai v7 du
# 29/11/2026, 58 positions, arbitre Opus à l'aveugle, note /10, erreurs graves, temps médian) :
# 1. Claude Code, Sonnet low par l'abonnement, sans clé : 8,1, 2 %, 3,4 s ;
# 2. le même par clé API (≈ 0,005 $ le commentaire) ;
# 3. Gemini flash-lite (gratuit) : 5,3, 7 %, 4,0 s, juste mais vague ;
# 4. Gemini flash (gratuit) : 7,2 mais 1 réponse sur 23 (503, délais, quota du jour) ;
# 5. gpt-oss-120b (Groq, gratuit) : 4,2, 57 % d'erreurs graves, gardé en dernier recours.
DEFAULT_COACH_MODELS: tuple[CoachModel, ...] = (
    CoachModel(CLAUDE_CODE, DEFAULT_CLAUDE_MODEL),
    CoachModel(ANTHROPIC, f"anthropic/{DEFAULT_CLAUDE_MODEL}"),
    CoachModel("gemini", "gemini/gemini-flash-lite-latest"),
    CoachModel("gemini", "gemini/gemini-flash-latest"),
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


# Analyse en direct (choix de Florian) : temps limité, pas de limite de profondeur.
LIVE_TIME_CHOICES = (4, 6, 8, 10, 12)
LIVE_MAX_LINES = 3
LIVE_HASH_CHOICES = (16, 32, 64, 128, 256, 512, 1024)


def cpu_count() -> int:
    """Nombre de cœurs logiques de la machine (8 sur un i7-6700 : 4 cœurs × 2)."""
    return os.cpu_count() or 2


def default_live_threads() -> int:
    """Tous les cœurs sauf un, pour garder l'interface fluide."""
    return max(1, cpu_count() - 1)


@dataclass(frozen=True, slots=True)
class LiveSettings:
    """Analyse en direct de la position affichée : temps maxi, lignes, cœurs, mémoire."""

    time_s: int = 8
    lines: int = 2
    threads: int = field(default_factory=default_live_threads)
    hash_mb: int = 64


# Flèches sur l'échiquier (choix de Florian, réglage de la revue de Chess.com) : meilleurs
# coups de Stockfish (vert, épaisseur selon leur écart) et flèches de l'entraîneur (orange,
# rouge, bleu).
ARROW_MODES: dict[str, str] = {
    "coach+best": "Entraîneur + meilleurs coups",
    "best": "Meilleurs coups",
    "coach": "Entraîneur",
    "none": "Aucune",
}
DEFAULT_ARROWS = "coach+best"


@dataclass(frozen=True, slots=True)
class Settings:
    """Paramètres modifiables par l'utilisateur."""

    coach_style: CoachStyle = CoachStyle.COACH
    coach_models: tuple[CoachModel, ...] = field(default=DEFAULT_COACH_MODELS)
    # Commentaires et voix des dernières parties préparés à l'avance (IA, voix en ligne).
    prepare: bool = True
    # Effort de Claude (clé de `CLAUDE_EFFORTS`) ; son modèle est celui de la chaîne.
    claude_effort: str = DEFAULT_CLAUDE_EFFORT
    speech: SpeechSettings = field(default_factory=SpeechSettings)
    sound: SoundSettings = field(default_factory=SoundSettings)
    live: LiveSettings = field(default_factory=LiveSettings)
    # Compte affiché à la dernière utilisation (`None` : tous les comptes).
    last_player: int | None = None
    # Flèches sur l'échiquier : une clé de `ARROW_MODES`.
    arrows: str = DEFAULT_ARROWS
    # Cache disque en Mo (voir `cache_budget.py`).
    cache_mb: int = DEFAULT_CACHE_MB
    # Mises à jour automatiques (application installée) ; sinon seulement à la demande.
    auto_update: bool = True

    def with_style(self, style: CoachStyle) -> "Settings":
        """Copie avec un autre style de commentaire."""
        return replace(self, coach_style=style)

    def with_models(self, models: Sequence[CoachModel]) -> "Settings":
        """Copie avec une autre chaîne de modèles (ordre d'essai)."""
        return replace(self, coach_models=tuple(models))

    @property
    def claude_model(self) -> str:
        """Modèle Claude de la chaîne (le premier maillon Claude), sans le préfixe de litellm."""
        for m in self.coach_models:
            if m.provider in _CLAUDE_PREFIX:
                return m.model.removeprefix(_CLAUDE_PREFIX[m.provider])
        return DEFAULT_CLAUDE_MODEL

    def with_claude(self, model: str | None = None, effort: str | None = None) -> "Settings":
        """Copie avec un autre modèle Claude (tous les maillons Claude de la chaîne, abonnement
        et clé API) et / ou un autre effort ; `ValueError` si l'un ou l'autre est inconnu."""
        if effort is not None and effort not in CLAUDE_EFFORTS:
            raise ValueError(f"Effort inconnu : {effort}")
        settings = replace(self, claude_effort=effort) if effort is not None else self
        if model is None:
            return settings
        if model not in CLAUDE_MODELS:
            raise ValueError(f"Modèle Claude inconnu : {model}")
        if not any(m.provider in _CLAUDE_PREFIX for m in self.coach_models):
            raise ValueError("Aucun modèle Claude dans l'ordre d'essai (fichier de paramètres)")
        chain: list[CoachModel] = []
        for m in self.coach_models:
            if m.provider in _CLAUDE_PREFIX:
                m = CoachModel(m.provider, _CLAUDE_PREFIX[m.provider] + model)
            if m not in chain:  # deux maillons Claude du même fournisseur : un seul reste
                chain.append(m)
        return settings.with_models(chain)

    def with_speech(self, **changes: Any) -> "Settings":
        """Copie avec des paramètres de lecture modifiés (`engine`, `piper_voice`…)."""
        return replace(self, speech=replace(self.speech, **changes))

    def with_live(self, **changes: Any) -> "Settings":
        """Copie avec l'analyse en direct modifiée (`time_s`, `lines`, `threads`, `hash_mb`)."""
        return replace(self, live=replace(self.live, **changes))

    def with_sound(self, **changes: Any) -> "Settings":
        """Copie avec le son des pièces modifié (`move`, `volume`)."""
        return replace(self, sound=replace(self.sound, **changes))

    def with_arrows(self, mode: str) -> "Settings":
        """Copie avec un autre choix de flèches (clé de `ARROW_MODES`)."""
        if mode not in ARROW_MODES:
            raise ValueError(f"Choix de flèches inconnu : {mode}")
        return replace(self, arrows=mode)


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


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_live(value: Any) -> LiveSettings:
    defaults = LiveSettings()
    if not isinstance(value, dict):
        return defaults
    time_s, lines = _int(value.get("time_s")), _int(value.get("lines"))
    threads, hash_mb = _int(value.get("threads")), _int(value.get("hash_mb"))
    return LiveSettings(
        time_s=time_s if time_s in LIVE_TIME_CHOICES else defaults.time_s,
        lines=lines if lines is not None and 1 <= lines <= LIVE_MAX_LINES else defaults.lines,
        threads=threads
        if threads is not None and 1 <= threads <= cpu_count()
        else defaults.threads,
        hash_mb=hash_mb if hash_mb in LIVE_HASH_CHOICES else defaults.hash_mb,
    )


def load_settings(path: Path | None = None) -> Settings:
    """Lit les paramètres ; valeurs par défaut pour tout ce qui manque ou est invalide."""
    path = path or default_settings_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # TOML invalide ou octets qui ne sont pas de l'UTF-8
        return Settings()
    coach = data.get("coach") if isinstance(data.get("coach"), dict) else {}
    try:
        style = CoachStyle(coach.get("style", CoachStyle.COACH))
    except ValueError:
        style = CoachStyle.COACH
    return Settings(
        coach_style=style,
        coach_models=_parse_models(coach.get("models")),
        prepare=coach.get("prepare") is not False,
        claude_effort=_parse_effort(coach.get("claude_effort")),
        speech=_parse_speech(data.get("speech")),
        sound=_parse_sound(data.get("sound")),
        live=_parse_live(data.get("live")),
        last_player=_parse_last_player(data.get("ui")),
        arrows=_parse_arrows(data.get("board")),
        cache_mb=_parse_cache(data.get("cache")),
        auto_update=_parse_auto_update(data.get("update")),
    )


def _parse_effort(value: Any) -> str:
    return value if isinstance(value, str) and value in CLAUDE_EFFORTS else DEFAULT_CLAUDE_EFFORT


def _parse_auto_update(value: Any) -> bool:
    return not (isinstance(value, dict) and value.get("auto") is False)


def _parse_cache(value: Any) -> int:
    max_mb = _int(value.get("max_mb")) if isinstance(value, dict) else None
    return DEFAULT_CACHE_MB if max_mb is None else nearest_choice(max_mb)


def _parse_arrows(value: Any) -> str:
    mode = value.get("arrows") if isinstance(value, dict) else None
    return mode if isinstance(mode, str) and mode in ARROW_MODES else DEFAULT_ARROWS


def _parse_last_player(value: Any) -> int | None:
    player = value.get("last_player") if isinstance(value, dict) else None
    return (
        player if isinstance(player, int) and not isinstance(player, bool) and player > 0 else None
    )


# Les appels pywebview tournent chacun dans leur thread : une modification (lire, changer,
# écrire) se fait sous ce verrou, pour qu'une autre ne l'écrase pas entre-temps.
_LOCK = threading.RLock()


def update_settings(change: Callable[[Settings], Settings], path: Path | None = None) -> Settings:
    """Lit les paramètres, applique `change` et enregistre le résultat, sans course possible
    avec une autre modification ; renvoie les nouveaux paramètres."""
    with _LOCK:
        settings = change(load_settings(path))
        save_settings(settings, path)
        return settings


def save_settings(settings: Settings, path: Path | None = None) -> Path:
    """Écrit les paramètres (crée le dossier si besoin) ; renvoie le chemin du fichier.

    Écriture dans un fichier temporaire puis renommage : une lecture simultanée voit
    l'ancien fichier ou le nouveau, jamais un fichier vide ou à moitié écrit (qui donnerait
    les valeurs par défaut).
    """
    path = path or default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "coach": {
            "style": str(settings.coach_style),
            "models": [{"provider": m.provider, "model": m.model} for m in settings.coach_models],
            "prepare": settings.prepare,
            "claude_effort": settings.claude_effort,
        },
        "speech": {
            "engine": str(settings.speech.engine),
            "piper_voice": settings.speech.piper_voice,
            "edge_voice": settings.speech.edge_voice,
            "autoplay": settings.speech.autoplay,
        },
        "sound": {"move": settings.sound.move, "volume": settings.sound.volume},
        "live": {
            "time_s": settings.live.time_s,
            "lines": settings.live.lines,
            "threads": settings.live.threads,
            "hash_mb": settings.live.hash_mb,
        },
        "board": {"arrows": settings.arrows},
        "cache": {"max_mb": settings.cache_mb},
        "update": {"auto": settings.auto_update},
    }
    if settings.last_player is not None:  # TOML n'a pas de valeur nulle
        data["ui"] = {"last_player": settings.last_player}
    text = tomli_w.dumps(data)
    with _LOCK:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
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
    print(f"Claude : {settings.claude_model}, effort {settings.claude_effort}")
    sp = settings.speech
    voice = sp.piper_voice if sp.engine == SpeechEngine.PIPER else sp.edge_voice
    autoplay = "automatique" if sp.autoplay else "au clic"
    print(f"Lecture à voix haute : {sp.engine.label}, voix {voice}, {autoplay}")
    sound = f"volume {settings.sound.volume}" if settings.sound.move else "coupé"
    print(f"Son des pièces : {sound}")
    lv = settings.live
    print(
        f"Analyse en direct : {lv.time_s} s, {lv.lines} ligne(s), "
        f"{lv.threads} / {cpu_count()} cœurs, {lv.hash_mb} Mo"
    )
    print(f"Flèches : {ARROW_MODES[settings.arrows]}")
    print(f"Cache disque : {settings.cache_mb} Mo au plus")
    print(f"Mises à jour automatiques : {'oui' if settings.auto_update else 'non'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
