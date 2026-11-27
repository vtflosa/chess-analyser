"""Cache disque des audios : un texte n'est synthétisé qu'une fois par moteur et voix.

Dossier `$XDG_DATA_HOME/chess_analyzer/speech/` (`~/.local/share/…` sous Linux Mint) :

- `standard/` : phrases des commentaires standards (`coach/standard.py`, 26 par voix),
  pré-générées au démarrage et **jamais effacées** (≈ 1 Mo par voix edge-tts) ;
- `comments/` : les autres audios (commentaires du coach), gardés pour les réécouter
  sans refaire la synthèse ; au-delà de `MAX_COMMENT_BYTES`, les moins récemment lus
  sont effacés.

Fichier : `<moteur>-<SHA-256 de « moteur|voix|texte »>.wav|.mp3` (le texte est celui
réellement lu, après `speakable`). Écriture dans un fichier temporaire puis renommage :
un fichier présent est toujours complet.
"""

import hashlib
import os
import tempfile
import threading
from pathlib import Path

from chess_analyzer.models import SpeechAudio, SpeechEngine

MAX_COMMENT_BYTES = 100 * 1024 * 1024
STANDARD_DIR = "standard"
COMMENTS_DIR = "comments"
_EXTENSIONS = {"audio/wav": ".wav", "audio/mpeg": ".mp3"}
_MIME_TYPES = {ext: mime for mime, ext in _EXTENSIONS.items()}


def default_cache_dir() -> Path:
    """Dossier du cache : `$XDG_DATA_HOME/chess_analyzer/speech`."""
    data_home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data_home) / "chess_analyzer" / "speech"


class AudioCache:
    """Audios déjà synthétisés, sur disque (partagé entre les threads de l'API)."""

    def __init__(self, root: Path | None = None, max_bytes: int = MAX_COMMENT_BYTES) -> None:
        self.root = root or default_cache_dir()
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    @staticmethod
    def _name(engine: SpeechEngine, voice: str, text: str) -> str:
        digest = hashlib.sha256(f"{engine}|{voice}|{text}".encode()).hexdigest()
        return f"{engine}-{digest}"

    def get(self, engine: SpeechEngine, voice: str, text: str) -> SpeechAudio | None:
        """Audio déjà synthétisé de `text`, ou `None`."""
        name = self._name(engine, voice, text)
        for folder in (STANDARD_DIR, COMMENTS_DIR):
            for ext, mime in _MIME_TYPES.items():
                path = self.root / folder / f"{name}{ext}"
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                if folder == COMMENTS_DIR:
                    path.touch()  # récemment lu : effacé en dernier
                return SpeechAudio(data, mime, engine, voice)
        return None

    def put(self, text: str, audio: SpeechAudio, keep: bool = False) -> None:
        """Garde l'audio de `text` ; `keep` : phrase standard, jamais effacée."""
        ext = _EXTENSIONS.get(audio.mime_type)
        if ext is None:
            return
        folder = self.root / (STANDARD_DIR if keep else COMMENTS_DIR)
        with self._lock:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{self._name(audio.engine, audio.voice, text)}{ext}"
            fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(audio.data)
                os.replace(tmp, target)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            if not keep:
                self._prune(folder)

    def _prune(self, folder: Path) -> None:
        files = sorted(
            (p for p in folder.iterdir() if p.suffix in _MIME_TYPES),
            key=lambda p: p.stat().st_mtime,
        )
        total = sum(p.stat().st_size for p in files)
        for path in files:  # les moins récemment lus d'abord
            if total <= self.max_bytes:
                break
            total -= path.stat().st_size
            path.unlink(missing_ok=True)

    def size(self) -> int:
        """Taille totale du cache, en octets."""
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.suffix in _MIME_TYPES)
