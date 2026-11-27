"""Conversion des dataclasses de `models.py` en dictionnaires JSON pour le JavaScript.

Conventions : clés en snake_case, dates en texte ISO 8601 (UTC), enums par leur valeur.
"""

from datetime import datetime
from typing import Any

from chess_analyzer.models import (
    GameMeta,
    MissKind,
    ModelCheck,
    MoveCategory,
    Player,
    ReportSummary,
    SideReport,
    Site,
    SyncReport,
    SyncState,
)
from chess_analyzer.translate import opening_fr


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
        "opening": opening_fr(meta.opening),  # la base garde le nom anglais du site
    }


def account_to_dict(
    site: Site, username: str, state: SyncState | None, game_count: int
) -> dict[str, Any]:
    """Compte d'un joueur sur un site : état de synchronisation (`None` si jamais fait)."""
    return {
        "site": str(site),
        "username": username,
        "last_game_date": _date(state.last_game_date) if state else None,
        "synced_at": _date(state.synced_at) if state else None,
        "game_count": game_count,
    }


def player_to_dict(
    player: Player, accounts: list[dict[str, Any]], game_count: int
) -> dict[str, Any]:
    """Joueur : ses pseudos, ses comptes (`account_to_dict`) et son nombre de parties."""
    return {
        "player_id": player.player_id,
        "lichess": player.lichess,
        "chesscom": player.chesscom,
        "accounts": accounts,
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


def check_to_dict(check: ModelCheck) -> dict[str, Any]:
    """Test d'un modèle du coach (⚙ Paramètres)."""
    return {
        "provider": check.provider,
        "model": check.model,
        "ok": check.ok,
        "kind": check.kind,
        "reason": check.reason,
        "detail": check.detail,
        "duration_s": check.duration_s,
    }


def side_to_dict(side: SideReport) -> dict[str, Any]:
    """Bilan d'un camp : précision, ACPL, compteurs par catégorie et occasions manquées.

    Toutes les catégories et marques sont présentes (0 si aucune), dans l'ordre d'affichage.
    """
    return {
        "accuracy": side.accuracy,
        "acpl": side.acpl,
        "counts": {str(c): side.count(c) for c in MoveCategory},
        "missed": {str(k): side.count_missed(k) for k in MissKind},
    }


def summary_to_dict(summary: ReportSummary) -> dict[str, Any]:
    """Résumé d'analyse gardé en base."""
    return {
        "engine": summary.engine_name,
        "depth": summary.depth,
        "white": side_to_dict(summary.white),
        "black": side_to_dict(summary.black),
        "analysed_at": _date(summary.analysed_at),
    }
