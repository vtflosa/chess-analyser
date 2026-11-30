"""API appelée depuis le JavaScript (`pywebview.api.<méthode>()`).

Chaque appel s'exécute dans son propre thread (pywebview) : on ouvre donc une
`GameDatabase` par appel. Une seule synchronisation à la fois ; sa progression est
publiée via `publish("sync", …)`, branché sur `window.state` par `app.py`.

Cette couche ne fait que convertir : la logique est dans `storage/`, `sources/` et
`ui/game_view.py`. Une exception levée ici devient une promesse rejetée en JS ; les
messages sont en français.
"""

import base64
import os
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
from chess_analyzer.coach.claude_code import find_claude
from chess_analyzer.coach.ideas import text_for
from chess_analyzer.coach.llm_client import Coach, CoachError
from chess_analyzer.coach.prompt import build_request
from chess_analyzer.coach.standard import (
    STANDARD_LABEL,
    STANDARD_PROVIDER,
    all_standard_texts,
    standard_comment_for,
)
from chess_analyzer.config.secrets import PROVIDERS, KeyStore, provider
from chess_analyzer.config.settings import (
    ARROW_MODES,
    LIVE_MAX_LINES,
    LIVE_TIME_CHOICES,
    Settings,
    cpu_count,
    load_settings,
    update_settings,
)
from chess_analyzer.models import (
    CoachStyle,
    GameAnalysis,
    GameMeta,
    MoveEval,
    Player,
    Site,
    SpeechEngine,
    SyncReport,
)
from chess_analyzer.sources.base import GameSource
from chess_analyzer.speech.tts import EDGE_VOICES, Speaker, edge_available
from chess_analyzer.speech.voices import PIPER_VOICES, installed_voice
from chess_analyzer.storage.database import GameDatabase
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
# Commentaire remplacé par la phrase du coup quand l'IA ne répond pas.
FALLBACK_LABEL = "Phrase du coup (IA indisponible)"
# edge-tts fait partie des dépendances : réinstaller le paquet s'il manque.
EDGE_INSTALL_HINT = 'pip install -e "."'
SourcesFactory = Callable[[], Sequence[GameSource]]
CommentKey = tuple[Site, str, int, CoachStyle, str | None]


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


def _parse_site(site: str) -> Site:
    try:
        return Site(site)
    except ValueError as exc:
        raise ValueError(f"Site inconnu : {site}") from exc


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
        self._llm_down: dict[tuple[Site, str], str] = {}
        self._update_status: dict[str, Any] | None = None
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
        # Commentaires (et voix) des fautes du joueur préparés en tâche de fond.
        self._preparer = CommentPreparer(self._comment, self._background_audio, self._publish)
        # Un verrou par commentaire : la tâche de fond et une demande de l'utilisateur ne
        # demandent jamais deux fois le même commentaire au LLM.
        self._comment_locks: dict[CommentKey, threading.Lock] = {}
        self._check_lock = threading.Lock()
        self._check: tuple[float, dict[str, Any]] | None = None  # (instant, résultat)
        # Modèle du coach en service (barre d'état), publié dans `state.coach`.
        self._coach_status: dict[str, Any] | None = None
        # Analyse en direct de la position affichée (son propre moteur) ; résultats finaux
        # gardés par (FEN, Chess960, temps, lignes).
        self._live = live
        self._positions: OrderedDict[tuple[str, bool, int, int], dict[str, Any]] = OrderedDict()
        if live is not None:
            live.bind(self._live_update, self._live_busy, self._live_error)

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
        with self._cache_lock:
            previous = self._analyses.get((parsed_site, game_id))
            self._analyses[(parsed_site, game_id)] = (analysis, game.meta, chess960)
            self._analyses.move_to_end((parsed_site, game_id))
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
            self._forget_game(parsed_site, game_id, keep=unchanged)
        return {"site": site, "game_id": game_id} | analysis_view(analysis, chess960, game.meta)

    def _forget_game(self, site: Site, game_id: str, keep: set[int] | None = None) -> None:
        """Oublie les commentaires d'une partie et leurs verrous (sous `_cache_lock`).

        `keep` : demi-coups dont le commentaire reste valable (coup inchangé après une
        réanalyse). Un commentaire en cours de calcul pour l'ancienne analyse ne sera pas mis
        en cache (voir `_compute_comment`) : retirer son verrou ne risque pas de doublon.
        """
        keep = keep or set()
        for key in [k for k in self._comments if k[:2] == (site, game_id) and k[2] not in keep]:
            del self._comments[key]
        for key in [k for k in self._comment_locks if k[:2] == (site, game_id)]:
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
        if cached is not None:
            self._live.stop()
            self._publish("live", cached)
            return
        self._live.request(fen, bool(chess960))

    def live_stop(self) -> None:
        """Arrête l'analyse en direct (retour à la liste des parties)."""
        if self._live is not None:
            self._live.stop()

    def _live_payload(self, update: LiveUpdate) -> dict[str, Any]:
        settings = self._live.settings if self._live else None
        arrows = max(1, len(update.analysis.lines))
        return {
            "fen": update.fen,
            "engine": update.analysis.engine_name,
            "depth": update.analysis.depth,
            "nps": update.nps,
            "elapsed_s": round(update.elapsed_s, 1),
            "time_s": settings.time_s if settings else None,
            "done": update.done,
            "error": None,
            "view": position_view(update.analysis, update.chess960, arrows),
        }

    def _live_update(self, update: LiveUpdate) -> None:
        payload = self._live_payload(update)
        if update.done and self._live is not None:
            settings = self._live.settings
            key = (update.fen, update.chess960, settings.time_s, settings.lines)
            with self._cache_lock:
                self._positions[key] = payload
                while len(self._positions) > KEPT_POSITIONS:
                    self._positions.popitem(last=False)
        self._publish("live", payload)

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
    ) -> dict[str, Any]:
        """Un seul calcul à la fois par commentaire (tâche de fond ou utilisateur)."""
        key = self._comment_key(site, game_id, ply, viewer)
        with self._cache_lock:
            lock = self._comment_locks.setdefault(key, threading.Lock())
        with lock:  # si la tâche de fond le génère déjà, on attend son résultat (en cache)
            return self._compute_comment(key, retry)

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

    def _compute_comment(self, key: CommentKey, retry: bool = False) -> dict[str, Any]:
        """Commentaire d'un demi-coup d'une partie analysée (mis en cache).

        Coup théorique, meilleur, très bien ou bon coup : la phrase du coup (`provider` =
        "standard", sans appel au LLM). Sinon, le coach LLM ; s'il ne répond pas (quota, clé,
        réseau, pas de coach), la phrase du coup le remplace et la partie est notée « IA
        indisponible » : les coups suivants prennent la phrase sans rappeler le LLM, jusqu'à
        un nouvel essai demandé (`retry`, clic sur 💬).
        """
        parsed_site, game_id, ply, style, viewer = key
        game = (parsed_site, game_id)
        with self._cache_lock:
            cached = self._comments.get(key)
            kept = self._analyses.get(game)
        if cached and not (retry and cached.get("retry")):
            return cached
        if kept is None:
            raise LookupError("Analyse de la partie introuvable : rouvre la partie.")
        analysis, meta, chess960 = kept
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
        elif self._coach is None:
            result = self._sentence_comment(analysis, ply, viewer, chess960, "aucun coach")
        elif game in self._llm_down and not retry:
            reason = self._llm_down[game]
            result = self._sentence_comment(analysis, ply, viewer, chess960, reason)
        else:
            request = build_request(analysis, ply, meta, style, chess960, viewer)
            preferred = self._coach.preferred()
            pref = (preferred.provider, preferred.model) if preferred else None
            try:
                response = self._coach.comment(request)
            except CoachError as exc:
                self._set_coach_status(coach_status_to_dict(None, pref, str(exc), "comment"))
                with self._cache_lock:
                    self._llm_down[game] = str(exc)
                result = self._sentence_comment(analysis, ply, viewer, chess960, str(exc))
                with self._cache_lock:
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
        with self._cache_lock:
            # Partie réanalysée pendant l'appel au LLM : ce commentaire porte sur l'ancienne
            # analyse, il est renvoyé mais pas gardé.
            current = self._analyses.get((parsed_site, game_id))
            if current is not None and current[0] is analysis:
                self._comments[key] = result
        return result

    # --- Lecture à voix haute --------------------------------------------------------------

    def speak(self, site: str, game_id: str, ply: int, viewer: str | None = None) -> dict[str, Any]:
        """Audio du commentaire (demande de l'utilisateur : passe avant la tâche de fond)."""
        with self._preparer.priority():
            return self._speak(site, game_id, int(ply), viewer)

    def prepare_comments(self, site: str, game_id: str, color: str) -> dict[str, Any]:
        """Prépare en tâche de fond commentaires et voix de **tous les coups** du camp `color`.

        Chaque coup de « white » ou « black » (le joueur du compte, jamais l'adversaire), dans
        l'ordre de la partie : la phrase du coup (théorique, meilleur, très bien, bon) ou le
        commentaire du coach (fautes, brillant, excellent, forcé ; la phrase en repli), puis sa
        voix. Le JS lit le commentaire en arrivant sur le coup. Remplace la préparation en
        cours. Progression publiée dans `comments`. Renvoie `{plies}` : les demi-coups visés.
        """
        if color not in ("white", "black"):
            raise ValueError(f"Couleur inconnue : {color}")
        with self._cache_lock:
            kept = self._analyses.get((_parse_site(site), game_id))
        if kept is None:
            raise LookupError("Analyse de la partie introuvable : rouvre la partie.")
        plies = [m.ply for m in kept[0].report.moves if m.is_white == (color == "white")]
        with self._cache_lock:
            self._viewers[(_parse_site(site), game_id)] = color
        self._preparer.start(site, game_id, plies)
        return {"plies": plies}

    def stop_comments(self) -> None:
        """Arrête la préparation en tâche de fond (retour à la liste) ; le prêt reste en cache."""
        self._preparer.stop()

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
            cached = self._audio.get(key)
            if cached:
                self._audio.move_to_end(key)
                return cached
            self._speaker.update(speech)
            self._speaker.on_download = self._download_progress(speech.piper_voice)
            try:
                # Phrase générale fixe : gardée pour toujours (pré-générée au démarrage) ;
                # phrase propre au coup : dossier des phrases, réutilisées d'une partie à
                # l'autre ; commentaire de l'IA : cache des commentaires.
                keep = comment["text"] in self._general_texts
                phrase = not keep and comment.get("provider") == STANDARD_PROVIDER
                audio = self._speaker.speak(comment["text"], keep=keep, phrase=phrase)
            finally:
                self._publish("speech", {"status": "idle"})
            encoded = base64.b64encode(audio.data).decode("ascii")
            result = {
                "audio": f"data:{audio.mime_type};base64,{encoded}",
                "engine": str(audio.engine),
                "voice": audio.voice,
                "note": audio.note,
            }
            if audio.note is None:  # un repli n'est pas gardé : on réessaiera le bon moteur
                self._audio[key] = result
                while len(self._audio) > KEPT_AUDIO:
                    self._audio.popitem(last=False)
        return result

    def _download_progress(self, voice: str) -> Callable[[int, int | None], None]:
        last = -1

        def progress(received: int, total: int | None) -> None:
            nonlocal last
            percent = received * 100 // total if total else -1
            if percent != last:  # au plus ≈ 100 publications par voix
                last = percent
                self._publish(
                    "speech",
                    {"status": "downloading", "voice": voice, "received": received, "total": total},
                )

        return progress

    # --- Paramètres ----------------------------------------------------------------------

    def get_settings(self) -> dict[str, Any]:
        """Paramètres affichables. Les clés API ne sont **jamais** renvoyées, seulement leur état."""
        settings = load_settings(self._settings_path)
        chain = [m.provider for m in settings.coach_models]
        return {
            "coach_style": str(settings.coach_style),
            "styles": [{"value": str(s), "label": s.label} for s in CoachStyle],
            "models": [{"provider": m.provider, "model": m.model} for m in settings.coach_models],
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
                self._speaker.prepare(all_standard_texts(), speech, lock=self._speech_lock)
            except Exception as exc:  # noqa: BLE001 — tâche de fond : la lecture à la demande reste possible
                print(f"Audio des phrases standards : {exc}", file=sys.stderr)
            with self._prepare_lock:
                if not self._prepare_again:
                    self._prepare_thread = None
                    return
                self._prepare_again = False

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
            checks = self._coach.check()
            result = {
                "checked_at": datetime.now(UTC).isoformat(),
                "results": [check_to_dict(c) for c in checks],
                "alerts": chain_alerts(checks),
            }
            self._check = (time.monotonic(), result)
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
        return result

    # --- Mises à jour automatiques (installation seulement) ------------------------------

    def start_update_check(self) -> bool:
        """Mises à jour automatiques : nouveautés de la version lancée (une fois), puis
        recherche 30 s après le démarrage et toutes les 30 min, jusqu'à une mise à jour
        installée (active au prochain lancement). État dans `state.update`. `False` hors
        installation (dépôt de développement) : aucun appel réseau."""
        from chess_analyzer import update

        root = update.installed_root()
        if root is None:
            return False
        threading.Thread(target=self._update_loop, args=(root,), name="update", daemon=True).start()
        return True

    def _update_loop(self, root: Path) -> None:
        from chess_analyzer import update

        running = update.running_release()
        notes = update.take_notes(root, running)
        if notes is not None:
            self._set_update_status(notes.to_dict())
        time.sleep(update.FIRST_CHECK_DELAY_S)
        while True:
            try:
                status = update.check_once(
                    root, update.GitHub.default(), update.subprocess_runner, running
                )
            except Exception as exc:  # noqa: BLE001 — affiché dans la barre d'état, jamais levé
                status = update.Status("error", f"Mise à jour impossible : {exc}")
            if status.state != "up_to_date":
                self._set_update_status(status.to_dict())
            if status.state == "ready":
                return
            time.sleep(update.CHECK_INTERVAL_S)

    def _set_update_status(self, status: dict[str, Any]) -> None:
        self._update_status = status
        self._publish("update", status)

    def update_status(self) -> dict[str, Any] | None:
        """Dernier état de la mise à jour (barre d'état), `None` si rien à signaler."""
        return self._update_status

    def app_info(self) -> dict[str, Any]:
        """Version affichée dans l'aide : « v0.1.0 (commit a1b2c3d du 30/11/2026) »."""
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
        try:
            self.test_coach()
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
        self._check = None  # autre chaîne : à retester
        return self.get_settings()

    def set_api_key(self, provider_id: str, key: str) -> dict[str, Any]:
        """Enregistre (ou efface, si vide) la clé d'un fournisseur ; renvoie seulement son état."""
        if self._keys is None:
            raise RuntimeError("Trousseau indisponible")
        if not provider(provider_id).needs_key:  # ValueError si fournisseur inconnu
            raise ValueError(f"{provider(provider_id).label} n'a pas de clé API")
        self._keys.set(provider_id, key or "")
        self._check = None  # clé changée : à retester
        return {"provider": provider_id, "configured": self._keys.has(provider_id)}

    def set_background_paused(self, paused: bool) -> dict[str, Any]:
        """Met en pause ou relance l'analyse d'arrière-plan ; renvoie son état."""
        if self._analysis is None:
            raise RuntimeError("Analyse indisponible")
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
        sources = self._sources_factory()
        try:
            self._publish("sync", {"running": True, "report": None})

            def progress(report: SyncReport) -> None:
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

    def cancel_sync(self) -> None:
        """Demande l'arrêt de la synchronisation en cours (les parties reçues sont gardées)."""
        self._cancel.set()
