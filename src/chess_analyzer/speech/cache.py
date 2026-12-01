"""Cache disque des audios : un texte n'est synthétisé qu'une fois par moteur et voix.

Dossier `$XDG_DATA_HOME/chess_analyzer/speech/` (`~/.local/share/…` sous Linux Mint) :

- `standard/<moteur>-<voix>/` : phrases générales fixes des commentaires standards (`coach/ideas.py`,
  26 par voix), pré-générées au démarrage et gardées (≈ 1 Mo par voix edge-tts) ; une
  phrase qui n'existe plus (texte modifié) est effacée par `prune_standard` ;
- `phrases/` : les phrases propres à un coup (`coach/ideas.py`, « Ce coup permet à ton fou
  d'entrer en jeu. »), préparées à l'ouverture d'une partie et réutilisées d'une partie à
  l'autre (elles se répètent) ; au-delà de leur part du cache disque, les moins récemment lues
  sont effacées ;
- `comments/` : les autres audios (commentaires du coach), gardés pour les réécouter
  sans refaire la synthèse ; au-delà de leur part, les moins récemment lus sont effacés.

Les deux parts viennent de `cache_budget.py` et se règlent dans ⚙ Paramètres (`set_limits`).

Fichier : `<moteur>-<SHA-256 de « moteur|voix|texte »>.wav|.mp3` (le texte est celui
réellement lu, après `speakable`). Écriture dans un fichier temporaire puis renommage :
un fichier présent est toujours complet.
"""

import hashlib
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from chess_analyzer.cache_budget import CacheBudget
from chess_analyzer.models import SpeechAudio, SpeechEngine

STANDARD_DIR = "standard"
PHRASES_DIR = "phrases"
COMMENTS_DIR = "comments"
_PRUNED = (PHRASES_DIR, COMMENTS_DIR)  # dossiers élagués par la taille
_EXTENSIONS = {"audio/wav": ".wav", "audio/mpeg": ".mp3"}
# Élagage un peu sous la limite : le dossier n'est pas relu à chaque nouvel audio.
_PRUNE_TARGET = 0.95
# Fichier temporaire abandonné (application fermée brutalement) au-delà de cet âge.
PARTIAL_MAX_AGE_S = 3600.0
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
        max_bytes: int | None = None,
        max_phrase_bytes: int | None = None,
    ) -> None:
        """`max_bytes` : commentaires, `max_phrase_bytes` : phrases (parts par défaut sinon)."""
        budget = CacheBudget()
        self.root = root or default_cache_dir()
        self.max_bytes = budget.comments_bytes if max_bytes is None else max_bytes
        self.max_phrase_bytes = (
            budget.phrases_bytes if max_phrase_bytes is None else max_phrase_bytes
        )
        self._lock = threading.Lock()
        # Taille connue de chaque dossier élagué (relue sur le disque au premier besoin).
        self._totals: dict[str, int] = {}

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
                if not data:  # fichier abîmé : l'audio sera refait
                    path.unlink(missing_ok=True)
                    continue
                if folder.name in _PRUNED:
                    try:
                        os.utime(path)  # récemment lu : effacé en dernier
                    except OSError:
                        pass  # élagué entre-temps ; `touch` aurait recréé un fichier vide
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
            known = None if keep else self._total(folder)
            replaced = _size(target)
            fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(audio.data)
                os.replace(tmp, target)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            if known is not None:
                self._totals[folder.name] = known + len(audio.data) - replaced
                if self._totals[folder.name] > self._limit(folder):
                    self._prune(folder, target)

    def _limit(self, folder: Path) -> int:
        return self.max_phrase_bytes if folder.name == PHRASES_DIR else self.max_bytes

    def _total(self, folder: Path) -> int:
        """Taille du dossier (sous `_lock`), lue sur le disque une seule fois."""
        if folder.name not in self._totals:
            self._totals[folder.name] = _folder_size(folder)
        return self._totals[folder.name]

    def _prune(self, folder: Path, newest: Path | None = None) -> int:
        """Ramène le dossier sous sa limite, les moins récemment lus d'abord (sous `_lock`) ;
        `newest`, qui vient d'être écrit, part en dernier. Renvoie le nombre d'effacés."""
        limit = self._limit(folder)
        files = []
        for path in folder.iterdir() if folder.is_dir() else ():
            if path.suffix in _MIME_TYPES:
                try:
                    stat = path.stat()
                except OSError:
                    continue  # effacé entre-temps
                files.append((path == newest, stat.st_mtime, stat.st_size, path))
        total = sum(size for _, _, size, _ in files)
        removed = 0
        if total > limit:
            for _, _, size, path in sorted(files, key=lambda f: f[:2]):
                if total <= limit * _PRUNE_TARGET:
                    break
                path.unlink(missing_ok=True)
                total -= size
                removed += 1
        self._totals[folder.name] = total
        return removed

    def set_limits(self, phrases: int, comments: int) -> None:
        """Nouvelles parts (octets) ; `prune_all` les applique tout de suite."""
        with self._lock:
            self.max_phrase_bytes, self.max_bytes = phrases, comments

    def prune_all(self) -> int:
        """Ramène phrases et commentaires sous leurs limites ; renvoie le nombre d'effacés."""
        with self._lock:
            return sum(self._prune(self.root / name) for name in _PRUNED)

    def clear(self) -> None:
        """Efface phrases et commentaires (l'audio standard reste)."""
        with self._lock:
            for name in _PRUNED:
                for path in (self.root / name).glob("*"):
                    if path.suffix in _MIME_TYPES:  # pas un « .part » en cours d'écriture
                        path.unlink(missing_ok=True)
                self._totals.pop(name, None)

    def forget_voice(self, engine: SpeechEngine, voice: str) -> None:
        """Efface l'audio standard d'une voix supprimée."""
        with self._lock:
            shutil.rmtree(self._standard_dir(engine, voice), ignore_errors=True)

    def clean_partials(self, max_age_s: float = PARTIAL_MAX_AGE_S) -> int:
        """Efface les fichiers temporaires abandonnés ; renvoie leur nombre."""
        removed = 0
        limit = time.time() - max_age_s
        for path in self.root.rglob("*.part"):
            try:
                if path.stat().st_mtime < limit:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed

    def sizes(self) -> dict[str, int]:
        """Octets sur disque de `comments`, `phrases` et `standard`."""
        return {
            name: _folder_size(self.root / name)
            for name in (COMMENTS_DIR, PHRASES_DIR, STANDARD_DIR)
        }


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _folder_size(folder: Path) -> int:
    return sum(_size(p) for p in folder.rglob("*") if p.suffix in _MIME_TYPES)
