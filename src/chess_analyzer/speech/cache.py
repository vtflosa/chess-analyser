"""Cache disque des audios : un texte n'est synthétisé qu'une fois par moteur et voix.

Dossier `$XDG_DATA_HOME/chess_analyzer/speech/` (`~/.local/share/…` sous Linux Mint) :

- `standard/<moteur>-<voix>/` : phrases générales fixes des commentaires standards (`coach/ideas.py`,
  26 par voix), pré-générées au démarrage et gardées (≈ 1 Mo par voix edge-tts) ; une
  phrase qui n'existe plus (texte modifié) est effacée par `prune_standard` ;
- `phrases/` : les phrases propres à un coup (`coach/ideas.py`, « Ce coup permet à ton fou
  d'entrer en jeu. »), préparées à l'ouverture d'une partie et réutilisées d'une partie à
  l'autre (elles se répètent) ; au-delà de `MAX_PHRASE_BYTES`, les moins récemment lues sont
  effacées ;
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

# Au plus ≈ 500 Mo de disque pour les audios (choix de Florian, 30/11/2026), surtout pour les
# phrases des coups, réutilisées d'une partie à l'autre ; les phrases fixes (`standard/`)
# font ≈ 1 Mo par voix.
MAX_PHRASE_BYTES = 300 * 1024 * 1024
MAX_COMMENT_BYTES = 180 * 1024 * 1024
STANDARD_DIR = "standard"
PHRASES_DIR = "phrases"
COMMENTS_DIR = "comments"
_PRUNED = (PHRASES_DIR, COMMENTS_DIR)  # dossiers élagués par la taille
_EXTENSIONS = {"audio/wav": ".wav", "audio/mpeg": ".mp3"}
_MIME_TYPES = {ext: mime for mime, ext in _EXTENSIONS.items()}


def default_cache_dir() -> Path:
    """Dossier du cache : `$XDG_DATA_HOME/chess_analyzer/speech`."""
    data_home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data_home) / "chess_analyzer" / "speech"


class AudioCache:
    """Audios déjà synthétisés, sur disque (partagé entre les threads de l'API)."""

    def __init__(
        self,
        root: Path | None = None,
        max_bytes: int = MAX_COMMENT_BYTES,
        max_phrase_bytes: int = MAX_PHRASE_BYTES,
    ) -> None:
        self.root = root or default_cache_dir()
        self.max_bytes = max_bytes
        self.max_phrase_bytes = max_phrase_bytes
        self._lock = threading.Lock()

    @staticmethod
    def _name(engine: SpeechEngine, voice: str, text: str) -> str:
        digest = hashlib.sha256(f"{engine}|{voice}|{text}".encode()).hexdigest()
        return f"{engine}-{digest}"

    def _standard_dir(self, engine: SpeechEngine, voice: str) -> Path:
        return self.root / STANDARD_DIR / f"{engine}-{voice}"

    def get(self, engine: SpeechEngine, voice: str, text: str) -> SpeechAudio | None:
        """Audio déjà synthétisé de `text`, ou `None`."""
        name = self._name(engine, voice, text)
        folders = (
            self._standard_dir(engine, voice),
            self.root / PHRASES_DIR,
            self.root / COMMENTS_DIR,
        )
        for folder in folders:
            for ext, mime in _MIME_TYPES.items():
                path = folder / f"{name}{ext}"
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                if folder.name in _PRUNED:
                    path.touch()  # récemment lu : effacé en dernier
                return SpeechAudio(data, mime, engine, voice)
        return None

    def prune_standard(self, engine: SpeechEngine, voice: str, texts: list[str]) -> int:
        """Efface les phrases standards de cette voix qui ne sont plus dans `texts`.

        Renvoie le nombre de fichiers effacés (textes modifiés, ancienne disposition).
        """
        keep = {self._name(engine, voice, text) for text in texts}
        removed = 0
        folders = [self._standard_dir(engine, voice), self.root / STANDARD_DIR]
        for folder in folders:
            if not folder.is_dir():
                continue
            for path in folder.iterdir():
                # seulement des audios (pas un « .part » en cours d'écriture)
                if path.suffix in _MIME_TYPES and path.stem not in keep:
                    path.unlink(missing_ok=True)  # dossier racine : ancienne disposition
                    removed += 1
        return removed

    def put(self, text: str, audio: SpeechAudio, keep: bool = False, phrase: bool = False) -> None:
        """Garde l'audio de `text` ; `keep` : phrase standard (jamais élaguée par la taille) ;
        `phrase` : phrase propre à un coup (dossier `phrases/`, élagué à part)."""
        ext = _EXTENSIONS.get(audio.mime_type)
        if ext is None:
            return
        if keep:
            folder = self._standard_dir(audio.engine, audio.voice)
        else:
            folder = self.root / (PHRASES_DIR if phrase else COMMENTS_DIR)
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
                self._prune(folder, self.max_phrase_bytes if phrase else self.max_bytes)

    def _prune(self, folder: Path, limit: int) -> None:
        files = sorted(
            (p for p in folder.iterdir() if p.suffix in _MIME_TYPES),
            key=lambda p: p.stat().st_mtime,
        )
        total = sum(p.stat().st_size for p in files)
        for path in files:  # les moins récemment lus d'abord
            if total <= limit:
                break
            total -= path.stat().st_size
            path.unlink(missing_ok=True)

    def size(self) -> int:
        """Taille totale du cache, en octets."""
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.suffix in _MIME_TYPES)
