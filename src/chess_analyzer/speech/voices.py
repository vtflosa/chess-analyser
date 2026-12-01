"""Voix Piper françaises : version **épinglée**, téléchargée à la demande et vérifiée.

Comme pour Stockfish, on ne prend pas « la dernière » : les fichiers sont lus sur un
**commit fixe** du dépôt Hugging Face `rhasspy/piper-voices`, avec une empreinte SHA-256
par fichier (modèle `.onnx` et configuration `.onnx.json`). Ils sont installés dans
`voices_dir()/<nom>/`, soit `~/.local/share/chess_analyzer/voices/` sous Linux Mint.

Test manuel :

    python -m chess_analyzer.speech.voices [--voice fr_FR-tom-medium] [--force] [--list]
"""

import argparse
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from chess_analyzer.downloads import (
    STAGING_PREFIX,
    DownloadError,
    ProgressCallback,
    check_sha256,
    download_file,
)

# Commit du dépôt rhasspy/piper-voices (API Hugging Face, champ `sha`), vérifié le 2026-11-24.
VOICES_COMMIT = "e5349433ed883a32f893a434dc43a6c66b95ef7c"
DOWNLOAD_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/{commit}/{path}"


@dataclass(frozen=True, slots=True)
class VoiceFile:
    """Un fichier d'une voix : chemin dans le dépôt, taille et empreinte épinglées."""

    path: str
    size: int
    sha256: str

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass(frozen=True, slots=True)
class PiperVoiceInfo:
    """Voix Piper : nom (`fr_FR-siwis-medium`), libellé français et fichiers."""

    name: str
    label: str
    files: tuple[VoiceFile, ...]

    @property
    def size(self) -> int:
        """Taille totale à télécharger (octets)."""
        return sum(f.size for f in self.files)

    @property
    def model_file(self) -> str:
        """Nom du fichier `.onnx` (le `.onnx.json` doit être à côté)."""
        return f"{self.name}.onnx"


def _voice(name: str, label: str, onnx: tuple[int, str], config: tuple[int, str]) -> PiperVoiceInfo:
    lang, speaker, quality = name.split("-")
    folder = f"{lang.split('_')[0]}/{lang}/{speaker}/{quality}"
    return PiperVoiceInfo(
        name,
        label,
        (
            VoiceFile(f"{folder}/{name}.onnx", *onnx),
            VoiceFile(f"{folder}/{name}.onnx.json", *config),
        ),
    )


PIPER_VOICES: dict[str, PiperVoiceInfo] = {
    v.name: v
    for v in (
        _voice(
            "fr_FR-siwis-medium",
            "Siwis (femme)",
            (63_221_984, "b1d946fd68d0347155fa59bce0a018924abbef3c1561181db45ca463d83963ef"),
            (6_369, "3b3efdbcdcae930c40d8255527170ec5c87bf05e510b67f53d75fd028df40f43"),
        ),
        _voice(
            "fr_FR-tom-medium",
            "Tom (homme)",
            (63_511_038, "bf65074ccdeeeeaa832e75edb1c0a513c01c9a972bdf085ff8a6e71ea234fd41"),
            (4_959, "2f7f885ad5a0aad802e3cc24e4f57239febdcb142b4876de5d238094674361cc"),
        ),
    )
}


class VoiceError(Exception):
    """Voix inconnue ou installation impossible (réseau, empreinte…)."""


def voice_info(name: str) -> PiperVoiceInfo:
    """Description d'une voix connue ; `VoiceError` sinon."""
    try:
        return PIPER_VOICES[name]
    except KeyError:
        known = ", ".join(PIPER_VOICES)
        raise VoiceError(f"Voix Piper inconnue : {name} (voix disponibles : {known})") from None


def voices_dir() -> Path:
    """Dossier des voix : `$XDG_DATA_HOME/chess_analyzer/voices`."""
    data_home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data_home) / "chess_analyzer" / "voices"


def installed_voice(name: str) -> Path | None:
    """Chemin du modèle `.onnx` si la voix est installée (fichiers complets), sinon `None`."""
    info = voice_info(name)
    folder = voices_dir() / name
    if all((folder / f.name).is_file() for f in info.files):
        return folder / info.model_file
    return None


def install_voice(
    name: str, force: bool = False, on_progress: ProgressCallback | None = None
) -> Path:
    """Télécharge, vérifie et installe une voix ; renvoie le chemin du modèle `.onnx`.

    Ne fait rien si elle est déjà installée (sauf `force=True`). La progression couvre
    l'ensemble des fichiers. En cas d'échec, rien n'est installé.
    """
    info = voice_info(name)
    existing = installed_voice(name)
    if existing is not None and not force:
        return existing

    root = voices_dir()
    root.mkdir(parents=True, exist_ok=True)
    total = info.size
    done = 0

    def progress(received: int, _file_total: int | None) -> None:
        if on_progress:
            on_progress(done + received, total)

    with tempfile.TemporaryDirectory(dir=root, prefix=STAGING_PREFIX) as tmp:
        staging = Path(tmp) / name
        staging.mkdir()
        for f in info.files:
            dest = staging / f.name
            url = DOWNLOAD_URL.format(commit=VOICES_COMMIT, path=f.path)
            try:
                download_file(url, dest, progress, what="de la voix")
                check_sha256(dest, f.sha256)
            except DownloadError as exc:
                raise VoiceError(str(exc)) from exc
            done += f.size

        target = root / name
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
    return target / info.model_file


def remove_voice(name: str) -> bool:
    """Supprime une voix installée (elle pourra être retéléchargée) ; `False` si absente.

    Le dossier est d'abord renommé : une lecture en cours ne voit jamais une voix à moitié
    effacée, et un effacement interrompu est terminé au démarrage (`remove_stale_staging`).
    """
    voice_info(name)  # VoiceError si la voix est inconnue
    folder = voices_dir() / name
    if not folder.is_dir():
        return False
    trash = Path(tempfile.mkdtemp(dir=voices_dir(), prefix=STAGING_PREFIX))
    folder.rename(trash / name)
    shutil.rmtree(trash, ignore_errors=True)
    return True


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : installe une voix Piper (siwis par défaut)."""
    parser = argparse.ArgumentParser(description="Installe une voix Piper française (vérifiée).")
    parser.add_argument("--voice", default="fr_FR-siwis-medium", help="nom de la voix")
    parser.add_argument("--force", action="store_true", help="réinstaller même si présente")
    parser.add_argument("--list", action="store_true", help="liste les voix et leur état")
    args = parser.parse_args(argv)

    if args.list:
        for info in PIPER_VOICES.values():
            state = "installée" if installed_voice(info.name) else f"{info.size / 1e6:.0f} Mo"
            print(f"{info.name:<22} {info.label:<16} {state}")
        return 0

    last_step = -1

    def show_progress(received: int, total: int | None) -> None:
        nonlocal last_step
        if total:
            step = received * 10 // total
            if step != last_step:
                print(
                    f"  {step * 10} % ({received / 1e6:.0f} / {total / 1e6:.0f} Mo)",
                    file=sys.stderr,
                )
                last_step = step

    try:
        existing = installed_voice(args.voice)
        if existing and not args.force:
            print(f"Voix {args.voice} déjà installée : {existing}")
            return 0
        print(f"Téléchargement de la voix {args.voice}…", file=sys.stderr)
        path = install_voice(args.voice, force=args.force, on_progress=show_progress)
    except VoiceError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(f"Voix {args.voice} installée : {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
