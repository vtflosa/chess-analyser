"""Synthétise un « poc » de secours pour `ui/web/sound/move.wav` (son joué à chaque coup).

Le fichier livré est aujourd'hui un **son fait par Florian** (pièces posées sur un échiquier,
0,11 s) : lancer ce script le **remplace** par le son synthétisé ci-dessous.

Son synthétisé ici (pas de fichier tiers ni de licence à suivre) : un choc bref de bois, soit
une sinusoïde dont la hauteur descend vite (620 → 330 Hz), un peu de bruit à l'attaque, et une
décroissance exponentielle sur ≈ 70 ms. WAV mono 16 bits, 22 050 Hz, ≈ 4 Ko.

    python tools/make_move_sound.py
"""

import io
import math
import random
import struct
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "src" / "chess_analyzer" / "ui" / "web" / "sound" / "move.wav"

RATE = 22050
DURATION_S = 0.09
START_HZ, END_HZ = 620.0, 330.0
DECAY_S = 0.018  # constante de temps de l'enveloppe
ATTACK_S = 0.002
NOISE_S = 0.004  # bruit du contact, au tout début
PEAK = 0.9


def move_sound() -> bytes:
    """Octets du fichier WAV (déterministes : graine fixe pour le bruit)."""
    rng = random.Random(64)
    samples: list[int] = []
    phase = 0.0
    for i in range(int(RATE * DURATION_S)):
        t = i / RATE
        freq = END_HZ + (START_HZ - END_HZ) * math.exp(-t / 0.012)
        phase += 2 * math.pi * freq / RATE
        envelope = min(1.0, t / ATTACK_S) * math.exp(-t / DECAY_S)
        value = 0.85 * math.sin(phase) + 0.15 * math.sin(2 * phase)
        if t < NOISE_S:
            value += (rng.random() * 2 - 1) * 0.5 * (1 - t / NOISE_S)
        samples.append(round(max(-1.0, min(1.0, value * envelope * PEAK)) * 32767))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buffer.getvalue()


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(move_sound())
    print(f"{OUT.relative_to(ROOT)} : {OUT.stat().st_size} octets")


if __name__ == "__main__":
    main()
