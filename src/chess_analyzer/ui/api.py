"""API appelée depuis le JavaScript (`pywebview.api.<méthode>()`).

Chaque appel s'exécute dans son propre thread (pywebview) : on ouvre donc une
`GameDatabase` par appel. Une seule synchronisation à la fois ; sa progression est
publiée via `publish("sync", …)`, branché sur `window.state` par `app.py`.

Cette couche ne fait que convertir : la logique est dans `storage/`, `sources/` et
`ui/game_view.py`. Une exception levée ici devient une promesse rejetée en JS ; les
messages sont en français.
"""

import base64
import hashlib
import os
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import chess

from chess_analyzer.analysis.game_analyzer import AnalysisCancelled, read_pgn
from chess_analyzer.analysis.live import LiveAnalyzer, LiveUpdate, hash_choices
from chess_analyzer.analysis.stockfish_install import STOCKFISH_VERSION, engines_dir
from chess_analyzer.cache_budget import CACHE_CHOICES_MB, CacheBudget
from chess_analyzer.coach.claude_code import find_claude
from chess_analyzer.coach.ideas import text_for
from chess_analyzer.coach.llm_client import Coach, CoachError
from chess_analyzer.coach.prompt import PROMPT_VERSION, build_request
from chess_analyzer.coach.standard import (
    STANDARD_CATEGORIES,
    STANDARD_LABEL,
    STANDARD_PROVIDER,
    all_standard_texts,
    standard_comment_for,
)
from chess_analyzer.config.secrets import PROVIDERS, KeyStore, provider
from chess_analyzer.config.settings import (
    ARROW_MODES,
    CLAUDE_EFFORTS,
    CLAUDE_MODELS,
    LIVE_MAX_LINES,
    LIVE_TIME_CHOICES,
    LiveSettings,
    Settings,
    cpu_count,
    load_settings,
    update_settings,
)
from chess_analyzer.downloads import remove_stale_staging
from chess_analyzer.models import (
    CoachModel,
    CoachStyle,
    GameAnalysis,
    GameMeta,
    ModelCheck,
    MoveEval,
    Player,
    Site,
    SpeechEngine,
    SyncReport,
)
from chess_analyzer.sources.base import GameSource
from chess_analyzer.speech.tts import EDGE_VOICES, Speaker, edge_available
from chess_analyzer.speech.voices import (
    PIPER_VOICES,
    installed_voice,
    remove_voice,
    voices_dir,
)
from chess_analyzer.storage import database
from chess_analyzer.storage.database import DatabaseError, GameDatabase, LiveKey
from chess_analyzer.storage.sync import SyncCancelled, Synchronizer
from chess_analyzer.ui.analysis_service import AnalysisService
from chess_analyzer.ui.comment_preparer import CommentPreparer
from chess_analyzer.ui.game_list import SORT_KEYS, sort_games
from chess_analyzer.ui.game_view import (
    analysis_view,
    board_state,
    explore_move,
    game_view,
    play_line,
    position_view,
)
from chess_analyzer.ui.recent_preparer import (
    RECENT_GAMES,
    AiUnavailable,
    GameKey,
    RecentPreparer,
    Step,
)
from chess_analyzer.ui.serialize import (
    account_to_dict,
    chain_alerts,
    check_to_dict,
    coach_status_to_dict,
    meta_to_dict,
    player_to_dict,
    summary_to_dict,
    sync_report_to_dict,
)

Publish = Callable[[str, Any], None]
# Nombre d'analyses gardées en mémoire pour les commentaires (parties ouvertes récemment).
KEPT_ANALYSES = 5
# Nombre de lectures audio gardées en mémoire (≈ 0,9 Mo chacune).
KEPT_AUDIO = 40
# Délai avant de fermer la fenêtre pour redémarrer : la réponse de l'appel part d'abord.
RESTART_DELAY_S = 0.3
# Résultats finaux de l'analyse en direct gardés (par FEN et réglages), pour y revenir sans attendre.
KEPT_POSITIONS = 200
# Résultat du test des clés du coach gardé 10 min (pas d'appels à chaque ouverture de ⚙).
COACH_CHECK_TTL_S = 600
# « IA indisponible » : on réessaie après cette durée (ou en rouvrant la partie).
LLM_RETRY_S = 300
# Élagage du cache disque : toutes les n analyses gardées, toutes les n positions en direct.
PRUNE_EVERY_GAMES = 20
PRUNE_EVERY_LIVE = 100
# Analyse en direct gardée : sous ce nombre de demi-coups sans prise ni coup de pion, la règle
# des 50 coups ne joue pas sur l'évaluation, et la même position est partagée entre les parties.
LIVE_FREE_CLOCK = 20
# Commentaire remplacé par la phrase du coup quand l'IA ne répond pas.
FALLBACK_LABEL = "Phrase du coup (IA indisponible)"
# edge-tts fait partie des dépendances : réinstaller le paquet s'il manque.
EDGE_INSTALL_HINT = 'pip install -e "."'
SourcesFactory = Callable[[], Sequence[GameSource]]
CommentKey = tuple[Site, str, int, CoachStyle, str | None]
AccountKey = tuple[Site, str]


def default_sources() -> list[GameSource]:
    """Sources réelles : Lichess (jeton facultatif dans `LICHESS_TOKEN`) et Chess.com."""
    from chess_analyzer.sources.chesscom import ChessComSource
    from chess_analyzer.sources.lichess import LichessSource

    return [LichessSource(token=os.environ.get("LICHESS_TOKEN")), ChessComSource()]


def _player_dict(db: GameDatabase, player: Player) -> dict[str, Any]:
    accounts = [
        account_to_dict(site, name, db.get_sync_state(site, name), db.count_games(name, site))
        for site, name in player.accounts
    ]
    return player_to_dict(player, accounts, db.count_games(accounts=player.accounts))


def _comment_facts(move: MoveEval) -> tuple[object, ...]:
    """Ce dont dépend le commentaire d'un coup : s'il change à la réanalyse, on le refait."""
    return (move.uci, move.category, move.best_move, move.missed, move.fault)


def _facts_key(move: MoveEval) -> str:
    """Empreinte des faits d'un coup, pour les commentaires gardés en base."""
    text = "|".join(str(fact) for fact in (move.fen_before, *_comment_facts(move)))
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _live_key(fen: str, chess960: bool, settings: LiveSettings) -> LiveKey | None:
    """Clé d'une analyse en direct gardée en base (`None` : FEN inattendue).

    Sans les compteurs de coups, pour retrouver la position d'une partie à l'autre ; avec le
    nombre de cœurs, dont dépend la profondeur atteinte, et la version de Stockfish.
    """
    fields = fen.split()
    if len(fields) != 6 or not fields[4].isdigit():
        return None
    clock = fields[4:5] if int(fields[4]) > LIVE_FREE_CLOCK else []
    position = " ".join(fields[:4] + clock)
    engine = f"sf{STOCKFISH_VERSION}-t{settings.threads}"
    return (position, chess960, settings.time_s, settings.lines, engine)


def _parse_site(site: str) -> Site:
    try:
        return Site(site)
    except ValueError as exc:
        raise ValueError(f"Site inconnu : {site}") from exc


class _VoiceDownload:
    """Progression du téléchargement d'une voix Piper pendant une lecture, publiée dans `speech`.

    « Fini » n'est publié qu'après un téléchargement : publier attend la réponse de la page,
    et pendant l'analyse en direct, ce « fini » envoyé à chaque lecture retardait la voix
    jusqu'à 1 s (mesuré le 06/12/2026).
    """

    def __init__(self, publish: Publish, voice: str) -> None:
        self._publish = publish
        self._voice = voice
        self._last = -1

    def __call__(self, received: int, total: int | None) -> None:
        percent = received * 100 // total if total else -1
        if percent != self._last:  # au plus ≈ 100 publications par voix
            self._last = percent
            self._publish(
                "speech",
                {
                    "status": "downloading",
                    "voice": self._voice,
                    "received": received,
                    "total": total,
                },
            )

    def finish(self) -> None:
        if self._last != -1:
            self._publish("speech", {"status": "idle"})


class Api:
    """Méthodes exposées au JavaScript. Les attributs privés (`_…`) ne le sont pas."""

    def __init__(
        self,
        db_path: Path | str,
        sources_factory: SourcesFactory = default_sources,
        publish: Publish | None = None,
        analysis: AnalysisService | None = None,
        coach: Coach | None = None,
        keys: KeyStore | None = None,
        settings_path: Path | None = None,
        speaker: Speaker | None = None,
        live: LiveAnalyzer | None = None,
        restart: Callable[[], None] | None = None,
    ) -> None:
        self._db_path = db_path
        self._restart = restart  # relance de l'application (installation), donné par app.py
        self._general_texts = frozenset(all_standard_texts())
        # Parties dont l'IA n'a pas répondu (raison) : la phrase du coup la remplace.
        self._llm_down: dict[tuple[Site, str], tuple[str, float]] = {}
        self._closing = threading.Event()
        self._maintenance_lock = threading.Lock()  # un élagage du cache disque à la fois
        self._unpruned = {"games": 0, "live": 0}  # écritures depuis le dernier élagage
        self._update_status: dict[str, Any] | None = None
        # Une recherche de mise à jour à la fois (automatique ou demandée dans ⚙ Paramètres).
        self._update_cond = threading.Condition()
        self._update_busy = False
        self._update_wake = threading.Event()  # mises à jour automatiques réactivées
        self._analysis = analysis
        self._coach = coach
        self._keys = keys
        self._settings_path = settings_path
        self._cache_lock = threading.Lock()
        # (site, id) -> (analyse, métadonnées, chess960) des dernières parties analysées
        self._analyses: OrderedDict[tuple[Site, str], tuple[GameAnalysis, GameMeta, bool]] = (
            OrderedDict()
        )
        # (site, id, demi-coup, style, couleur du joueur à qui l'on parle) -> commentaire
        self._comments: dict[CommentKey, dict[str, Any]] = {}
        # Couleur du joueur de chaque partie préparée (`prepare_comments`).
        self._viewers: dict[tuple[Site, str], str] = {}
        self._speaker = speaker
        self._speech_lock = threading.Lock()  # une synthèse à la fois
        self._prepare_lock = threading.Lock()
        self._prepare_thread: threading.Thread | None = None
        self._prepare_again = False
        # (texte, moteur, voix) -> réponse de `speak`
        self._audio: OrderedDict[tuple[str, SpeechEngine, str], dict[str, Any]] = OrderedDict()
        self._sources_factory = sources_factory
        self._publish = publish or (lambda key, value: None)
        self._sync_lock = threading.Lock()
        self._cancel = threading.Event()
        # Commentaires (et voix) des coups de la partie ouverte (les deux camps) préparés en
        # tâche de fond.
        self._preparer = CommentPreparer(self._comment, self._background_audio, self._publish)
        # Un verrou par commentaire : la tâche de fond et une demande de l'utilisateur ne
        # demandent jamais deux fois le même commentaire au LLM.
        self._comment_locks: dict[CommentKey, threading.Lock] = {}
        # Dernières parties préparées à l'avance, sans les avoir ouvertes.
        self._started_at = datetime.now(UTC)
        self._recent_lock = threading.Lock()  # un choix des parties à la fois
        self._screen_lock = threading.Lock()
        self._on_game = False  # une partie est ouverte (sous `_recent_lock`)
        self._screen_seq = 0.0  # dernier écran annoncé par la page
        self._recent = RecentPreparer(
            self._load_recent,
            self._advance_comment,
            self._advance_audio,
            self._publish,
            LLM_RETRY_S,
        )
        self._check_lock = threading.Lock()
        self._check: tuple[float, dict[str, Any]] | None = None  # (instant, résultat)
        self._check_token = object()  # remplacé quand une clé ou l'ordre change
        # Modèle du coach en service (barre d'état), publié dans `state.coach`.
        self._coach_status: dict[str, Any] | None = None
        # Analyse en direct de la position affichée (son propre moteur) ; résultats finaux
        # gardés par (FEN, Chess960, temps, lignes).
        self._live = live
        self._positions: OrderedDict[tuple[str, bool, int, int], dict[str, Any]] = OrderedDict()
        if live is not None:
            live.bind(self._live_update, self._live_busy, self._live_error)
        if analysis is not None:
            analysis.bind(self._analysis_stored)
        self._set_audio_limits(CacheBudget(load_settings(settings_path).cache_mb))

    def _db(self) -> GameDatabase:
        return GameDatabase(self._db_path)

    # --- Comptes et parties -------------------------------------------------------------

    def get_players(self) -> list[dict[str, Any]]:
        """Joueurs, avec leurs comptes (état de synchronisation) et leur nombre de parties."""
        with self._db() as db:
            return [_player_dict(db, p) for p in db.list_players()]

    def get_last_player(self) -> int | None:
        """Compte affiché à la dernière utilisation (`None` : tous les comptes)."""
        return load_settings(self._settings_path).last_player

    def set_last_player(self, player_id: int | None) -> None:
        """Mémorise le compte affiché (fichier de paramètres), pour la prochaine ouverture."""
        last = int(player_id) if player_id else None
        update_settings(lambda s: replace(s, last_player=last), self._settings_path)

    def save_player(
        self, player_id: int | None, lichess: str | None, chesscom: str | None
    ) -> dict[str, Any]:
        """Crée (`player_id` nul) ou modifie un joueur : pseudo Lichess et/ou Chess.com.

        Les deux pseudos peuvent être différents. Ne télécharge rien : le JS lance ensuite
        `sync` sur les comptes du joueur.
        """
        with self._db() as db:
            player = db.save_player(lichess, chesscom, int(player_id) if player_id else None)
            return _player_dict(db, player)

    def delete_player(self, player_id: int) -> dict[str, Any]:
        """Retire un compte et nettoie la base : `{deleted_games}`.

        Supprime ses parties (sauf celles jouées contre un autre compte enregistré), leurs
        résumés d'analyse et l'état de synchronisation. Refusé pendant une mise à jour.
        """
        if not self._sync_lock.acquire(blocking=False):
            raise RuntimeError("Attends la fin de la mise à jour pour retirer un compte")
        try:
            with self._db() as db:
                deleted = db.delete_player(int(player_id))
            if self.get_last_player() == int(player_id):
                self.set_last_player(None)
        finally:
            self._sync_lock.release()
        with self._cache_lock:  # analyses et commentaires gardés pour des parties supprimées
            self._analyses.clear()
            self._comments.clear()
            self._comment_locks.clear()
            self._viewers.clear()
        self._refresh_recent()
        if self._analysis is not None:
            self._publish("background", self._analysis.status())
        return {"deleted_games": deleted}

    def list_games(
        self,
        player_id: int | None = None,
        limit: int = 100,
        offset: int = 0,
        sort: str = "date",
        descending: bool = True,
    ) -> dict[str, Any]:
        """Parties triées sur une colonne de l'accueil (`game_list.SORT_KEYS`), vue depuis
        le compte : `{total, games}`. Par défaut, de la plus récente à la plus ancienne.

        `player_id` garde les parties des comptes de ce joueur (toutes sinon). Chaque partie
        porte son résumé d'analyse (`summary`), ou `None` si elle n'a pas encore été analysée.
        Le tri porte sur toutes les parties, avant la pagination (`limit`, `offset`).
        """
        if sort not in SORT_KEYS:
            raise ValueError(f"Tri inconnu : {sort}")
        with self._db() as db:
            accounts = None
            if player_id:
                player = db.get_player(int(player_id))
                if player is None:
                    raise LookupError(f"Compte introuvable : {player_id}")
                accounts = player.accounts
            if sort == "date" and descending:  # ordre de la base : pas besoin de tout lire
                metas = db.list_games(limit=limit, offset=offset, accounts=accounts)
                summaries = db.get_report_summaries(m.key for m in metas)
                entries = [(m, summaries.get(m.key)) for m in metas]
            else:
                metas = db.list_games(accounts=accounts)
                summaries = db.get_report_summaries(m.key for m in metas)
                if accounts is None:  # tous les comptes : couleur de n'importe lequel
                    accounts = [a for p in db.list_players() for a in p.accounts]
                ranked = sort_games(
                    [(m, summaries.get(m.key)) for m in metas], accounts, sort, bool(descending)
                )
                entries = ranked[offset : offset + limit]
            total = db.count_games(accounts=accounts if player_id else None)
        games = [
            meta_to_dict(m) | {"summary": summary_to_dict(s, m) if s else None} for m, s in entries
        ]
        return {"total": total, "games": games}

    def open_game(self, site: str, game_id: str, username: str | None = None) -> dict[str, Any]:
        """Positions et coups d'une partie, orientée du côté de `username`."""
        with self._db() as db:
            game = db.get_game(_parse_site(site), game_id)
            if game is None:
                raise LookupError(f"Partie introuvable : {site}/{game_id}")
            db.touch_game(game.meta.site, game_id)  # son cache disque est gardé en priorité
        return game_view(game, username)

    # --- Analyse ------------------------------------------------------------------------

    def analyse_game(self, site: str, game_id: str) -> dict[str, Any] | None:
        """Analyse la partie ouverte (en priorité) ; `None` si une autre a été ouverte depuis."""
        if self._analysis is None:
            raise RuntimeError("Analyse indisponible")
        parsed_site = _parse_site(site)
        self._preparer.stop()  # nouvelle analyse : la préparation sera relancée par le JS
        with self._db() as db:
            game = db.get_game(parsed_site, game_id)
        if game is None:
            raise LookupError(f"Partie introuvable : {site}/{game_id}")
        chess960 = read_pgn(game.pgn).board().chess960
        try:
            analysis = self._analysis.analyse_now(parsed_site, game_id)
        except AnalysisCancelled:
            return None
        with self._cache_lock:  # rouverte : l'IA est réessayée, y compris sur les coups où la
            # phrase l'a remplacée (leurs verrous restent : un commentaire peut être en cours)
            self._llm_down.pop((parsed_site, game_id), None)
            for key in [k for k in self._comments if k[:2] == (parsed_site, game_id)]:
                if "fallback_error" in self._comments[key]:
                    del self._comments[key]
        analysis = self._keep_analysis(game.meta, analysis, chess960)
        return {"site": site, "game_id": game_id} | analysis_view(analysis, chess960, game.meta)

    def _keep_analysis(
        self, meta: GameMeta, analysis: GameAnalysis, chess960: bool
    ) -> GameAnalysis:
        """Garde l'analyse en mémoire pour les commentaires ; renvoie l'objet gardé."""
        game = meta.key
        with self._cache_lock:
            previous = self._analyses.get(game)
            if previous is not None and previous[0] == analysis:
                # Analyse gardée en base : la même. On garde l'objet, donc aussi les
                # commentaires en cours de calcul (sinon redemandés à l'IA).
                analysis = previous[0]
            self._analyses[game] = (analysis, meta, chess960)
            self._analyses.move_to_end(game)
            while len(self._analyses) > KEPT_ANALYSES:
                evicted, _ = self._analyses.popitem(last=False)
                self._forget_game(*evicted)
                self._viewers.pop(evicted, None)
            # Nouvelle analyse : un commentaire pourrait la contredire (le pool de moteurs
            # n'est pas déterministe sur les coups limites). Il n'est gardé que si le coup
            # a la même catégorie, le même meilleur coup et la même marque qu'avant : rouvrir
            # une partie ne redemande pas tous ses commentaires au LLM (quota).
            before = previous[0].report.moves if previous is not None else ()
            unchanged = {
                old.ply
                for old, new in zip(before, analysis.report.moves, strict=False)
                if _comment_facts(old) == _comment_facts(new)
            }
            self._forget_game(*game, keep=unchanged)
        return analysis

    def _forget_game(self, site: Site, game_id: str, keep: set[int] | None = None) -> None:
        """Oublie les commentaires d'une partie et leurs verrous (sous `_cache_lock`).

        `keep` : demi-coups dont le commentaire reste valable (coup inchangé après une
        réanalyse) ; leur verrou est gardé aussi : un commentaire peut être en cours de calcul,
        et sans verrou il serait demandé une deuxième fois à l'IA.
        """
        keep = keep or set()
        for key in [k for k in self._comments if k[:2] == (site, game_id) and k[2] not in keep]:
            del self._comments[key]
        for key in [
            k for k in self._comment_locks if k[:2] == (site, game_id) and k[2] not in keep
        ]:
            del self._comment_locks[key]

    # --- Échiquier d'analyse ------------------------------------------------------------

    def start_position(self) -> dict[str, Any]:
        """Position de départ de l'échiquier libre : `{fen, check, turn, dests}`."""
        return board_state(chess.Board())

    def explore_move(self, fen: str, uci: str, chess960: bool = False) -> dict[str, Any]:
        """Coup joué à la main : la position obtenue (mêmes champs qu'un demi-coup de partie).

        Coup illégal (règles, pièce clouée, roi laissé en échec) : `ValueError` en français.
        """
        return explore_move(fen, uci, bool(chess960))

    def play_line(self, fen: str, ucis: list[str], chess960: bool = False) -> list[dict[str, Any]]:
        """Suite de coups (UCI) jouée depuis `fen` : les positions, comme `explore_move`.

        Sert aux branches « 💡 Expliquer » et « ★ Meilleur » (meilleure suite de Stockfish).
        """
        return play_line(fen, list(ucis), bool(chess960))

    def live_analyse(self, fen: str, chess960: bool = False) -> None:
        """Analyse en direct de la position affichée (ne bloque pas).

        Les résultats arrivent dans `state.live` (`_live_payload`) à chaque profondeur, jusqu'à
        la limite de temps. Une position déjà approfondie avec les mêmes réglages est publiée
        tout de suite, depuis le cache, sans relancer Stockfish.
        """
        if self._live is None:
            raise RuntimeError("Analyse en direct indisponible")
        settings = self._live.settings
        key = (fen, bool(chess960), settings.time_s, settings.lines)
        with self._cache_lock:
            cached = self._positions.get(key)
            if cached is not None:
                self._positions.move_to_end(key)
        if cached is None and (stored := self._stored_live(fen, bool(chess960), settings)):
            cached = self._remember_live(stored)
        if cached is not None:
            self._live.stop()
            self._publish("live", cached)
            return
        self._live.request(fen, bool(chess960))

    def _stored_live(self, fen: str, chess960: bool, settings: LiveSettings) -> LiveUpdate | None:
        """Résultat final gardé en base pour cette position et ces réglages."""
        key = _live_key(fen, chess960, settings)
        if key is None:
            return None
        try:
            with self._db() as db:
                found = db.get_live(key)
        except (sqlite3.Error, DatabaseError):
            return None  # base occupée : la position est simplement réanalysée
        if found is None:
            return None
        analysis, nps, elapsed_s = found
        analysis = replace(analysis, fen=fen)
        return LiveUpdate(fen, chess960, analysis, nps, elapsed_s, True, settings)

    def _remember_live(self, update: LiveUpdate) -> dict[str, Any]:
        payload = self._live_payload(update)
        key = (update.fen, update.chess960, update.settings.time_s, update.settings.lines)
        with self._cache_lock:
            self._positions[key] = payload
            while len(self._positions) > KEPT_POSITIONS:
                self._positions.popitem(last=False)
        return payload

    def live_stop(self) -> None:
        """Arrête l'analyse en direct (retour à la liste des parties)."""
        if self._live is not None:
            self._live.stop()

    def _live_payload(self, update: LiveUpdate) -> dict[str, Any]:
        arrows = max(1, len(update.analysis.lines))
        return {
            "fen": update.fen,
            "engine": update.analysis.engine_name,
            "depth": update.analysis.depth,
            "nps": update.nps,
            "elapsed_s": round(update.elapsed_s, 1),
            "time_s": update.settings.time_s,
            "done": update.done,
            "error": None,
            "view": position_view(update.analysis, update.chess960, arrows),
        }

    def _live_update(self, update: LiveUpdate) -> None:
        if not update.done:
            self._publish("live", self._live_payload(update))
            return
        self._publish("live", self._remember_live(update))
        key = _live_key(update.fen, update.chess960, update.settings)
        if key is None or not update.analysis.lines:  # partie finie : rien à garder
            return
        try:
            with self._db() as db:
                db.save_live(key, update.analysis, update.nps, update.elapsed_s)
        except (sqlite3.Error, DatabaseError) as exc:
            print(f"Analyse en direct non gardée : {exc}", file=sys.stderr)
            return
        self._stored("live", PRUNE_EVERY_LIVE)

    def _live_busy(self, busy: bool) -> None:
        if self._analysis is not None:
            self._analysis.set_live_busy(busy)

    def _live_error(self, message: str) -> None:
        self._publish("live", {"fen": None, "done": True, "error": message})

    # --- Coach ---------------------------------------------------------------------------

    def comment(
        self,
        site: str,
        game_id: str,
        ply: int,
        viewer: str | None = None,
        retry: bool = False,
    ) -> dict[str, Any]:
        """Commentaire du demi-coup `ply` (demande de l'utilisateur : passe avant la tâche de fond).

        `viewer` : couleur (« white » / « black ») du joueur à qui le coach parle ; un coup de
        l'autre camp est commenté du point de vue de « ton adversaire ». `retry` (clic sur 💬) :
        retente l'IA si le commentaire gardé est la phrase du coup prise en repli.
        """
        with self._preparer.priority():
            return self._comment(site, game_id, int(ply), viewer, bool(retry))

    def _comment_key(self, site: str, game_id: str, ply: int, viewer: str | None) -> CommentKey:
        parsed = _parse_site(site)
        if viewer not in ("white", "black"):
            viewer = self._viewers.get((parsed, game_id))  # partie préparée
        style = load_settings(self._settings_path).coach_style
        return (parsed, game_id, int(ply), style, viewer)

    def _comment(
        self,
        site: str,
        game_id: str,
        ply: int,
        viewer: str | None = None,
        retry: bool = False,
        advance: bool = False,
    ) -> dict[str, Any]:
        """Un seul calcul à la fois par commentaire (tâche de fond ou utilisateur)."""
        key = self._comment_key(site, game_id, ply, viewer)
        with self._cache_lock:
            lock = self._comment_locks.setdefault(key, threading.Lock())
        with lock:  # si la tâche de fond le génère déjà, on attend son résultat (en cache)
            return self._compute_comment(key, retry, advance)

    def _sentence_comment(
        self,
        analysis: GameAnalysis,
        ply: int,
        viewer: str | None,
        chess960: bool,
        error: str | None = None,
    ) -> dict[str, Any]:
        """La phrase du coup (`coach/ideas.py`) comme commentaire ; `error` : l'IA n'a pas
        répondu, la phrase la remplace (`retry` : un clic sur 💬 la retentera)."""
        move = analysis.report.moves[ply - 1]
        text = text_for(analysis, ply - 1, chess960)
        by_opponent = viewer is not None and (viewer == "white") != move.is_white
        result: dict[str, Any] = {
            "text": text.opponent_text if by_opponent else text.self_text,
            "provider": STANDARD_PROVIDER,
            "provider_label": STANDARD_LABEL,
            "model": "",
            "duration_s": 0.0,
            "failures": [],
        }
        if error is not None:
            result |= {"provider_label": FALLBACK_LABEL, "fallback_error": error, "retry": True}
        return result

    def _compute_comment(
        self, key: CommentKey, retry: bool = False, advance: bool = False
    ) -> dict[str, Any]:
        """Commentaire d'un demi-coup d'une partie analysée (mis en cache).

        Coup théorique, meilleur, très bien ou bon coup : la phrase du coup (`provider` =
        "standard", sans appel au LLM). Sinon, le coach LLM ; s'il ne répond pas (quota, clé,
        réseau, pas de coach), la phrase du coup le remplace et la partie est notée « IA
        indisponible » : les coups suivants prennent la phrase sans rappeler le LLM, jusqu'à
        un nouvel essai demandé (`retry`, clic sur 💬).

        `advance` (préparation à l'avance) : le modèle privilégié seul ; s'il ne répond pas,
        `AiUnavailable` et rien n'est gardé ni noté : l'IA sera demandée à l'ouverture.
        """
        parsed_site, game_id, ply, style, viewer = key
        game = (parsed_site, game_id)
        with self._cache_lock:
            cached = self._comments.get(key)
            kept = self._analyses.get(game)
        if cached and not (
            (retry and cached.get("retry")) or (advance and "fallback_error" in cached)
        ):
            return cached
        if kept is None:
            raise LookupError("Analyse de la partie introuvable : rouvre la partie.")
        analysis, meta, chess960 = kept
        stored: dict[str, Any] | None = None
        standard = standard_comment_for(analysis, ply, viewer=viewer, chess960=chess960)
        if standard is not None:
            result: dict[str, Any] = {
                "text": standard,
                "provider": STANDARD_PROVIDER,
                "provider_label": STANDARD_LABEL,
                "model": "",
                "duration_s": 0.0,
                "failures": [],
            }
        elif (stored := self._stored_comment(key, analysis)) and not (
            retry and stored.get("retry") and self._coach is not None
        ):
            result = stored
        elif advance and (self._coach is None or self._down_reason(game) is not None):
            raise AiUnavailable("IA indisponible")
        elif self._coach is None:
            result = self._sentence_comment(analysis, ply, viewer, chess960, "aucun coach")
        elif not retry and (reason := self._down_reason(game)) is not None:
            result = self._sentence_comment(analysis, ply, viewer, chess960, reason)
        else:
            request = build_request(analysis, ply, meta, style, chess960, viewer)
            preferred = self._coach.preferred()
            pref = (preferred.provider, preferred.model) if preferred else None
            try:
                response = self._coach.comment(request, only_preferred=advance)
            except CoachError as exc:
                if advance:
                    raise AiUnavailable(str(exc)) from exc
                self._set_coach_status(coach_status_to_dict(None, pref, str(exc), "comment"))
                if stored is not None:
                    result = stored  # nouvel essai demandé, sans succès : on garde l'ancien
                else:
                    with self._cache_lock:
                        self._llm_down[game] = (str(exc), time.monotonic())
                    result = self._sentence_comment(analysis, ply, viewer, chess960, str(exc))
                with self._cache_lock:  # gardé : `speak` lit le commentaire en cache
                    current = self._analyses.get(game)
                    if current is not None and current[0] is analysis:
                        self._comments[key] = result
                return result
            with self._cache_lock:
                self._llm_down.pop(game, None)
            active = (response.provider, response.model)
            reason = response.failures[0] if response.failures else None
            self._set_coach_status(coach_status_to_dict(active, pref, reason, "comment"))
            result = {
                "text": response.text,
                "provider": response.provider,
                "provider_label": provider(response.provider).label,
                "model": response.model,
                "duration_s": response.duration_s,
                "failures": list(response.failures),
                "fallback": pref is not None and active != pref,  # modèle de repli
            }
            self._store_comment(key, analysis, result)
        with self._cache_lock:
            # Partie réanalysée pendant l'appel au LLM : ce commentaire porte sur l'ancienne
            # analyse, il est renvoyé mais pas gardé.
            current = self._analyses.get((parsed_site, game_id))
            if current is not None and current[0] is analysis:
                self._comments[key] = result
        return result

    def _down_reason(self, game: tuple[Site, str]) -> str | None:
        """Pourquoi l'IA n'a pas répondu pour cette partie (`None` : à essayer)."""
        with self._cache_lock:
            down = self._llm_down.get(game)
            if down is None:
                return None
            reason, since = down
            if time.monotonic() - since < LLM_RETRY_S:
                return reason
            del self._llm_down[game]  # peut-être revenue depuis
            return None

    @staticmethod
    def _comment_db_key(key: CommentKey) -> database.CommentKey:
        _, _, ply, style, viewer = key
        return database.CommentKey(ply, str(style), viewer or "")

    def _stored_comment(self, key: CommentKey, analysis: GameAnalysis) -> dict[str, Any] | None:
        """Commentaire de l'IA gardé en base (mêmes faits, mêmes consignes), sans la rappeler.

        Celui d'un modèle de repli est marqué `retry` : un clic sur 💬 redemande au modèle
        privilégié, pour ne pas garder pour toujours une réponse moins bonne.
        """
        site, game_id, ply, _, _ = key
        facts = _facts_key(analysis.report.moves[ply - 1])
        try:
            with self._db() as db:
                found = db.get_comment(
                    site, game_id, self._comment_db_key(key), facts, PROMPT_VERSION
                )
        except (sqlite3.Error, DatabaseError):
            return None
        if found is None or not isinstance(found.get("text"), str):
            return None
        # Les fournisseurs sautés ce jour-là n'ont plus d'intérêt.
        return (
            found
            | {"stored": True, "failures": []}
            | ({"retry": True} if found.get("fallback") else {})
        )

    def _store_comment(
        self, key: CommentKey, analysis: GameAnalysis, result: dict[str, Any]
    ) -> None:
        site, game_id, ply, _, _ = key
        facts = _facts_key(analysis.report.moves[ply - 1])
        try:
            with self._db() as db:
                db.save_comment(
                    site, game_id, self._comment_db_key(key), facts, PROMPT_VERSION, result
                )
        except ValueError:
            pass  # partie supprimée pendant l'appel (compte retiré)
        except (sqlite3.Error, DatabaseError) as exc:
            print(f"Commentaire non gardé : {exc}", file=sys.stderr)

    # --- Lecture à voix haute --------------------------------------------------------------

    def speak(self, site: str, game_id: str, ply: int, viewer: str | None = None) -> dict[str, Any]:
        """Audio du commentaire (demande de l'utilisateur : passe avant la tâche de fond)."""
        with self._preparer.priority():
            return self._speak(site, game_id, int(ply), viewer)

    def prepare_comments(self, site: str, game_id: str, color: str) -> dict[str, Any]:
        """Prépare en tâche de fond commentaires et voix de **tous les coups** de la partie.

        `color` (« white » ou « black ») : le joueur du compte, à qui le coach parle ; ses coups
        et ceux de son adversaire (« Ton adversaire… », choix de Florian, 05/12/2026) sont
        préparés dans l'ordre de `_game_steps` : coups clés commentés par le coach (fautes,
        brillant, excellent, forcé ; la phrase en repli), puis les autres (phrase du coup), avec
        leur voix. Sauter sur un coup clé le trouve ainsi prêt plus tôt. Le JS lit le
        commentaire en arrivant sur le coup. Remplace la préparation en cours. Progression
        publiée dans `comments`. Renvoie `{plies}` : les demi-coups visés.
        """
        if color not in ("white", "black"):
            raise ValueError(f"Couleur inconnue : {color}")
        with self._cache_lock:
            kept = self._analyses.get((_parse_site(site), game_id))
        if kept is None:
            raise LookupError("Analyse de la partie introuvable : rouvre la partie.")
        plies = [step.ply for step in self._game_steps(kept[0], color)]
        with self._cache_lock:
            self._viewers[(_parse_site(site), game_id)] = color
        self._preparer.start(site, game_id, plies)
        return {"plies": plies}

    @staticmethod
    def _game_steps(analysis: GameAnalysis, color: str) -> list[Step]:
        """Coups de la partie à préparer, vus par le joueur `color` : les coups clés (commentés
        par l'IA) du joueur, puis ceux de son adversaire, puis les phrases des deux camps."""
        steps = []
        for move in analysis.report.moves:
            ai = move.category not in STANDARD_CATEGORIES
            mine = move.is_white == (color == "white")
            steps.append((0 if ai and mine else 1 if ai else 2, Step(move.ply, ai)))
        # Tri stable : l'ordre de la partie est gardé dans chaque groupe.
        return [step for _, step in sorted(steps, key=lambda item: item[0])]

    def stop_comments(self) -> None:
        """Arrête la préparation en tâche de fond (retour à la liste) ; le prêt reste en cache."""
        self._preparer.stop()

    # --- Dernières parties préparées à l'avance (`recent_preparer.py`) ---------------------------

    def set_screen(self, screen: str, seq: float) -> None:
        """Écran affiché : « game » (une partie est ouverte : la préparation à l'avance lui laisse
        la place), « home » ou « free » (elle reprend).

        `seq` croît à chaque annonce : deux appels de la page tournent dans deux threads et
        peuvent se doubler ; un écran plus ancien que le dernier connu est ignoré.
        """
        with self._screen_lock:
            if seq <= self._screen_seq:
                return
            self._screen_seq = seq
            if screen == "game":
                self._recent.suspend()
                with self._recent_lock:
                    self._on_game = True
                    if self._analysis is not None:
                        # L'analyse en direct interromprait sans cesse ces parties, qui
                        # repartiraient chaque fois de zéro : reprises au retour à la liste.
                        self._analysis.prefer([])
                return
            with self._recent_lock:
                self._on_game = False
            self._recent.resume()
        self._refresh_recent()

    def prepare_recent(self) -> None:
        """Choisit (à nouveau) les parties à préparer : compte affiché changé, ou rien à
        télécharger au démarrage."""
        self._refresh_recent()

    def set_prepare(self, enabled: bool) -> dict[str, Any]:
        """Active ou coupe la préparation à l'avance (⚙ Paramètres)."""
        update_settings(lambda s: replace(s, prepare=bool(enabled)), self._settings_path)
        self._refresh_recent()
        return self.get_settings()

    def _shown_accounts(self, db: GameDatabase) -> tuple[list[AccountKey], list[AccountKey]]:
        """Comptes affichés (tous si « Tous les comptes ») et tous les comptes, affichés
        d'abord : on regarde une partie depuis le premier qui l'a jouée (`viewAccounts` du JS)."""
        players = db.list_players()
        last = self.get_last_player()
        everyone = [a for p in players for a in p.accounts]
        shown = next((p.accounts for p in players if p.player_id == last), everyone)
        return shown, [*shown, *everyone]

    def _refresh_recent(self) -> None:
        """Parties à préparer (choix de Florian) : la dernière du compte affiché et celles
        arrivées depuis le démarrage, les `RECENT_GAMES` plus récentes."""
        if self._analysis is None or self._closing.is_set():
            return
        with self._recent_lock:
            settings = load_settings(self._settings_path)
            keys: list[GameKey] = []
            try:
                if settings.prepare:
                    with self._db() as db:
                        shown, _ = self._shown_accounts(db)
                        recent = db.recent_games(shown, self._started_at, RECENT_GAMES)
                        keys = [meta.key for meta in recent]
            except (sqlite3.Error, DatabaseError) as exc:
                print(f"Préparation à l'avance : {exc}", file=sys.stderr)
                return
            speech = settings.speech
            voice = speech.edge_voice if speech.engine is SpeechEngine.EDGE else speech.piper_voice
            self._recent.set_targets(keys, (settings.coach_style, speech.engine, voice))
            self._analysis.prefer([] if self._on_game else keys)

    def _analysis_stored(self, key: GameKey) -> None:
        self._recent.notify(key)
        self._stored("games", PRUNE_EVERY_GAMES)

    def _load_recent(self, key: GameKey) -> list[Step] | None:
        """Coups à préparer d'une partie ; `None` si elle n'est pas encore analysée."""
        assert self._analysis is not None
        with self._db() as db:
            game = db.get_game(*key)
            if game is None:
                raise LookupError("Partie introuvable")
            _, accounts = self._shown_accounts(db)
        analysis = self._analysis.kept_analysis(*key)
        if analysis is None:
            return None
        colors = (game.meta.color_of(name) for site, name in accounts if site is game.meta.site)
        color = next(filter(None, colors), "white")
        analysis = self._keep_analysis(game.meta, analysis, read_pgn(game.pgn).board().chess960)
        with self._cache_lock:
            self._viewers[key] = color
        return self._game_steps(analysis, color)

    def _advance_comment(self, key: GameKey, ply: int) -> dict[str, Any]:
        with self._cache_lock:
            viewer = self._viewers.get(key)
        return self._comment(str(key[0]), key[1], ply, viewer, advance=True)

    def _advance_audio(self, comment: dict[str, Any]) -> None:
        """Voix d'un commentaire préparé à l'avance : sur disque seulement, et sans
        `_speech_lock` (une synthèse lente ferait attendre une lecture demandée)."""
        if self._speaker is None:
            return
        keep, phrase = self._audio_kind(comment)
        speech = load_settings(self._settings_path).speech
        self._speaker.prepare_one(comment["text"], speech, keep, phrase)

    def _audio_kind(self, comment: dict[str, Any]) -> tuple[bool, bool]:
        """`(keep, phrase)` de `Speaker.speak`. Phrase générale fixe : gardée pour toujours
        (pré-générée au démarrage) ; phrase propre au coup : dossier des phrases, réutilisées
        d'une partie à l'autre ; commentaire de l'IA : cache des commentaires."""
        keep = comment["text"] in self._general_texts
        return keep, not keep and comment.get("provider") == STANDARD_PROVIDER

    def _background_audio(self, site: str, game_id: str, ply: int) -> None:
        """Voix d'un commentaire préparé ; sautée si la voix Piper n'est pas installée."""
        if self._speaker is None:
            return
        speech = load_settings(self._settings_path).speech
        if speech.engine is SpeechEngine.PIPER and installed_voice(speech.piper_voice) is None:
            return  # pas de téléchargement de 63 Mo en tâche de fond
        self._speak(site, game_id, ply)

    def _speak(
        self, site: str, game_id: str, ply: int, viewer: str | None = None
    ) -> dict[str, Any]:
        """Audio du commentaire déjà obtenu pour ce demi-coup : `{audio, engine, voice, note}`.

        `audio` est un data URI (`data:audio/wav;base64,…`) lu par un `<audio>` en JS. Le
        texte vient du cache des commentaires (le JS n'envoie pas de texte). Pendant le
        téléchargement d'une voix, la progression est publiée dans `speech`.
        """
        if self._speaker is None:
            raise RuntimeError("Lecture à voix haute indisponible")
        settings = load_settings(self._settings_path)
        key = self._comment_key(site, game_id, ply, viewer)
        with self._cache_lock:
            comment = self._comments.get(key)
        if comment is None:
            raise LookupError("Aucun commentaire à lire pour ce coup.")
        speech = settings.speech
        voice = speech.edge_voice if speech.engine is SpeechEngine.EDGE else speech.piper_voice
        key = (comment["text"], speech.engine, voice)
        with self._speech_lock:
            memory = self._audio  # remplacé (pas vidé) par `clear_cache`
            cached = memory.get(key)
            if cached:
                memory.move_to_end(key)
                return cached
            self._speaker.update(speech)
            download = _VoiceDownload(self._publish, speech.piper_voice)
            self._speaker.on_download = download
            try:
                keep, phrase = self._audio_kind(comment)
                audio = self._speaker.speak(comment["text"], keep=keep, phrase=phrase)
            finally:
                download.finish()
            encoded = base64.b64encode(audio.data).decode("ascii")
            result = {
                "audio": f"data:{audio.mime_type};base64,{encoded}",
                "engine": str(audio.engine),
                "voice": audio.voice,
                "note": audio.note,
            }
            if audio.note is None:  # un repli n'est pas gardé : on réessaiera le bon moteur
                memory[key] = result
                while len(memory) > KEPT_AUDIO:
                    memory.popitem(last=False)
        return result

    # --- Paramètres ----------------------------------------------------------------------

    def get_settings(self) -> dict[str, Any]:
        """Paramètres affichables. Les clés API ne sont **jamais** renvoyées, seulement leur état."""
        settings = load_settings(self._settings_path)
        chain = [m.provider for m in settings.coach_models]
        return {
            "coach_style": str(settings.coach_style),
            "styles": [{"value": str(s), "label": s.label} for s in CoachStyle],
            "models": [{"provider": m.provider, "model": m.model} for m in settings.coach_models],
            "claude": self._claude_settings(settings),
            "providers": [
                {
                    "id": p.id,
                    "label": p.label,
                    "key_url": p.key_url,
                    "needs_key": p.needs_key,
                    # Claude Code (sans clé) : « configuré » = commande claude installée.
                    "configured": (
                        find_claude() is not None
                        if not p.needs_key
                        else bool(self._keys and self._keys.has(p.id))
                    ),
                    "in_chain": p.id in chain,
                }
                for p in PROVIDERS
            ],
            "prepare": settings.prepare,
            "speech": self._speech_settings(settings),
            "sound": {"move": settings.sound.move, "volume": settings.sound.volume},
            "board": {
                "arrows": settings.arrows,
                "arrow_modes": [{"value": k, "label": v} for k, v in ARROW_MODES.items()],
            },
            "live": {
                "time_s": settings.live.time_s,
                "lines": settings.live.lines,
                "threads": settings.live.threads,
                "hash_mb": settings.live.hash_mb,
                "time_choices": list(LIVE_TIME_CHOICES),
                "max_lines": LIVE_MAX_LINES,
                "cpu_count": cpu_count(),
                "hash_choices": hash_choices(),
            },
            "update": self._update_info(settings),
        }

    @staticmethod
    def _claude_settings(settings: Settings) -> dict[str, Any]:
        """Modèle et effort de Claude (abonnement et clé API), avec les choix possibles."""
        models = [{"value": k, "label": v} for k, v in CLAUDE_MODELS.items()]
        if settings.claude_model not in CLAUDE_MODELS:  # écrit à la main dans le fichier
            models.insert(0, {"value": settings.claude_model, "label": settings.claude_model})
        return {
            "model": settings.claude_model,
            "effort": settings.claude_effort,
            "models": models,
            "efforts": [{"value": k, "label": v} for k, v in CLAUDE_EFFORTS.items()],
        }

    @staticmethod
    def _speech_settings(settings: Settings) -> dict[str, Any]:
        speech = settings.speech
        edge = edge_available()
        return {
            "engine": str(speech.engine),
            "engines": [
                {
                    "value": str(e),
                    "label": e.label,
                    "available": e is SpeechEngine.PIPER or edge,
                }
                for e in SpeechEngine
            ],
            "edge_install_hint": EDGE_INSTALL_HINT,
            "piper_voice": speech.piper_voice,
            "piper_voices": [
                {
                    "name": v.name,
                    "label": v.label,
                    "installed": installed_voice(v.name) is not None,
                    "size_mb": round(v.size / 1e6),
                }
                for v in PIPER_VOICES.values()
            ],
            "edge_voice": speech.edge_voice,
            "edge_voices": [{"name": n, "label": label} for n, label in EDGE_VOICES.items()],
            "autoplay": speech.autoplay,
        }

    def set_speech(self, changes: dict[str, Any]) -> dict[str, Any]:
        """Change la lecture à voix haute : `engine`, `piper_voice`, `edge_voice`, `autoplay`."""
        allowed = {"engine", "piper_voice", "edge_voice", "autoplay"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Paramètre inconnu : {', '.join(sorted(unknown))}")
        parsed: dict[str, Any] = {}
        if "engine" in changes:
            try:
                parsed["engine"] = SpeechEngine(changes["engine"])
            except ValueError as exc:
                raise ValueError(f"Moteur inconnu : {changes['engine']}") from exc
        if "piper_voice" in changes:
            if changes["piper_voice"] not in PIPER_VOICES:
                raise ValueError(f"Voix inconnue : {changes['piper_voice']}")
            parsed["piper_voice"] = changes["piper_voice"]
        if "edge_voice" in changes:
            if changes["edge_voice"] not in EDGE_VOICES:
                raise ValueError(f"Voix inconnue : {changes['edge_voice']}")
            parsed["edge_voice"] = changes["edge_voice"]
        if "autoplay" in changes:
            parsed["autoplay"] = bool(changes["autoplay"])
        update_settings(lambda s: s.with_speech(**parsed), self._settings_path)
        if {"engine", "piper_voice", "edge_voice"} & set(parsed):
            self.prepare_standard_audio()  # phrases standards dans la nouvelle voix
        return self.get_settings()

    def set_sound(self, changes: dict[str, Any]) -> dict[str, Any]:
        """Change le son des pièces : `move` (oui / non), `volume` (0 à 100)."""
        unknown = set(changes) - {"move", "volume"}
        if unknown:
            raise ValueError(f"Paramètre inconnu : {', '.join(sorted(unknown))}")
        parsed: dict[str, Any] = {}
        if "move" in changes:
            parsed["move"] = bool(changes["move"])
        if "volume" in changes:
            volume = changes["volume"]
            if isinstance(volume, bool) or not isinstance(volume, int | float):
                raise ValueError(f"Volume invalide : {volume}")
            parsed["volume"] = max(0, min(100, round(volume)))
        update_settings(lambda s: s.with_sound(**parsed), self._settings_path)
        return self.get_settings()

    def set_arrows(self, mode: str) -> dict[str, Any]:
        """Flèches sur l'échiquier : `coach+best`, `best`, `coach` ou `none` (`ARROW_MODES`)."""
        if mode not in ARROW_MODES:
            raise ValueError(f"Choix de flèches inconnu : {mode}")
        update_settings(lambda s: s.with_arrows(mode), self._settings_path)
        return self.get_settings()

    def set_live(self, changes: dict[str, Any]) -> dict[str, Any]:
        """Change l'analyse en direct : `time_s` (4 à 12, pas de 2), `lines` (1 à 3),
        `threads` (1 à nombre de cœurs), `hash_mb` (16 Mo à 1 Go selon la RAM).

        Appliqué tout de suite : la position en cours est relancée avec ces réglages.
        """
        unknown = set(changes) - {"time_s", "lines", "threads", "hash_mb"}
        if unknown:
            raise ValueError(f"Paramètre inconnu : {', '.join(sorted(unknown))}")

        def number(name: str, allowed: Sequence[int], label: str) -> int:
            value = changes[name]
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or value not in allowed
            ):
                raise ValueError(f"{label} invalide : {value}")
            return int(value)

        parsed: dict[str, Any] = {}
        if "time_s" in changes:
            parsed["time_s"] = number("time_s", LIVE_TIME_CHOICES, "Temps d'analyse")
        if "lines" in changes:
            parsed["lines"] = number("lines", range(1, LIVE_MAX_LINES + 1), "Nombre de lignes")
        if "threads" in changes:
            parsed["threads"] = number("threads", range(1, cpu_count() + 1), "Nombre de cœurs")
        if "hash_mb" in changes:
            parsed["hash_mb"] = number("hash_mb", hash_choices(), "Mémoire")
        settings = update_settings(lambda s: s.with_live(**parsed), self._settings_path)
        if self._live is not None:
            self._live.update_settings(settings.live)
        return self.get_settings()

    def prepare_standard_audio(self) -> bool:
        """Pré-génère en arrière-plan l'audio des phrases standards (voix choisie).

        Les audios sont gardés sur disque : ensuite, un commentaire standard se lit tout de
        suite, même hors ligne. Renvoie `False` sans cache audio. Appelé au démarrage et
        après un changement de voix ; un nouvel appel pendant la préparation la relance
        ensuite avec les paramètres à jour.
        """
        if self._speaker is None or self._speaker.cache is None:
            return False
        with self._prepare_lock:
            if self._prepare_thread is not None:
                self._prepare_again = True
                return True
            self._prepare_thread = threading.Thread(
                target=self._prepare_loop, name="audio-standard", daemon=True
            )
            self._prepare_thread.start()
        return True

    def _prepare_loop(self) -> None:
        assert self._speaker is not None
        while True:
            speech = load_settings(self._settings_path).speech
            try:
                self._speaker.prepare(
                    all_standard_texts(), speech, self._closing.is_set, self._speech_lock
                )
            except Exception as exc:  # noqa: BLE001 — tâche de fond : la lecture à la demande reste possible
                print(f"Audio des phrases standards : {exc}", file=sys.stderr)
            with self._prepare_lock:
                if not self._prepare_again or self._closing.is_set():
                    self._prepare_thread = None
                    return
                self._prepare_again = False

    def delete_voice(self, name: str) -> dict[str, Any]:
        """Supprime une voix Piper installée, sauf celle choisie (elle sert aussi de repli)."""
        if name not in PIPER_VOICES:
            raise ValueError(f"Voix inconnue : {name}")
        if name == load_settings(self._settings_path).speech.piper_voice:
            raise ValueError("Cette voix est celle choisie : choisis-en une autre d'abord")
        remove_voice(name)
        if self._speaker is not None:
            self._speaker.forget_voice(name)
        return self.get_settings()

    # --- Cache disque ------------------------------------------------------------------------

    def cache_usage(self) -> dict[str, Any]:
        """Place du cache disque : `{max_mb, choices, used_bytes, items}` ; un élément par
        usage, `{key, label, bytes, limit_bytes}` (`limit_bytes` nul : toujours gardé, hors
        budget)."""
        max_mb = load_settings(self._settings_path).cache_mb
        budget = CacheBudget(max_mb)
        audio = {"comments": 0, "phrases": 0, "standard": 0}
        if self._speaker is not None and self._speaker.cache is not None:
            audio = self._speaker.cache.sizes()
        with self._db() as db:
            stored = db.storage_sizes()
        items = [
            ("comments", "Commentaires audio de l'IA", audio["comments"], budget.comments_bytes),
            ("phrases", "Phrases audio", audio["phrases"], budget.phrases_bytes),
            ("games", "Analyses des parties, textes de l'IA", stored["games"], budget.games_bytes),
            ("live", "Analyse en direct", stored["live"], budget.live_bytes),
        ]
        return {
            "max_mb": max_mb,
            "choices": list(CACHE_CHOICES_MB),
            "used_bytes": sum(size for _, _, size, _ in items),
            "items": [
                {"key": key, "label": label, "bytes": size, "limit_bytes": limit}
                for key, label, size, limit in items
            ],
            "standard_bytes": audio["standard"],
        }

    def set_cache_budget(self, max_mb: int) -> dict[str, Any]:
        """Taille maximale du cache disque (Mo). Baisse : élagage tout de suite ; hausse : le
        cache se remplit peu à peu. Renvoie l'occupation (`cache_usage`)."""
        if isinstance(max_mb, bool) or max_mb not in CACHE_CHOICES_MB:
            raise ValueError(f"Taille du cache invalide : {max_mb}")
        update_settings(lambda s: replace(s, cache_mb=int(max_mb)), self._settings_path)
        self._apply_cache_budget()
        return self.cache_usage()

    def clear_cache(self) -> dict[str, Any]:
        """Vide le cache disque (sauf l'audio standard) et les caches en mémoire ; renvoie
        l'occupation. Les analyses seront refaites et l'IA réinterrogée."""
        self._preparer.stop()
        self._recent.clear()  # sinon tout serait refait aussitôt ; repris plus tard
        with self._maintenance_lock:
            if self._speaker is not None and self._speaker.cache is not None:
                self._speaker.cache.clear()
            with self._db() as db:
                db.clear_cache()
                db.compact()
            if self._analysis is not None:
                self._analysis.cache_cleared()
            with self._cache_lock:
                self._comments.clear()
                self._positions.clear()
            self._audio = OrderedDict()
        return self.cache_usage()

    def start_maintenance(self) -> None:
        """Ménage au démarrage, en tâche de fond : fichiers temporaires abandonnés, puis cache
        disque ramené sous sa taille."""
        threading.Thread(target=self._startup_maintenance, name="menage", daemon=True).start()

    def _startup_maintenance(self) -> None:
        try:
            if self._speaker is not None and self._speaker.cache is not None:
                self._speaker.cache.clean_partials()
            for folder in (engines_dir(), voices_dir()):
                remove_stale_staging(folder)
            self._apply_cache_budget()
        except Exception as exc:  # noqa: BLE001 — tâche de fond : l'application marche sans
            print(f"Ménage du cache : {exc}", file=sys.stderr)

    def _set_audio_limits(self, budget: CacheBudget) -> None:
        if self._speaker is not None and (cache := self._speaker.cache) is not None:
            cache.set_limits(budget.phrases_bytes, budget.comments_bytes)

    def _apply_cache_budget(self) -> None:
        """Ramène chaque usage du cache disque sous sa part."""
        with self._maintenance_lock:
            budget = CacheBudget(load_settings(self._settings_path).cache_mb)
            self._set_audio_limits(budget)
            if self._speaker is not None and self._speaker.cache is not None:
                self._speaker.cache.prune_all()
            with self._db() as db:
                db.prune_games(budget.games_bytes)
                db.prune_live(budget.live_bytes)
                db.compact()

    def _stored(self, kind: str, every: int) -> None:
        """Une analyse vient d'être gardée : élagage toutes les `every` fois, en tâche de fond."""
        self._unpruned[kind] += 1
        if self._unpruned[kind] >= every:
            self._unpruned[kind] = 0
            threading.Thread(target=self._background_prune, name="elagage", daemon=True).start()

    def _background_prune(self) -> None:
        try:
            self._apply_cache_budget()
        except Exception as exc:  # noqa: BLE001 — réessayé plus tard
            print(f"Élagage du cache : {exc}", file=sys.stderr)

    def shutdown(self) -> None:
        """Arrête les tâches de fond (fermeture de l'application)."""
        self._closing.set()
        self._update_wake.set()  # la boucle des mises à jour s'arrête
        self._recent.shutdown(1.0)
        self._preparer.shutdown(1.0)

    def set_coach_style(self, style: str) -> dict[str, Any]:
        """Change le style du commentaire (enregistré dans le fichier de paramètres)."""
        try:
            parsed = CoachStyle(style)
        except ValueError as exc:
            raise ValueError(f"Style inconnu : {style}") from exc
        update_settings(lambda s: s.with_style(parsed), self._settings_path)
        return self.get_settings()

    def test_coach(self, force: bool = False) -> dict[str, Any] | None:
        """Teste chaque modèle de la chaîne avec sa clé : `{checked_at, results, alerts}`
        (`alerts` : moteur principal ou 1er repli en panne, voir `chain_alerts`).

        Un petit appel par modèle, en parallèle (≈ 10 s au plus). Résultat gardé
        `COACH_CHECK_TTL_S` secondes, sauf `force` ; vidé quand une clé ou l'ordre change.
        `None` sans coach. Les clés ne sont jamais renvoyées.
        """
        if self._coach is None:
            return None
        with self._check_lock:  # un seul test à la fois ; les appels suivants lisent le cache
            now = time.monotonic()
            if not force and self._check and now - self._check[0] < COACH_CHECK_TTL_S:
                return self._check[1]
            token = self._check_token
            checks = self._coach.check()
            result = {
                "checked_at": datetime.now(UTC).isoformat(),
                "results": [check_to_dict(c) for c in checks],
                "alerts": chain_alerts(checks),
            }
            # Clé ou ordre changé pendant le test : ce résultat est déjà périmé, pas gardé.
            if token is self._check_token:
                self._check = (time.monotonic(), result)
        self._publish_checks(checks)
        return result

    def _publish_checks(self, checks: Sequence[ModelCheck]) -> ModelCheck | None:
        """État du coach (barre d'état) d'après un test ; renvoie le modèle en service."""
        # Modèle en service d'après le test : le privilégié est le premier qui a sa clé
        # (même règle que `Coach.preferred`), l'actif le premier qui a répondu.
        tried = [c for c in checks if c.kind != "no_key"]
        preferred = tried[0] if tried else None
        active = next((c for c in tried if c.ok), None)
        reason = None
        if preferred is not None and not preferred.ok:
            reason = f"{provider(preferred.provider).label} : {preferred.reason}"
        self._set_coach_status(
            coach_status_to_dict(
                (active.provider, active.model) if active else None,
                (preferred.provider, preferred.model) if preferred else None,
                reason or ("aucune clé API configurée" if preferred is None else None),
                "test",
            )
        )
        return active

    # --- Mises à jour (installation seulement) --------------------------------------------

    def start_update_check(self) -> bool:
        """Mises à jour : nouveautés de la version lancée (une fois), puis, si elles sont
        automatiques (`[update] auto`, ⚙ Paramètres), recherche 30 s après le démarrage et
        toutes les 30 min, jusqu'à une mise à jour installée (active au prochain lancement).
        État dans `state.update`. `False` hors installation (dépôt de développement) : aucun
        appel réseau."""
        from chess_analyzer import update

        root = update.installed_root()
        if root is None:
            return False
        threading.Thread(target=self._update_loop, args=(root,), name="update", daemon=True).start()
        return True

    def _update_loop(self, root: Path) -> None:
        from chess_analyzer import update

        running = update.running_release()
        try:
            notes = update.take_notes(root, running)
        except OSError as exc:  # disque plein… : les mises à jour continuent
            print(f"Nouveautés de la mise à jour : {exc}", file=sys.stderr)
            notes = None
        if notes is not None:
            self._set_update_status(notes.to_dict())
        delay: float = update.FIRST_CHECK_DELAY_S
        while True:
            # Réveillée tout de suite quand on recoche « Mises à jour automatiques ».
            self._update_wake.wait(delay)
            self._update_wake.clear()
            if self._closing.is_set():
                return
            delay = update.CHECK_INTERVAL_S
            if not load_settings(self._settings_path).auto_update:
                continue  # désactivées : seulement par le bouton de ⚙ Paramètres
            if self._check_update(root, running)["state"] == "ready":
                return

    def _check_update(self, root: Path, running: str | None) -> dict[str, Any]:
        """Cherche (et installe) une mise à jour, une recherche à la fois : une demande pendant
        la recherche automatique attend sa fin, puis cherche à son tour. Publie l'état utile ;
        ne lève jamais d'exception."""
        from chess_analyzer import update

        with self._update_cond:
            while self._update_busy:
                self._update_cond.wait()
            self._update_busy = True
        try:
            status = update.check_once(
                root,
                update.GitHub.default(),
                update.subprocess_runner,
                running,
                on_install=self._update_installing,
            ).to_dict()
        except Exception as exc:  # noqa: BLE001 — affiché, jamais levé
            status = update.Status("error", f"Mise à jour impossible : {exc}").to_dict()
        finally:
            with self._update_cond:
                self._update_busy = False
                self._update_cond.notify_all()
        # « À jour » n'est pas affiché dans la barre d'état (il masquerait les nouveautés de la
        # version lancée) ; il remplace seulement un souci ou une installation en cours.
        previous = (self._update_status or {}).get("state")
        if status["state"] != "up_to_date" or previous in ("error", "tests_failed", "installing"):
            self._set_update_status(status)
        return status

    def _update_installing(self, sha: str) -> None:
        """Nouvelle version trouvée : son installation prend une à quelques minutes."""
        self._set_update_status(
            {
                "state": "installing",
                "message": "Nouvelle version trouvée : installation en cours…",
                "current": sha[:7],
                "titles": [],
            }
        )

    def check_updates(self) -> dict[str, Any]:
        """Bouton « Rechercher les mises à jour » de ⚙ Paramètres : cherche tout de suite et
        installe la version trouvée (active au prochain lancement, ou par Redémarrer), même si
        les mises à jour automatiques sont coupées. Répond à la fin de la recherche (et de
        l'installation) : section « Mises à jour » de ⚙ Paramètres, avec `result` = état."""
        from chess_analyzer import update

        root = update.installed_root()
        if root is None:
            raise RuntimeError(
                "Les mises à jour ne concernent que l'application installée "
                "(ici : dépôt de développement)."
            )
        result = self._check_update(root, update.running_release())
        return {**self._update_info(), "result": result}

    def set_auto_update(self, enabled: bool) -> dict[str, Any]:
        """Active ou coupe les mises à jour automatiques (⚙ Paramètres). Réactivées : recherche
        tout de suite, sans attendre la suivante (30 min)."""
        settings = update_settings(
            lambda s: replace(s, auto_update=bool(enabled)), self._settings_path
        )
        if settings.auto_update:
            self._update_wake.set()
        return self.get_settings()

    def _update_info(self, settings: Settings | None = None) -> dict[str, Any]:
        """Section « Mises à jour » de ⚙ Paramètres : version, réglage, dernière recherche
        (ISO, UTC) et dernier état publié."""
        from chess_analyzer import update

        settings = settings or load_settings(self._settings_path)
        root = update.installed_root()
        last = update.load_state(root).get("last_check") if root is not None else None
        return {
            "installed": root is not None,
            "auto": settings.auto_update,
            "version": update.version_text(),
            "last_check": last if isinstance(last, str) else None,
            "status": self._update_status,
        }

    def _set_update_status(self, status: dict[str, Any]) -> None:
        self._update_status = status
        self._publish("update", status)

    def update_status(self) -> dict[str, Any] | None:
        """Dernier état de la mise à jour (barre d'état), `None` si rien à signaler."""
        return self._update_status

    def app_info(self) -> dict[str, Any]:
        """Version affichée dans l'aide : « v1.0.1 (commit a1b2c3d du 30/11/2026) »."""
        from chess_analyzer import PROJECT_URL, update

        return {"version": update.version_text(), "url": PROJECT_URL}

    def restart_app(self) -> bool:
        """Relance l'application (version installée par la mise à jour) et ferme celle-ci.

        Le redémarrage part d'un autre thread, un peu après : pywebview renvoie la réponse de
        cet appel au JavaScript ; si la fenêtre était déjà fermée, il l'attendrait pour
        toujours et l'ancien processus ne se terminerait jamais (vu en vraie fenêtre).
        """
        if self._restart is None:
            raise RuntimeError("Redémarrage impossible ici : relance l'application à la main.")
        timer = threading.Timer(RESTART_DELAY_S, self._restart)
        timer.daemon = True
        timer.start()
        return True

    def coach_status(self) -> dict[str, Any] | None:
        """Dernier état connu du coach (barre d'état), `None` avant le premier test."""
        return self._coach_status

    def start_coach_check(self) -> bool:
        """Teste la chaîne en arrière-plan (au démarrage) ; le résultat arrive dans
        `state.coach`. `False` sans coach."""
        if self._coach is None:
            return False
        threading.Thread(target=self._startup_check, name="coach-check", daemon=True).start()
        return True

    def _startup_check(self) -> None:
        """Le moins d'appels possible (`Coach.check_main`). Ce résultat partiel n'est pas
        gardé : ⚙ Paramètres fait son propre test de toute la chaîne."""
        assert self._coach is not None
        try:
            self._coach.preload_if_preferred()
            with self._check_lock:
                checks = self._coach.check_main()
            active = self._publish_checks(checks)
            if active is not None and active.provider != checks[0].provider:
                # Coach en repli : litellm sera prêt pour le 1er commentaire.
                self._coach.preload_for(CoachModel(active.provider, active.model))
        except Exception as exc:  # noqa: BLE001 — affiché dans la barre d'état, jamais levé
            self._set_coach_status(coach_status_to_dict(None, None, str(exc), "test"))

    def _set_coach_status(self, status: dict[str, Any]) -> None:
        self._coach_status = status
        self._publish("coach", status)

    def set_coach_models(self, models: Sequence[str]) -> dict[str, Any]:
        """Change l'ordre d'essai de la chaîne : `models` = les modèles actuels, réordonnés.

        Enregistré dans le fichier de paramètres et appliqué tout de suite au coach.
        """

        def reorder(current: Settings) -> Settings:
            chain = {m.model: m for m in current.coach_models}
            if sorted(models) != sorted(chain):
                raise ValueError("Ordre invalide : il faut tous les modèles de la chaîne, une fois")
            return current.with_models([chain[m] for m in models])

        settings = update_settings(reorder, self._settings_path)
        if self._coach is not None:
            self._coach.models = settings.coach_models
        self._check, self._check_token = None, object()  # autre chaîne : à retester
        return self.get_settings()

    def set_claude(self, changes: dict[str, Any]) -> dict[str, Any]:
        """Change le modèle (`model`, tous les maillons Claude de la chaîne) et / ou l'effort
        (`effort`) de Claude ; enregistré et appliqué tout de suite aux commentaires suivants.

        Les commentaires déjà faits sont gardés. Le test des clés est toujours fait en effort
        faible : seul un changement de modèle le rend périmé.
        """
        model, effort = changes.get("model"), changes.get("effort")
        if model is not None and not isinstance(model, str):
            raise ValueError(f"Modèle Claude inconnu : {model}")
        if effort is not None and not isinstance(effort, str):
            raise ValueError(f"Effort inconnu : {effort}")
        before = load_settings(self._settings_path).coach_models
        settings = update_settings(lambda s: s.with_claude(model, effort), self._settings_path)
        if self._coach is not None:
            self._coach.models = settings.coach_models
            self._coach.effort = settings.claude_effort
        if settings.coach_models != before:
            self._check, self._check_token = None, object()  # autre modèle : à retester
        return self.get_settings()

    def set_api_key(self, provider_id: str, key: str) -> dict[str, Any]:
        """Enregistre (ou efface, si vide) la clé d'un fournisseur ; renvoie seulement son état."""
        if self._keys is None:
            raise RuntimeError("Trousseau indisponible")
        if not provider(provider_id).needs_key:  # ValueError si fournisseur inconnu
            raise ValueError(f"{provider(provider_id).label} n'a pas de clé API")
        self._keys.set(provider_id, key or "")
        self._check, self._check_token = None, object()  # clé changée : à retester
        return {"provider": provider_id, "configured": self._keys.has(provider_id)}

    def set_background_paused(self, paused: bool) -> dict[str, Any]:
        """Met en pause ou relance l'analyse d'arrière-plan ; renvoie son état."""
        if self._analysis is None:
            raise RuntimeError("Analyse indisponible")
        self._recent.set_paused(bool(paused))
        self._analysis.set_paused(bool(paused))
        return self._analysis.status()

    def background_status(self) -> dict[str, Any] | None:
        """État de l'analyse d'arrière-plan (`None` si l'analyse est désactivée)."""
        return self._analysis.status() if self._analysis else None

    # --- Synchronisation ----------------------------------------------------------------

    def sync(self, accounts: Iterable[dict[str, str]]) -> dict[str, Any]:
        """Met à jour les comptes `[{site, username}, …]` depuis les sites.

        Publie la progression dans `sync` : `{running, report}` après chaque lot, puis
        `{running: False, …}` à la fin. Renvoie `{cancelled, reports}`.
        """
        targets = [(_parse_site(a["site"]), a["username"].strip()) for a in accounts]
        if any(not username for _, username in targets):
            raise ValueError("Pseudo vide")
        if not self._sync_lock.acquire(blocking=False):
            raise RuntimeError("Une mise à jour est déjà en cours")
        self._cancel.clear()
        sources: Sequence[GameSource] = ()
        try:
            sources = self._sources_factory()
            self._publish("sync", {"running": True, "report": None})

            def progress(report: SyncReport) -> None:
                # Analyse des parties dès leur arrivée, sans attendre les autres comptes. Les
                # dernières ne sont connues qu'à la fin du compte (Chess.com envoie les plus
                # anciennes d'abord).
                if report.added and self._analysis is not None:
                    self._analysis.wake()
                if report.completed:
                    self._refresh_recent()
                self._publish("sync", {"running": True, "report": sync_report_to_dict(report)})

            with self._db() as db:
                synchronizer = Synchronizer(db, sources)
                try:
                    reports = synchronizer.sync_all(
                        targets, on_progress=progress, should_stop=self._cancel.is_set
                    )
                    result = {
                        "cancelled": False,
                        "reports": [sync_report_to_dict(r) for r in reports],
                    }
                except SyncCancelled as exc:
                    result = {"cancelled": True, "reports": [sync_report_to_dict(exc.report)]}
            self._publish("sync", {"running": False, **result})
            if self._analysis is not None:
                self._analysis.wake()  # nouvelles parties à analyser en arrière-plan
            return result
        except BaseException:
            self._publish("sync", {"running": False, "cancelled": False, "reports": []})
            raise
        finally:
            for source in sources:
                close = getattr(source, "close", None)
                if close:
                    close()
            self._sync_lock.release()
            self._refresh_recent()  # hors ligne, annulée… : la dernière partie connue

    def cancel_sync(self) -> None:
        """Demande l'arrêt de la synchronisation en cours (les parties reçues sont gardées)."""
        self._cancel.set()
