"""Tests des paramètres (TOML) et des clés API (trousseau), sans toucher au vrai trousseau."""

import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import KeyringLocked, PasswordDeleteError

from chess_analyzer.config.secrets import (
    PROVIDERS,
    KeyringStore,
    MemoryKeyStore,
    provider,
)
from chess_analyzer.config.settings import (
    ARROW_MODES,
    CLAUDE_EFFORTS,
    CLAUDE_MODELS,
    DEFAULT_COACH_MODELS,
    LiveSettings,
    Settings,
    SoundSettings,
    SpeechSettings,
    default_live_threads,
    default_settings_path,
    load_settings,
    save_settings,
    update_settings,
)
from chess_analyzer.models import CoachModel, CoachStyle, SpeechEngine

# --- Paramètres ---------------------------------------------------------------------------


def test_defaults_when_file_missing(tmp_path: Path) -> None:
    """Sans fichier : style coach et chaîne du banc d'essai v7 (Claude d'abord, Groq en dernier)."""
    settings = load_settings(tmp_path / "absent.toml")
    assert settings == Settings()
    assert settings.coach_style is CoachStyle.COACH
    assert [(m.provider, m.model) for m in settings.coach_models] == [
        ("claude-code", "claude-sonnet-5-5"),
        ("anthropic", "anthropic/claude-sonnet-5-5"),
        ("gemini", "gemini/gemini-flash-lite-latest"),
        ("gemini", "gemini/gemini-flash-latest"),
        ("groq", "groq/openai/gpt-oss-120b"),
    ]


def test_claude_defaults() -> None:
    """Claude par défaut : Sonnet 5.5, effort faible (banc d'essai v7) ; 4 modèles, 5 efforts."""
    settings = Settings()
    assert (settings.claude_model, settings.claude_effort) == ("claude-sonnet-5-5", "low")
    assert list(CLAUDE_MODELS) == [
        "claude-haiku-5-5",
        "claude-sonnet-5-5",
        "claude-opus-5-5",
        "claude-fable-5-2",
    ]
    assert list(CLAUDE_EFFORTS) == ["low", "medium", "high", "xhigh", "max"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "low"),
        ('claude_effort = "high"', "high"),
        ('claude_effort = "max"', "max"),
        ('claude_effort = "énorme"', "low"),
        ("claude_effort = 3", "low"),
    ],
)
def test_claude_effort_setting(tmp_path: Path, text: str, expected: str) -> None:
    """Effort de Claude : faible par défaut, valeur inconnue ignorée, gardé à l'enregistrement."""
    path = tmp_path / "config.toml"
    path.write_text(f"[coach]\n{text}\n", encoding="utf-8")
    settings = load_settings(path)
    assert settings.claude_effort == expected
    save_settings(settings, path)
    assert load_settings(path).claude_effort == expected


def test_with_claude_changes_both_claude_links() -> None:
    """Un autre modèle Claude remplace celui de l'abonnement et celui de la clé API, à la même
    place ; les autres maillons et l'effort ne bougent pas."""
    settings = Settings().with_claude("claude-opus-5-5")
    assert settings.claude_model == "claude-opus-5-5"
    assert settings.claude_effort == "low"
    assert settings.coach_models == (
        CoachModel("claude-code", "claude-opus-5-5"),
        CoachModel("anthropic", "anthropic/claude-opus-5-5"),
        *DEFAULT_COACH_MODELS[2:],
    )
    assert settings.with_claude(effort="xhigh").coach_models == settings.coach_models
    assert settings.with_claude(effort="xhigh").claude_effort == "xhigh"


def test_with_claude_merges_duplicate_links() -> None:
    """Deux maillons Claude du même fournisseur (fichier écrit à la main) : un seul reste."""
    chain = (
        CoachModel("claude-code", "claude-sonnet-5-5"),
        CoachModel("gemini", "gemini/x"),
        CoachModel("claude-code", "claude-haiku-5-5"),
    )
    settings = Settings(coach_models=chain).with_claude("claude-fable-5-2")
    assert settings.coach_models == (
        CoachModel("claude-code", "claude-fable-5-2"),
        CoachModel("gemini", "gemini/x"),
    )


def test_with_claude_rejects_unknown_values() -> None:
    """Modèle ou effort inconnu, ou chaîne sans Claude : erreur claire, rien de changé."""
    with pytest.raises(ValueError, match="Modèle Claude inconnu"):
        Settings().with_claude("gpt-5")
    with pytest.raises(ValueError, match="Effort inconnu"):
        Settings().with_claude(effort="ultra")
    without = Settings(coach_models=(CoachModel("gemini", "gemini/x"),))
    assert without.claude_model == "claude-sonnet-5-5"
    with pytest.raises(ValueError, match="Aucun modèle Claude"):
        without.with_claude("claude-opus-5-5")


def test_claude_model_read_from_chain(tmp_path: Path) -> None:
    """Le modèle Claude est celui du premier maillon Claude du fichier, sans préfixe."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[coach]\nmodels = [{ provider = "gemini", model = "gemini/x" },'
        ' { provider = "anthropic", model = "anthropic/claude-haiku-5-5" }]\n',
        encoding="utf-8",
    )
    assert load_settings(path).claude_model == "claude-haiku-5-5"


def test_round_trip(tmp_path: Path) -> None:
    """Écrire puis relire donne les mêmes paramètres ; le dossier est créé."""
    path = tmp_path / "sous" / "config.toml"
    settings = Settings(CoachStyle.DETAILED, (CoachModel("anthropic", "claude-haiku-5-5"),))
    assert save_settings(settings, path) == path
    assert load_settings(path) == settings
    assert 'style = "detailed"' in path.read_text(encoding="utf-8")


def test_invalid_values_fall_back_to_defaults(tmp_path: Path) -> None:
    """Style inconnu, modèles mal formés ou TOML cassé : valeurs par défaut, sans planter."""
    path = tmp_path / "config.toml"
    path.write_text('[coach]\nstyle = "bavard"\nmodels = [{ provider = "x" }]\n', encoding="utf-8")
    settings = load_settings(path)
    assert settings.coach_style is CoachStyle.COACH
    assert settings.coach_models == DEFAULT_COACH_MODELS
    path.write_text("ceci n'est pas du TOML = = =", encoding="utf-8")
    assert load_settings(path) == Settings()


def test_with_style() -> None:
    assert Settings().with_style(CoachStyle.SHORT).coach_style is CoachStyle.SHORT


def test_default_path_follows_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert default_settings_path() == tmp_path / "chess_analyzer" / "config.toml"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert default_settings_path() == Path.home() / ".config/chess_analyzer/config.toml"


def test_style_labels() -> None:
    assert all(style.label for style in CoachStyle)
    assert all(engine.label for engine in SpeechEngine)


def test_speech_defaults(tmp_path: Path) -> None:
    """Par défaut : edge-tts (repli Piper siwis), lecture automatique."""
    speech = load_settings(tmp_path / "absent.toml").speech
    assert speech == SpeechSettings()
    assert speech.engine is SpeechEngine.EDGE
    assert speech.edge_voice == "fr-FR-DeniseNeural"
    assert speech.piper_voice == "fr_FR-siwis-medium"
    assert speech.autoplay is True


def test_speech_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    settings = Settings().with_speech(
        engine=SpeechEngine.EDGE, edge_voice="fr-FR-HenriNeural", autoplay=False
    )
    save_settings(settings, path)
    assert load_settings(path) == settings
    text = path.read_text(encoding="utf-8")
    assert "[speech]" in text and 'engine = "edge"' in text and "autoplay = false" in text


def test_speech_invalid_values(tmp_path: Path) -> None:
    """Moteur inconnu, voix vide, autoplay non booléen : valeurs par défaut."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[speech]\nengine = "robot"\npiper_voice = "  "\nautoplay = "oui"\n'
        'edge_voice = "fr-FR-HenriNeural"\n',
        encoding="utf-8",
    )
    speech = load_settings(path).speech
    assert speech == SpeechSettings(edge_voice="fr-FR-HenriNeural")
    path.write_text('speech = "pas une table"\n', encoding="utf-8")
    assert load_settings(path).speech == SpeechSettings()


# --- Clés API ------------------------------------------------------------------------------


class MemoryBackend(KeyringBackend):
    """Trousseau en mémoire, pour ne jamais toucher au vrai trousseau dans les tests."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise PasswordDeleteError("absente")
        del self.store[(service, username)]


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryBackend]:
    previous = keyring.get_keyring()
    memory = MemoryBackend()
    keyring.set_keyring(memory)
    for p in PROVIDERS:
        monkeypatch.delenv(p.env_var, raising=False)
    yield memory
    keyring.set_keyring(previous)


def test_keyring_store(backend: MemoryBackend) -> None:
    """Enregistrer, lire, effacer une clé ; espaces retirés ; clé vide = effacement."""
    store = KeyringStore()
    assert store.get("gemini") is None
    store.set("gemini", "  cle-de-test  ")
    assert backend.store[("chess-analyzer", "gemini")] == "cle-de-test"
    assert store.has("gemini")
    store.set("gemini", "")
    assert not store.has("gemini")
    store.delete("gemini")  # déjà absente : pas d'erreur


def test_keyring_store_env_fallback(
    backend: MemoryBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sans clé dans le trousseau, la variable d'environnement sert (développement)."""
    monkeypatch.setenv("GROQ_API_KEY", "cle-env")
    assert KeyringStore().get("groq") == "cle-env"
    KeyringStore().set("groq", "cle-trousseau")
    assert KeyringStore().get("groq") == "cle-trousseau"


def test_unknown_provider(backend: MemoryBackend) -> None:
    with pytest.raises(ValueError, match="inconnu"):
        KeyringStore().set("openrouter", "x")
    with pytest.raises(ValueError, match="inconnu"):
        provider("openrouter")


def test_memory_store() -> None:
    store = MemoryKeyStore({"groq": "k"})
    assert store.has("groq") and not store.has("gemini")
    store.delete("groq")
    assert store.get("groq") is None


def test_providers_have_key_urls() -> None:
    assert [p.id for p in PROVIDERS] == ["claude-code", "anthropic", "gemini", "groq"]
    assert all(p.key_url.startswith("https://") for p in PROVIDERS)
    assert [p.id for p in PROVIDERS if not p.needs_key] == ["claude-code"]


def test_last_player_round_trip(tmp_path: Path) -> None:
    """Le dernier compte affiché est gardé dans `[ui]` ; absent ou invalide → `None`."""
    path = tmp_path / "config.toml"
    assert load_settings(path).last_player is None
    save_settings(replace(Settings(), last_player=3), path)
    assert load_settings(path).last_player == 3
    save_settings(Settings(), path)
    assert "[ui]" not in path.read_text(encoding="utf-8")
    path.write_text('[ui]\nlast_player = "x"\n', encoding="utf-8")
    assert load_settings(path).last_player is None


def test_removed_provider_is_ignored(tmp_path: Path) -> None:
    """Un fournisseur retiré de l'application (Mistral, devenu payant) est ignoré à la lecture."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[coach]\nmodels = [\n  { provider = "mistral", model = "mistral/mistral-small-latest" },\n'
        '  { provider = "groq", model = "groq/openai/gpt-oss-120b" },\n]\n',
        encoding="utf-8",
    )
    assert [m.provider for m in load_settings(path).coach_models] == ["groq"]


def test_sound_settings(tmp_path: Path) -> None:
    """Son des pièces : activé à 50 par défaut, gardé dans `[sound]`, valeurs invalides ignorées."""
    path = tmp_path / "config.toml"
    assert load_settings(path).sound == SoundSettings(move=True, volume=50)
    save_settings(Settings().with_sound(move=False, volume=20), path)
    assert load_settings(path).sound == SoundSettings(move=False, volume=20)
    path.write_text('[sound]\nmove = "oui"\nvolume = 300\n', encoding="utf-8")
    assert load_settings(path).sound == SoundSettings()


def test_live_settings(tmp_path: Path) -> None:
    """Analyse en direct : 8 s, 2 lignes, cœurs − 1, 64 Mo ; valeurs hors bornes ignorées."""
    path = tmp_path / "config.toml"
    live = load_settings(path).live
    assert (live.time_s, live.lines, live.hash_mb) == (8, 2, 64)
    assert live.threads == default_live_threads()
    save_settings(Settings().with_live(time_s=12, lines=3, threads=1, hash_mb=256), path)
    assert load_settings(path).live == LiveSettings(12, 3, 1, 256)
    path.write_text(
        "[live]\ntime_s = 7\nlines = 4\nthreads = 999\nhash_mb = 100\n", encoding="utf-8"
    )
    assert load_settings(path).live == LiveSettings()


def test_arrow_settings(tmp_path: Path) -> None:
    """Flèches : entraîneur + meilleurs coups par défaut, gardé dans `[board]`."""
    path = tmp_path / "config.toml"
    assert load_settings(path).arrows == "coach+best"
    for mode in ARROW_MODES:
        save_settings(Settings().with_arrows(mode), path)
        assert load_settings(path).arrows == mode
    assert "[board]" in path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="flèches"):
        Settings().with_arrows("partout")
    path.write_text('[board]\narrows = "partout"\n', encoding="utf-8")
    assert load_settings(path).arrows == "coach+best"


def test_save_is_atomic(tmp_path: Path) -> None:
    """Écriture par renommage : aucun fichier temporaire ne traîne, le contenu est complet."""
    path = tmp_path / "config.toml"
    save_settings(Settings(coach_style=CoachStyle.DETAILED), path)
    save_settings(Settings(coach_style=CoachStyle.SHORT), path)
    assert [p.name for p in tmp_path.iterdir()] == ["config.toml"]
    assert load_settings(path).coach_style is CoachStyle.SHORT


def test_concurrent_updates_are_not_lost(tmp_path: Path) -> None:
    """Modifications simultanées (un thread par appel pywebview) : aucune n'en écrase une autre."""
    path = tmp_path / "config.toml"

    def increment(settings: Settings) -> Settings:
        return replace(settings, last_player=(settings.last_player or 0) + 1)

    threads = [
        threading.Thread(target=lambda: [update_settings(increment, path) for _ in range(5)])
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert load_settings(path).last_player == 40


class LockedBackend(MemoryBackend):
    """Trousseau verrouillé (fenêtre de mot de passe fermée) ou absent."""

    asked = 0

    def get_password(self, service: str, username: str) -> str | None:
        self.asked += 1
        raise KeyringLocked("Failed to unlock the collection!")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise KeyringLocked("Failed to unlock the collection!")


def test_locked_keyring_is_like_no_key(
    backend: MemoryBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trousseau indisponible : comme sans clé (⚙ Paramètres s'ouvre, Claude Code répond), et on
    ne redemande pas son mot de passe à chaque lecture. Enregistrer une clé le dit en clair."""
    locked = LockedBackend()
    keyring.set_keyring(locked)
    store = KeyringStore()
    assert store.get("gemini") is None and not store.has("groq")
    assert locked.asked == 1
    monkeypatch.setenv("GROQ_API_KEY", "cle-env")
    assert store.get("groq") == "cle-env"
    with pytest.raises(RuntimeError, match="Trousseau"):
        store.set("gemini", "cle")
    monkeypatch.setattr("chess_analyzer.config.secrets.KEYRING_RETRY_S", 0.0)
    keyring.set_keyring(backend)
    backend.store[("chess-analyzer", "gemini")] = "cle-de-test"
    assert store.get("gemini") == "cle-de-test"  # trousseau déverrouillé depuis


def test_unreadable_settings_file(tmp_path: Path) -> None:
    """Fichier abîmé (pas de l'UTF-8) : valeurs par défaut, l'application démarre."""
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xff\xfe[coach]")
    assert load_settings(path) == Settings()


def test_tests_never_touch_the_real_settings() -> None:
    assert not default_settings_path().is_relative_to(Path.home())


@pytest.mark.parametrize(
    ("text", "expected"),
    [("", True), ("prepare = false", False), ("prepare = true", True), ('prepare = "?"', True)],
)
def test_prepare_setting(tmp_path: Path, text: str, expected: bool) -> None:
    """Préparation à l'avance : active par défaut, désactivable, gardée à l'enregistrement."""
    path = tmp_path / "config.toml"
    path.write_text(f"[coach]\n{text}\n", encoding="utf-8")
    settings = load_settings(path)
    assert settings.prepare is expected
    save_settings(settings, path)
    assert load_settings(path).prepare is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", True),
        ("[update]\nauto = false", False),
        ("[update]\nauto = true", True),
        ('[update]\nauto = "non"', True),
        ("update = false", True),
    ],
)
def test_auto_update_setting(tmp_path: Path, text: str, expected: bool) -> None:
    """Mises à jour automatiques : actives par défaut, désactivables, gardées à l'enregistrement."""
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    settings = load_settings(path)
    assert settings.auto_update is expected
    save_settings(settings, path)
    assert load_settings(path).auto_update is expected
    assert f"[update]\nauto = {str(expected).lower()}" in path.read_text(encoding="utf-8")
