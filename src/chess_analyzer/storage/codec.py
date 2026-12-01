"""Analyses de positions ↔ octets compacts, pour les garder dans la base.

Format (JSON compressé par zlib) : `{"e": moteur, "p": [[fen, profondeur, lignes], …]}`, une
ligne étant `[cp, mat, profondeur, "e2e4 e7e5 …"]` dans l'ordre (la première est la meilleure).
Mesuré : ≈ 4 Ko par partie (66 demi-coups, 2 lignes), contre 73 Ko en JSON brut.

Le format ne change pas sans changer `game_analyzer.ANALYSIS_FORMAT` (parties) : une analyse
gardée sous un autre format est refaite. Des octets illisibles lèvent `ValueError`.
"""

import json
import zlib
from collections.abc import Sequence
from typing import Any

from chess_analyzer.models import EngineLine, PositionAnalysis, Score


def _line(line: EngineLine) -> list[Any]:
    return [line.score.cp, line.score.mate, line.depth, " ".join(line.pv)]


def encode_positions(positions: Sequence[PositionAnalysis]) -> bytes:
    """Analyses (une même partie ou une seule position) en octets compressés."""
    data = {
        "e": positions[0].engine_name if positions else "",
        "p": [[p.fen, p.depth, [_line(line) for line in p.lines]] for p in positions],
    }
    return zlib.compress(json.dumps(data, separators=(",", ":")).encode(), 9)


def decode_positions(blob: bytes) -> tuple[PositionAnalysis, ...]:
    """Inverse d'`encode_positions` ; `ValueError` si les octets sont illisibles."""
    try:
        data = json.loads(zlib.decompress(blob))
        engine = data["e"]
        return tuple(
            PositionAnalysis(
                fen,
                depth,
                engine,
                tuple(
                    EngineLine(rank, Score(cp=cp, mate=mate), tuple(pv.split()), line_depth)
                    for rank, (cp, mate, line_depth, pv) in enumerate(lines, start=1)
                ),
            )
            for fen, depth, lines in data["p"]
        )
    except (zlib.error, KeyError, TypeError, AttributeError, UnicodeDecodeError) as exc:
        raise ValueError(f"Analyse gardée illisible : {exc}") from exc
