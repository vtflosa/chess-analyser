"""Tests de `speech/` : voix épinglées, texte prononçable, moteurs et repli.

Les téléchargements sont simulés par respx ; un seul test utilise vraiment Piper
(marqueur `piper`, ignoré si la voix siwis n'est pas installée).
"""

import hashlib
import io
import wave
from pathlib import Path

import httpx
import pytest
import respx

from chess_analyzer.config.settings import SpeechSettings
from chess_analyzer.downloads import ProgressCallback
from chess_analyzer.models import SpeechAudio, SpeechEngine
from chess_analyzer.speech import voices
from chess_analyzer.speech.text import speakable
from chess_analyzer.speech.tts import (
    EdgeSynthesizer,
    PiperSynthesizer,
    Speaker,
    SpeechError,
    Synthesizer,
    edge_available,
)
from chess_analyzer.speech.voices import (
    PIPER_VOICES,
    PiperVoiceInfo,
    VoiceError,
    VoiceFile,
    install_voice,
    installed_voice,
    voice_info,
    voices_dir,
)


@pytest.fixture(autouse=True)
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Les voix sont installées dans `tmp_path`, jamais dans le vrai dossier."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    return tmp_path / "data"


# --- Voix ------------------------------------------------------------------------------------

FAKE_ONNX = b"modele onnx factice" * 1000
FAKE_JSON = b'{"audio": {"sample_rate": 22050}}'


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def fake_voice(monkeypatch: pytest.MonkeyPatch) -> PiperVoiceInfo:
    """Voix factice (fichiers connus) ajoutée au catalogue."""
    folder = "fr/fr_FR/test/medium"
    info = PiperVoiceInfo(
        "fr_FR-test-medium",
        "Test",
        (
            VoiceFile(f"{folder}/fr_FR-test-medium.onnx", len(FAKE_ONNX), _sha(FAKE_ONNX)),
            VoiceFile(f"{folder}/fr_FR-test-medium.onnx.json", len(FAKE_JSON), _sha(FAKE_JSON)),
        ),
    )
    monkeypatch.setitem(PIPER_VOICES, info.name, info)
    return info


def _url(file: VoiceFile) -> str:
    return voices.DOWNLOAD_URL.format(commit=voices.VOICES_COMMIT, path=file.path)


def test_catalog_is_pinned() -> None:
    """Voix siwis et tom, URL sur un commit fixe, empreintes SHA-256 complètes."""
    assert set(PIPER_VOICES) == {"fr_FR-siwis-medium", "fr_FR-tom-medium"}
    assert len(voices.VOICES_COMMIT) == 40
    for info in PIPER_VOICES.values():
        assert [f.name for f in info.files] == [info.model_file, f"{info.model_file}.json"]
        assert all(len(f.sha256) == 64 and f.size > 0 for f in info.files)
        assert info.files[0].path.startswith("fr/fr_FR/")
    assert "/resolve/main/" not in _url(PIPER_VOICES["fr_FR-siwis-medium"].files[0])


def test_unknown_voice() -> None:
    with pytest.raises(VoiceError, match="inconnue"):
        voice_info("fr_FR-robot-high")


def test_voices_dir_follows_xdg(data_home: Path) -> None:
    assert voices_dir() == data_home / "chess_analyzer" / "voices"


def test_install_voice(fake_voice: PiperVoiceInfo) -> None:
    """Téléchargement des deux fichiers, vérification, progression cumulée."""
    seen: list[tuple[int, int | None]] = []
    assert installed_voice(fake_voice.name) is None
    with respx.mock() as router:
        router.get(_url(fake_voice.files[0])).mock(
            return_value=httpx.Response(200, content=FAKE_ONNX)
        )
        router.get(_url(fake_voice.files[1])).mock(
            return_value=httpx.Response(200, content=FAKE_JSON)
        )
        path = install_voice(fake_voice.name, on_progress=lambda r, t: seen.append((r, t)))
    assert path == voices_dir() / fake_voice.name / fake_voice.model_file
    assert path.read_bytes() == FAKE_ONNX
    assert installed_voice(fake_voice.name) == path
    assert seen[-1] == (fake_voice.size, fake_voice.size)
    # Déjà installée : aucun téléchargement (respx refuserait tout appel non prévu).
    with respx.mock():
        assert install_voice(fake_voice.name) == path


def test_install_voice_bad_checksum_installs_nothing(fake_voice: PiperVoiceInfo) -> None:
    with respx.mock() as router:
        router.get(_url(fake_voice.files[0])).mock(
            return_value=httpx.Response(200, content=FAKE_ONNX)
        )
        router.get(_url(fake_voice.files[1])).mock(return_value=httpx.Response(200, content=b"{}"))
        with pytest.raises(VoiceError, match="empreinte"):
            install_voice(fake_voice.name)
    assert installed_voice(fake_voice.name) is None
    assert [p.name for p in voices_dir().iterdir()] == []  # dossier temporaire supprimé


def test_install_voice_network_error(fake_voice: PiperVoiceInfo) -> None:
    with respx.mock() as router:
        router.get(_url(fake_voice.files[0])).mock(side_effect=httpx.ConnectError("hors ligne"))
        with pytest.raises(VoiceError, match="de la voix impossible"):
            install_voice(fake_voice.name)


def test_cli_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert voices.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "fr_FR-siwis-medium" in out and "63 Mo" in out


# --- Texte prononçable -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Qc3", "dame c3"),
        ("Nxf3+", "cavalier prend f3, échec"),
        ("Bxf7#", "fou prend f7, échec et mat"),
        ("O-O", "petit roque"),
        ("O-O-O", "grand roque"),
        ("0-0", "petit roque"),
        ("exd5", "e prend d5"),
        ("e8=Q", "e8 promotion dame"),
        ("exd8=N+", "e prend d8 promotion cavalier, échec"),
        ("Nbd7", "cavalier b d7"),
        ("R1e2", "tour 1 e2"),
        ("Qc3??", "dame c3, une gaffe"),
        ("Nf5!", "cavalier f5, un bon coup"),
        ("Cf3", "cavalier f3"),
        ("Dxb4", "dame prend b4"),
        ("5. Qc3", "coup 5 des blancs, dame c3"),
        ("5...Bb4", "coup 5 des noirs, fou b4"),
        ("12… Nf6", "coup 12 des noirs, cavalier f6"),
        ("1. e4", "coup 1 des blancs, e4"),
    ],
)
def test_speakable_moves(text: str, expected: str) -> None:
    assert speakable(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Ton cavalier en f3 protège le pion e5.",
        "Pourquoi pas e4? Ou bien d4 !",
        "Le coup 12 était bon, avec 3 pions de plus.",
        "Bravo ! C'est une belle partie. Qu'en penses-tu ?",
        "Ta dame est clouée par le fou.",
    ],
)
def test_speakable_leaves_prose_alone(text: str) -> None:
    assert speakable(text) == text


def test_speakable_in_sentence() -> None:
    assert speakable("Il fallait Nf3, puis O-O.") == "Il fallait cavalier f3, puis petit roque."


# --- Speaker et moteurs ------------------------------------------------------------------------


class FakeSynth:
    """Synthétiseur factice : renvoie le texte encodé, ou lève l'erreur donnée."""

    def __init__(self, engine: SpeechEngine, voice: str, error: Exception | None = None) -> None:
        self.engine = engine
        self.voice = voice
        self.error = error
        self.texts: list[str] = []

    def synthesize(self, text: str) -> SpeechAudio:
        self.texts.append(text)
        if self.error:
            raise self.error
        return SpeechAudio(text.encode(), "audio/test", self.engine, self.voice)


class Factory:
    def __init__(self, errors: dict[SpeechEngine, Exception] | None = None) -> None:
        self.errors = errors or {}
        self.created: dict[tuple[SpeechEngine, str], FakeSynth] = {}

    def __call__(
        self, engine: SpeechEngine, voice: str, on_download: ProgressCallback | None
    ) -> Synthesizer:
        synth = FakeSynth(engine, voice, self.errors.get(engine))
        self.created[(engine, voice)] = synth
        return synth


PIPER = SpeechSettings(engine=SpeechEngine.PIPER)


def test_speaker_uses_edge_by_default() -> None:
    factory = Factory()
    audio = Speaker(SpeechSettings(), factory).speak("Bonjour")
    assert (audio.engine, audio.voice) == (SpeechEngine.EDGE, "fr-FR-DeniseNeural")


def test_speaker_piper_converts_notation() -> None:
    factory = Factory()
    audio = Speaker(PIPER, factory).speak("Après Qc3, c'est perdu.")
    assert audio.engine is SpeechEngine.PIPER and audio.voice == "fr_FR-siwis-medium"
    assert audio.data == "Après dame c3, c'est perdu.".encode()
    assert audio.note is None


def test_speaker_uses_edge_when_chosen() -> None:
    factory = Factory()
    settings = SpeechSettings(engine=SpeechEngine.EDGE, edge_voice="fr-FR-HenriNeural")
    audio = Speaker(settings, factory).speak("Bonjour")
    assert (audio.engine, audio.voice) == (SpeechEngine.EDGE, "fr-FR-HenriNeural")
    assert list(factory.created) == [(SpeechEngine.EDGE, "fr-FR-HenriNeural")]


def test_speaker_falls_back_to_piper() -> None:
    factory = Factory({SpeechEngine.EDGE: SpeechError("edge-tts : pas de réseau")})
    speaker = Speaker(SpeechSettings(engine=SpeechEngine.EDGE), factory)
    audio = speaker.speak("Bonjour")
    assert audio.engine is SpeechEngine.PIPER
    assert audio.note is not None
    assert "pas de réseau" in audio.note and "voix locale" in audio.note


def test_speaker_piper_failure() -> None:
    factory = Factory({SpeechEngine.PIPER: VoiceError("Téléchargement de la voix impossible")})
    with pytest.raises(SpeechError, match="Lecture impossible : Téléchargement"):
        Speaker(PIPER, factory).speak("Bonjour")


def test_speaker_empty_text() -> None:
    with pytest.raises(SpeechError, match="Rien à lire"):
        Speaker(SpeechSettings(), Factory()).speak("   ")


def test_speaker_reuses_synthesizers_and_follows_updates() -> None:
    factory = Factory()
    speaker = Speaker(PIPER, factory)
    speaker.speak("un")
    speaker.speak("deux")
    assert factory.created[(SpeechEngine.PIPER, "fr_FR-siwis-medium")].texts == ["un", "deux"]
    speaker.update(SpeechSettings(engine=SpeechEngine.PIPER, piper_voice="fr_FR-tom-medium"))
    assert speaker.speak("trois").voice == "fr_FR-tom-medium"
    assert len(factory.created) == 2


def test_speaker_forwards_download_progress() -> None:
    seen: list[tuple[int, int | None]] = []

    def factory(
        engine: SpeechEngine, voice: str, on_download: ProgressCallback | None
    ) -> Synthesizer:
        assert on_download is not None
        on_download(10, 100)
        return FakeSynth(engine, voice)

    speaker = Speaker(SpeechSettings(), factory)
    speaker.on_download = lambda r, t: seen.append((r, t))
    speaker.speak("Bonjour")
    assert seen == [(10, 100)]


def test_piper_unknown_voice() -> None:
    with pytest.raises(VoiceError):
        PiperSynthesizer("fr_FR-robot-high")


@pytest.mark.skipif(not edge_available(), reason="edge-tts non installé")
def test_edge_synthesizer(monkeypatch: pytest.MonkeyPatch) -> None:
    """edge-tts simulé : MP3 lu depuis le fichier écrit, erreurs traduites."""
    import edge_tts

    calls: list[tuple[str, str]] = []

    class FakeCommunicate:
        def __init__(self, text: str, voice: str, **_: object) -> None:
            calls.append((text, voice))

        def save_sync(self, path: str) -> None:
            Path(path).write_bytes(b"ID3 mp3")

    monkeypatch.setattr(edge_tts, "Communicate", FakeCommunicate)
    audio = EdgeSynthesizer("fr-FR-DeniseNeural").synthesize("Bonjour")
    assert (audio.data, audio.mime_type, audio.engine) == (
        b"ID3 mp3",
        "audio/mpeg",
        SpeechEngine.EDGE,
    )
    assert calls == [("Bonjour", "fr-FR-DeniseNeural")]

    class FailingCommunicate(FakeCommunicate):
        def save_sync(self, path: str) -> None:
            raise edge_tts.exceptions.NoAudioReceived("No audio was received.")

    monkeypatch.setattr(edge_tts, "Communicate", FailingCommunicate)
    with pytest.raises(SpeechError, match="edge-tts : No audio"):
        EdgeSynthesizer("fr-FR-DeniseNeural").synthesize("Bonjour")


def test_edge_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("chess_analyzer.speech.tts.edge_available", lambda: False)
    with pytest.raises(SpeechError, match="pas installé"):
        EdgeSynthesizer("fr-FR-DeniseNeural").synthesize("Bonjour")


# --- Piper réel ----------------------------------------------------------------------------------

REAL_VOICES = Path.home() / ".local" / "share" / "chess_analyzer" / "voices"


@pytest.mark.piper
@pytest.mark.skipif(
    not (REAL_VOICES / "fr_FR-siwis-medium" / "fr_FR-siwis-medium.onnx").is_file(),
    reason="voix siwis non installée (python -m chess_analyzer.speech.voices)",
)
def test_real_piper(monkeypatch: pytest.MonkeyPatch) -> None:
    """Vraie synthèse avec la voix installée : WAV valide d'une durée plausible."""
    monkeypatch.setenv("XDG_DATA_HOME", str(REAL_VOICES.parent.parent))
    audio = PiperSynthesizer("fr_FR-siwis-medium").synthesize("Le cavalier protège le pion.")
    assert audio.mime_type == "audio/wav"
    with wave.open(io.BytesIO(audio.data)) as wav:
        duration = wav.getnframes() / wav.getframerate()
    assert 1.0 < duration < 6.0
