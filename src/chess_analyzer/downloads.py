"""Téléchargement de fichiers épinglés (Stockfish, voix Piper) avec vérification SHA-256.

Utilisé par `analysis/stockfish_install.py` et `speech/voices.py`. Les fichiers sont
écrits par morceaux (progression par callback) ; l'appelant télécharge dans un dossier
temporaire et ne met le résultat en place qu'après la vérification de l'empreinte.
"""

import hashlib
from collections.abc import Callable
from pathlib import Path

import httpx

from chess_analyzer.sources.base import DEFAULT_USER_AGENT

# (octets reçus, taille totale ou None si inconnue)
ProgressCallback = Callable[[int, int | None], None]

CHUNK_SIZE = 1 << 16
TIMEOUT_S = 60.0


class DownloadError(Exception):
    """Téléchargement impossible ou fichier dont l'empreinte ne correspond pas."""


def download_file(
    url: str, dest: Path, on_progress: ProgressCallback | None = None, what: str = "du fichier"
) -> None:
    """Télécharge `url` dans `dest` (suit les redirections) ; `DownloadError` en cas d'échec.

    `what` complète le message d'erreur : « Téléchargement de Stockfish impossible : … ».
    """
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    try:
        with httpx.stream(
            "GET", url, headers=headers, follow_redirects=True, timeout=TIMEOUT_S
        ) as response:
            if response.is_error:
                raise DownloadError(
                    f"Téléchargement {what} impossible : HTTP {response.status_code}"
                )
            length = response.headers.get("Content-Length")
            total = int(length) if length else None
            received = 0
            with dest.open("wb") as f:
                for chunk in response.iter_bytes(CHUNK_SIZE):
                    f.write(chunk)
                    received += len(chunk)
                    if on_progress:
                        on_progress(received, total)
    except httpx.HTTPError as exc:
        raise DownloadError(f"Téléchargement {what} impossible : {exc}") from exc


def sha256_of(path: Path) -> str:
    """Empreinte SHA-256 (hexadécimale) d'un fichier."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_sha256(path: Path, expected: str) -> None:
    """`DownloadError` si l'empreinte du fichier n'est pas celle attendue."""
    if sha256_of(path) != expected:
        raise DownloadError(
            "L'empreinte du fichier téléchargé ne correspond pas : fichier corrompu "
            "ou modifié. Installation annulée."
        )
