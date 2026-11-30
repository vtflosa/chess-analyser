"""Conversion des dataclasses de `models.py` en dictionnaires JSON pour le JavaScript.

Conventions : clés en snake_case, dates en texte ISO 8601 (UTC), enums par leur valeur.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from chess_analyzer.analysis.game_rating import game_rating
from chess_analyzer.config.secrets import provider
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


def coach_status_to_dict(
    active: tuple[str, str] | None,
    preferred: tuple[str, str] | None,
    reason: str | None,
    source: str,
) -> dict[str, Any]:
    """Modèle du coach en service (barre d'état) : `active` et `preferred` = (fournisseur,
    modèle). `state` : `ok` (le privilégié répond), `fallback` (un modèle de repli répond),
    `none` (aucun). `reason` : pourquoi le privilégié n'a pas répondu. `source` : `test`
    (test des clés) ou `comment` (dernier commentaire)."""

    def model(item: tuple[str, str] | None) -> dict[str, str] | None:
        if item is None:
            return None
        return {"provider": item[0], "label": _provider_label(item[0]), "model": item[1]}

    if active is None:
        state = "none"
    elif active == preferred:
        state = "ok"
    else:
        state = "fallback"
    return {
        "state": state,
        "active": model(active),
        "preferred": model(preferred),
        "reason": None if state == "ok" else reason,
        "source": source,
        "at": datetime.now(UTC).isoformat(),
    }


# Alerte de la barre d'état après le test des clés (choix de Florian, 30/11/2026) : seulement
# si le moteur principal ou le 1er moteur de repli ne répond pas. Les modèles plus loin dans
# la chaîne peuvent être en panne sans alerte (ex. quota dépassé pour gemini-flash alors que
# gemini-flash-lite répond).
ALERT_ENGINES = 2
ENGINE_ROLES = ("principal", "1er repli")


def _provider_label(provider_id: str) -> str:
    try:
        return provider(provider_id).label
    except ValueError:
        return provider_id


def chain_alerts(checks: Sequence[ModelCheck]) -> list[str]:
    """Pannes à signaler en rouge, d'après le test des clés (`checks` dans l'ordre d'essai).

    Un moteur = un fournisseur, qui fonctionne si l'un de ses modèles répond (comme dans
    ⚙ Paramètres) ; un maillon sans clé ou non installé est un choix, pas une panne : il ne
    compte pas. Seuls les `ALERT_ENGINES` premiers moteurs sont signalés, avec la raison de
    leur premier modèle : « Claude Code (abonnement), principal : connexion à refaire ».
    """
    engines: dict[str, list[ModelCheck]] = {}
    for check in checks:
        if check.kind != "no_key":
            engines.setdefault(check.provider, []).append(check)
    alerts = []
    for role, (provider_id, tried) in zip(ENGINE_ROLES, engines.items(), strict=False):
        if not any(c.ok for c in tried):
            alerts.append(f"{_provider_label(provider_id)}, {role} : {tried[0].reason}")
    return alerts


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


def side_to_dict(side: SideReport, elo: int | None = None) -> dict[str, Any]:
    """Bilan d'un camp : précision, ACPL, compteurs par catégorie, détail des « Manqué » et
    classement de la partie (`game_rating`, d'après l'Elo `elo` ; `None` sans Elo).

    Toutes les catégories et marques sont présentes (0 si aucune), dans l'ordre d'affichage.
    """
    return {
        "accuracy": side.accuracy,
        "acpl": side.acpl,
        "counts": {str(c): side.count(c) for c in MoveCategory},
        "missed": {str(k): side.count_missed(k) for k in MissKind},
        "game_rating": side_rating(side, elo),
    }


def side_rating(side: SideReport, elo: int | None) -> int | None:
    """Classement de la partie d'un camp ; le nombre de coups est la somme des compteurs."""
    return game_rating(side.accuracy, elo, sum(side.counts.values()))


def summary_to_dict(summary: ReportSummary, meta: GameMeta | None = None) -> dict[str, Any]:
    """Résumé d'analyse gardé en base ; avec `meta`, le classement de la partie de chaque camp."""
    return {
        "engine": summary.engine_name,
        "depth": summary.depth,
        "white": side_to_dict(summary.white, meta.white_elo if meta else None),
        "black": side_to_dict(summary.black, meta.black_elo if meta else None),
        "analysed_at": _date(summary.analysed_at),
    }
