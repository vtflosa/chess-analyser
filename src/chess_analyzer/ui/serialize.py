"""Conversion des dataclasses de `models.py` en dictionnaires JSON pour le JavaScript.

Conventions : clés en snake_case, dates en texte ISO 8601 (UTC), enums par leur valeur.
"""

from datetime import datetime
from typing import Any

from chess_analyzer.models import GameMeta, SyncReport, SyncState


def _date(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def meta_to_dict(meta: GameMeta) -> dict[str, Any]:
    """Métadonnées d'une partie."""
    return {
        "site": str(meta.site),
        "game_id": meta.game_id,
        "date": _date(meta.date),
        "white": meta.white,
        "black": meta.black,
        "white_elo": meta.white_elo,
        "black_elo": meta.black_elo,
        "time_control": meta.time_control,
        "result": str(meta.result),
        "eco": meta.eco,
        "opening": meta.opening,
    }


def sync_state_to_dict(state: SyncState, game_count: int) -> dict[str, Any]:
    """Compte synchronisé, avec son nombre de parties en base."""
    return {
        "site": str(state.site),
        "username": state.username,
        "last_game_date": _date(state.last_game_date),
        "synced_at": _date(state.synced_at),
        "game_count": game_count,
    }


def sync_report_to_dict(report: SyncReport) -> dict[str, Any]:
    """Bilan (ou progression) de la synchronisation d'un compte."""
    return {
        "site": str(report.site),
        "username": report.username,
        "fetched": report.fetched,
        "added": report.added,
        "completed": report.completed,
        "error": report.error,
    }
