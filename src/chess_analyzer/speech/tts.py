"""Synthèse vocale du commentaire : edge-tts (en ligne, par défaut) et Piper (local, repli).

`Speaker.speak(text)` choisit le moteur selon les paramètres (`SpeechSettings`) et renvoie
un `SpeechAudio` en mémoire (WAV pour Piper, MP3 pour edge-tts) ; l'interface le lit avec
un élément `<audio>`. Si edge-tts échoue (réseau, paquet absent), on se rabat sur Piper
avec une `note` qui l'explique. Le texte passe d'abord par `speakable` (notation → oral).

- Piper (repli, ou au choix) : la voix est téléchargée au premier usage
  (`speech/voices.py`, empreinte vérifiée), puis chargée une seule fois (≈ 0,5 s) et
  gardée en mémoire. Synthèse ≈ 0,8 s pour 15 s de parole (i7-6700, voix siwis).
- edge-tts (par défaut) : voix neuronales de Microsoft, gratuites, sans clé ; le texte du
  commentaire (sans pseudo) est envoyé à Microsoft.
- Cache disque (`speech/cache.py`) : un texte déjà lu avec la même voix n'est pas
  resynthétisé ; les phrases des commentaires standards sont pré-générées (`prepare`).

Test manuel :

    python -m chess_analyzer.speech.tts "Cinq Qc3 est une gaffe." [--engine edge] [--out f.wav]
"""

import argparse
import importlib.util
import io
import sys
import tempfile
import threading
import wave
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from chess_analyzer.config.settings import SpeechSettings
from chess_analyzer.downloads import ProgressCallback
from chess_analyzer.models import SpeechAudio, SpeechEngine
from chess_analyzer.speech.cache import AudioCache
from chess_analyzer.speech.text import speakable
from chess_analyzer.speech.voices import VoiceError, install_voice, installed_voice, voice_info

# Voix françaises d'edge-tts proposées dans l'interface.
EDGE_VOICES: dict[str, str] = {
    "fr-FR-DeniseNeural": "Denise (femme)",
    "fr-FR-HenriNeural": "Henri (homme)",
}
EDGE_TIMEOUT_S = 20


class SpeechError(Exception):
    """Lecture impossible (message en français, pour l'interface)."""


class Synthesizer(Protocol):
    """Un moteur de synthèse avec une voix choisie."""

    def synthesize(self, text: str) -> SpeechAudio: ...


def edge_available() -> bool:
    """`True` si le paquet edge-tts est installé (dépendance, normalement toujours là)."""
    return importlib.util.find_spec("edge_tts") is not None


class PiperSynthesizer:
    """Piper, en local. La voix est installée si besoin, chargée au premier appel."""

    def __init__(self, voice: str, on_download: ProgressCallback | None = None) -> None:
        voice_info(voice)  # VoiceError si la voix est inconnue
        self.voice = voice
        self._on_download = on_download
        self._model: Any = None
        self._lock = threading.Lock()  # appels pywebview sur plusieurs threads

    def _load(self) -> Any:
        if self._model is None:
            from piper import PiperVoice

            path = installed_voice(self.voice) or install_voice(
                self.voice, on_progress=self._on_download
            )
            self._model = PiperVoice.load(path)
        return self._model

    def synthesize(self, text: str) -> SpeechAudio:
        buffer = io.BytesIO()
        with self._lock:
            model = self._load()
            with wave.open(buffer, "wb") as wav:
                model.synthesize_wav(text, wav)
        return SpeechAudio(buffer.getvalue(), "audio/wav", SpeechEngine.PIPER, self.voice)


class EdgeSynthesizer:
    """edge-tts (Microsoft, en ligne) ; `SpeechError` si le paquet manque ou en cas d'échec."""

    def __init__(self, voice: str) -> None:
        self.voice = voice

    def synthesize(self, text: str) -> SpeechAudio:
        if not edge_available():
            raise SpeechError("edge-tts n'est pas installé")
        with tempfile.TemporaryDirectory(prefix="chess_analyzer-tts-") as tmp:
            path = Path(tmp) / "commentaire.mp3"
            try:
                import edge_tts

                communicate = edge_tts.Communicate(
                    text, self.voice, connect_timeout=10, receive_timeout=EDGE_TIMEOUT_S
                )
                communicate.save_sync(str(path))
                data = path.read_bytes()
            # Réseau, service qui change, nom de voix refusé (ValueError)… : la liste n'est pas
            # fermée, et toute autre erreur privait de la lecture au lieu de passer à Piper.
            except Exception as exc:
                raise SpeechError(f"edge-tts : {exc or type(exc).__name__}") from exc
        if not data:
            raise SpeechError("edge-tts : aucun son reçu")
        return SpeechAudio(data, "audio/mpeg", SpeechEngine.EDGE, self.voice)


# (moteur, voix, callback de téléchargement) -> synthétiseur
SynthesizerFactory = Callable[[SpeechEngine, str, ProgressCallback | None], Synthesizer]


def default_factory(
    engine: SpeechEngine, voice: str, on_download: ProgressCallback | None
) -> Synthesizer:
    """Synthétiseur réel pour un moteur et une voix."""
    if engine is SpeechEngine.EDGE:
        return EdgeSynthesizer(voice)
    return PiperSynthesizer(voice, on_download)


class Speaker:
    """Lit un texte avec le moteur des paramètres ; repli edge-tts → Piper.

    Les synthétiseurs sont gardés (une voix Piper chargée reste en mémoire). Les
    paramètres peuvent changer en cours de session (`update`).
    """

    def __init__(
        self,
        settings: SpeechSettings,
        factory: SynthesizerFactory = default_factory,
        on_download: ProgressCallback | None = None,
        cache: AudioCache | None = None,
    ) -> None:
        self.settings = settings
        self._factory = factory
        self.on_download = on_download
        self.cache = cache
        self._synthesizers: dict[tuple[SpeechEngine, str], Synthesizer] = {}
        self._lock = threading.Lock()

    def update(self, settings: SpeechSettings) -> None:
        """Nouveaux paramètres (moteur, voix) pour les lectures suivantes."""
        self.settings = settings

    def _synthesizer(self, engine: SpeechEngine, voice: str) -> Synthesizer:
        with self._lock:
            key = (engine, voice)
            if key not in self._synthesizers:
                self._synthesizers[key] = self._factory(engine, voice, self._progress)
            return self._synthesizers[key]

    def forget_voice(self, voice: str) -> None:
        """Voix Piper supprimée : libère son modèle et son audio standard."""
        with self._lock:
            self._synthesizers.pop((SpeechEngine.PIPER, voice), None)
        if self.cache:
            self.cache.forget_voice(SpeechEngine.PIPER, voice)

    def _progress(self, received: int, total: int | None) -> None:
        if self.on_download:
            self.on_download(received, total)

    def speak(self, text: str, keep: bool = False, phrase: bool = False) -> SpeechAudio:
        """Audio du texte ; `SpeechError` si aucun moteur n'a pu le produire.

        Avec un cache : un texte déjà lu avec la même voix est relu depuis le disque ;
        `keep` le garde pour toujours (phrase générale fixe), `phrase` dans le dossier des
        phrases de coups (réutilisées d'une partie à l'autre), sinon avec les commentaires.
        """
        text = speakable(text).strip()
        if not text:
            raise SpeechError("Rien à lire")
        settings = self.settings
        engine, voice = _voice_of(settings)
        if self.cache and (cached := self.cache.get(engine, voice, text)):
            return cached
        note = None
        if engine is SpeechEngine.EDGE:
            try:
                audio = self._synthesizer(SpeechEngine.EDGE, voice).synthesize(text)
            except SpeechError as exc:
                note = f"Voix en ligne indisponible ({exc}) : voix locale utilisée"
            else:
                self._store(text, audio, keep, phrase)
                return audio
        if self.cache and (
            cached := self.cache.get(SpeechEngine.PIPER, settings.piper_voice, text)
        ):
            audio = cached
        else:
            try:
                audio = self._synthesizer(SpeechEngine.PIPER, settings.piper_voice).synthesize(text)
            except (VoiceError, SpeechError) as exc:
                raise SpeechError(f"Lecture impossible : {exc}") from exc
            self._store(text, audio, keep, phrase)
        if note:
            return SpeechAudio(audio.data, audio.mime_type, audio.engine, audio.voice, note)
        return audio

    def _store(self, text: str, audio: SpeechAudio, keep: bool, phrase: bool = False) -> None:
        if self.cache:
            try:
                self.cache.put(text, audio, keep, phrase)
            except OSError:
                pass  # disque plein ou en lecture seule : la lecture continue sans cache

    def prepare(
        self,
        texts: list[str],
        settings: SpeechSettings,
        should_stop: Callable[[], bool] = lambda: False,
        lock: AbstractContextManager[Any] | None = None,
    ) -> int:
        """Pré-génère l'audio des `texts` absents du cache (phrases standards, gardées).

        Seulement avec le moteur choisi, sans repli ; une voix Piper non installée n'est
        pas téléchargée pour ça (elle le sera à la première lecture). S'arrête à la
        première erreur (pas de réseau…). `lock` est pris pour chaque phrase, pour laisser
        passer une lecture demandée entre-temps. Renvoie le nombre d'audios générés.
        """
        if self.cache is None:
            return 0
        engine, voice = _voice_of(settings)
        if engine is SpeechEngine.PIPER and installed_voice(voice) is None:
            return 0
        spoken = [speakable(raw).strip() for raw in texts]
        self.cache.prune_standard(engine, voice, spoken)  # phrases modifiées depuis
        made = 0
        for raw in texts:
            if should_stop():
                break
            try:
                made += self.prepare_one(raw, settings, keep=True, lock=lock)
            except SpeechError:
                break
        return made

    def prepare_one(
        self,
        text: str,
        settings: SpeechSettings,
        keep: bool = False,
        phrase: bool = False,
        lock: AbstractContextManager[Any] | None = None,
    ) -> bool:
        """Met l'audio de `text` dans le cache disque s'il n'y est pas (`True` s'il a été généré).

        Seulement avec le moteur choisi : sans repli, sans télécharger de voix Piper (rien à
        faire dans ce cas). `SpeechError` si la synthèse échoue. `keep`, `phrase` : voir `speak`.
        """
        engine, voice = _voice_of(settings)
        text = speakable(text).strip()
        if self.cache is None or not text or self.cache.get(engine, voice, text):
            return False
        if engine is SpeechEngine.PIPER and installed_voice(voice) is None:
            return False
        with lock or nullcontext():
            try:
                audio = self._synthesizer(engine, voice).synthesize(text)
            except VoiceError as exc:
                raise SpeechError(str(exc)) from exc
        self._store(text, audio, keep, phrase)
        return True


def _voice_of(settings: SpeechSettings) -> tuple[SpeechEngine, str]:
    """Moteur et voix choisis dans les paramètres."""
    if settings.engine is SpeechEngine.EDGE:
        return SpeechEngine.EDGE, settings.edge_voice
    return SpeechEngine.PIPER, settings.piper_voice


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : synthétise un texte dans un fichier audio."""
    from chess_analyzer.config.settings import load_settings

    parser = argparse.ArgumentParser(description="Lit un texte avec la synthèse vocale.")
    parser.add_argument("text", help="texte à lire")
    parser.add_argument("--engine", type=SpeechEngine, choices=list(SpeechEngine), help="moteur")
    parser.add_argument("--voice", help="voix (selon le moteur)")
    parser.add_argument("--out", type=Path, help="fichier de sortie (.wav ou .mp3)")
    args = parser.parse_args(argv)

    settings = load_settings().speech
    engine = args.engine or settings.engine
    changes: dict[str, Any] = {"engine": engine}
    if args.voice:
        changes["edge_voice" if engine is SpeechEngine.EDGE else "piper_voice"] = args.voice

    def show_progress(received: int, total: int | None) -> None:
        if total:
            print(
                f"\r  voix : {received / 1e6:.0f} / {total / 1e6:.0f} Mo", end="", file=sys.stderr
            )

    speaker = Speaker(replace(settings, **changes), on_download=show_progress)
    print(f"Texte lu : {speakable(args.text)}", file=sys.stderr)
    try:
        audio = speaker.speak(args.text)
    except (SpeechError, VoiceError) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    extension = ".mp3" if audio.mime_type == "audio/mpeg" else ".wav"
    out = args.out or Path(tempfile.gettempdir()) / f"chess_analyzer-tts{extension}"
    out.write_bytes(audio.data)
    if audio.note:
        print(audio.note, file=sys.stderr)
    print(f"{audio.engine.label}, voix {audio.voice} : {out} ({len(audio.data) // 1024} Ko)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
