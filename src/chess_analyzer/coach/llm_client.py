"""Appel du LLM avec une chaîne de modèles et un repli automatique.

`Coach.comment(request)` essaie les modèles de la chaîne dans l'ordre (par défaut Claude Code
→ Claude par clé API → Gemini → Groq) : un fournisseur sans clé API (ou Claude Code non
installé) est sauté, une erreur (quota 429, clé
refusée, délai, panne) fait passer au suivant. Le texte est nettoyé pour la lecture à voix
haute (pas de markdown).

`Coach` ne dépend pas de litellm : il passe par un `LLMClient`. `LiteLLMClient` (le vrai)
importe litellm au premier appel seulement (≈ 5 s d'import) et traduit ses exceptions en
`ProviderError`. Claude Code (abonnement, sans clé) passe par `claude_code.ClaudeCodeClient`.

Test manuel (analyse la partie avec Stockfish, puis commente un demi-coup) :

    python -m chess_analyzer.coach.llm_client --last <pseudo> --ply 9 [--style short] [--dry-run]
"""

import argparse
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, wait
from functools import partial
from typing import Any, Protocol, TypeVar

from chess_analyzer.config.secrets import CLAUDE_CODE, KeyStore, provider
from chess_analyzer.config.settings import DEFAULT_CLAUDE_EFFORT
from chess_analyzer.models import (
    CoachModel,
    CoachRequest,
    CoachResponse,
    CoachStyle,
    ModelCheck,
)

# Commentaire (choix de Florian) : chaque modèle a QUICK_TIMEOUT_S pour répondre, sinon on
# lance le suivant **sans abandonner** l'appel lent (le premier qui répond l'emporte). Si
# aucun n'a répondu après le dernier, on attend encore jusqu'à DEFAULT_TIMEOUT_S. Mesuré
# (28/11/2026) : Groq < 1,5 s, Gemini lite 0,9 à 4,4 s.
QUICK_TIMEOUT_S = 6.0
DEFAULT_TIMEOUT_S = 30.0
# Test des clés (⚙ Paramètres) : un modèle qui marche répond en moins d'une seconde ; au-delà
# de 4 s il est déclaré « délai dépassé » (choix de Florian), les autres s'affichent quand même.
CHECK_TIMEOUT_S = 4.0
# Claude Code : une commande locale à démarrer (Node, connexion au compte) avant le modèle.
# Mesuré à chaud : 2 à 2,5 s pour « OK » ; au lancement de l'application (claude démarré à
# froid pendant que Stockfish, la voix et la préparation des parties démarrent aussi), il
# dépassait 4 s et le coach était déclaré « délai dépassé » alors qu'il marchait (07/12/2026).
# Ce test ne coûte aucun quota : on l'attend plus longtemps.
CLAUDE_CODE_CHECK_TIMEOUT_S = 15.0
CHECK_PROMPT = [{"role": "user", "content": "Réponds juste : OK"}]
CHECK_DETAIL_MAX = 300
# Processus de test à part : temps en plus pour démarrer Python et importer litellm (≈ 3 s).
REMOTE_START_S = 10.0
# Moteurs testés au démarrage : le principal et le 1er repli.
MAIN_ENGINES = 2
# Large : certains modèles (Gemini récents, gpt-oss) « réfléchissent » sur ce budget.
MAX_TOKENS = 2048
TEMPERATURE = 0.4
# Claude : modèle et effort choisis dans ⚙ Paramètres (`config/settings.py`, Sonnet low par
# défaut), les mêmes par l'abonnement (Claude Code) et par clé API. Les Claude récents refusent
# une température autre que celle par défaut : elle ne leur est pas envoyée.
# Test des clés : toujours en effort faible, quel que soit le réglage. Il vérifie que le modèle
# répond, pas la qualité du commentaire ; un effort élevé le ferait déclarer « délai dépassé ».
CHECK_EFFORT = "low"

KIND_LABELS = {
    "rate_limit": "quota dépassé",
    "auth": "clé refusée",
    "timeout": "délai dépassé",
    "unavailable": "service indisponible",
    "connection": "connexion impossible",
    "bad_request": "requête refusée",
    "billing": "abonnement ou crédit requis",
    "empty": "réponse vide",
    "not_installed": "Claude Code non installé",
    "other": "erreur",
}


# Claude Code n'a pas de clé : ses erreurs disent quoi faire (messages vérifiés le 29/11/2026 :
# « Not logged in · Please run /login », « You've hit your 5-hour limit · resets 2pm »).
CLAUDE_CODE_LABELS = {
    "auth": "connexion à refaire : lance claude dans un terminal, puis /login",
    "rate_limit": "limite de l'abonnement atteinte",
    "billing": "modèle hors abonnement (crédits d'utilisation requis) : choisis-en un autre dans ⚙",
    "not_installed": "non installé",
}
_RESET = re.compile(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)", re.IGNORECASE)


def failure_reason(provider_id: str, kind: str, message: str = "") -> str:
    """Raison d'un échec en français, pour l'interface (heure de reprise de l'abonnement)."""
    if provider_id != CLAUDE_CODE or kind not in CLAUDE_CODE_LABELS:
        return KIND_LABELS.get(kind, kind)
    reason = CLAUDE_CODE_LABELS[kind]
    if kind == "rate_limit" and (match := _RESET.search(message)):
        hour = int(match[1]) % 12 + (12 if match[3].lower() == "pm" else 0)
        reason += f" (reprise à {hour} h{f' {match[2]}' if match[2] else ''})"
    return reason


# Test de modèles dans un autre processus : `(modèles, délai) -> résultats, dans l'ordre`.
RemoteCheck = Callable[[Sequence[CoachModel], float], list[ModelCheck]]


class ProviderError(Exception):
    """Échec d'un appel à un fournisseur ; `kind` est une clé de `KIND_LABELS`."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class CoachError(Exception):
    """Aucun modèle de la chaîne n'a pu répondre (message en français, pour l'interface)."""


class LLMClient(Protocol):
    """Appel d'un modèle ; lève `ProviderError` en cas d'échec.

    `effort` : effort de réflexion des modèles Claude (ignoré par les autres).
    """

    def complete(
        self,
        messages: list[dict[str, str]],
        model: str,
        api_key: str,
        timeout: float,
        effort: str = DEFAULT_CLAUDE_EFFORT,
    ) -> str: ...


def model_params(model: str, effort: str = DEFAULT_CLAUDE_EFFORT) -> dict[str, Any]:
    """Réglages propres au modèle : effort pour Claude (pas de température), sinon température."""
    if model.startswith("anthropic/"):
        return {"reasoning_effort": effort}  # litellm → output_config.effort
    return {"temperature": TEMPERATURE}


T = TypeVar("T")

# litellm télécharge à chaque import, depuis GitHub, une table de prix dont on ne se sert pas :
# la copie livrée avec le paquet suffit (une connexion et ≈ 50 Mo de moins).
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")


def preload() -> None:
    """Importe litellm (≈ 3 s, ≈ 250 Mo) : seulement quand un modèle en a besoin."""
    import litellm  # noqa: F401


def litellm_loaded() -> bool:
    """litellm est-il déjà importé (ou en cours d'import) dans ce processus ?"""
    return "litellm" in sys.modules


def _in_thread(call: Callable[[], T]) -> Future[T]:
    """Lance `call` dans un thread qui n'empêche pas l'application de se fermer.

    Ceux de `ThreadPoolExecutor` sont attendus à la sortie de Python : fermer la fenêtre
    pendant un appel lent laissait le processus vivant jusqu'à sa réponse (30 s au plus).
    """
    future: Future[T] = Future()

    def run() -> None:
        try:
            result = call()
        except BaseException as exc:  # noqa: BLE001 — transmise par le Future
            future.set_exception(exc)
        else:
            future.set_result(result)

    threading.Thread(target=run, name="coach", daemon=True).start()
    return future


class LiteLLMClient:
    """Client réel, via litellm (import différé : il est lent)."""

    def complete(
        self,
        messages: list[dict[str, str]],
        model: str,
        api_key: str,
        timeout: float,
        effort: str = DEFAULT_CLAUDE_EFFORT,
    ) -> str:
        import litellm

        errors: list[tuple[type[Exception], str]] = [
            (litellm.RateLimitError, "rate_limit"),
            (litellm.AuthenticationError, "auth"),
            (litellm.Timeout, "timeout"),
            (litellm.ServiceUnavailableError, "unavailable"),
            (litellm.InternalServerError, "unavailable"),
            (litellm.APIConnectionError, "connection"),
            (litellm.BadRequestError, "bad_request"),
            (litellm.NotFoundError, "bad_request"),
        ]
        try:
            response: Any = litellm.completion(
                model=model,
                messages=messages,
                api_key=api_key,
                timeout=timeout,
                num_retries=0,  # le repli se fait sur le modèle suivant
                max_tokens=MAX_TOKENS,
                **model_params(model, effort),
            )
        except Exception as exc:
            # 402 : clé valide mais compte sans forfait ni crédit (ex. Mistral sans
            # abonnement, « billing_no_api_budget_configured »).
            if getattr(exc, "status_code", None) == 402:
                raise ProviderError("billing", str(exc)) from exc
            for exc_type, kind in errors:
                if isinstance(exc, exc_type):
                    raise ProviderError(kind, str(exc)) from exc
            if isinstance(exc, litellm.exceptions.APIError | litellm.exceptions.OpenAIError):
                raise ProviderError("other", str(exc)) from exc
            raise
        text = response.choices[0].message.content
        if not text or not text.strip():
            raise ProviderError("empty", "réponse vide")
        return str(text)


_MARKDOWN = [
    # Apostrophe tapée en accent grave ou aigu entre deux lettres (« C`est ») : sans ça, le
    # nettoyage du code markdown donnait « C est » (vu avec Gemini, comparaison du 28/11/2026).
    (re.compile(r"(?<=\w)[`´](?=\w)"), "'"),
    # Apostrophe remplacée par une espace (« C est », « d ailleurs », « qu il » : Gemini lite,
    # une réponse sur trois, comparaison v4 du 28/11/2026). Seulement devant les mots qui
    # suivent d'ordinaire une élision, et pas après « colonne », « case », « rangée », « en » ou
    # un nom de pièce (« la colonne d est ouverte », « le pion c est pris »).
    (
        re.compile(
            r"(?<![Cc]olonne )(?<![Cc]ase )(?<![Rr]angée )(?<!\ben )(?<![Pp]ion )(?<![Ff]ou )"
            r"(?<![Tt]our )(?<![Dd]ame )(?<![Rr]oi )(?<![Cc]avalier )"
            r"\b([CcDdJjLlMmNnSsTt]|[Qq]u|[Jj]usqu|[Ll]orsqu|[Pp]uisqu) "
            r"(?=(?:est|était|étaient|ai|avait|avais|aurait|il|ils|elle|elles|on|un|une"
            r"|en|y|autre|autres|avantage|adversaire|attaque|ailleurs|échange|échec|échiquier"
            r"|idée|instant|ouverture|occasion|habitude|abord|accord|ici|à|erreur"
            r"|imprécision|équilibre|issue|immense|important|importante|aide|essentiel)\b)"
        ),
        r"\1'",
    ),
    (re.compile(r"[*_`#]+"), ""),  # gras, italique, code, titres
    (re.compile(r"^\s*(?:[-•]|\d+\.)\s+", re.MULTILINE), ""),  # puces et listes numérotées
    (re.compile(r"\s+"), " "),  # retours à la ligne et espaces multiples
]


def clean_text(text: str) -> str:
    """Texte prêt à être lu à voix haute : sans markdown, sur une seule ligne."""
    for pattern, replacement in _MARKDOWN:
        text = pattern.sub(replacement, text)
    return text.strip()


class Coach:
    """Commente un coup avec le premier modèle disponible de la chaîne."""

    def __init__(
        self,
        models: Sequence[CoachModel],
        keys: KeyStore,
        client: LLMClient | None = None,
        timeout: float = DEFAULT_TIMEOUT_S,
        quick_timeout: float = QUICK_TIMEOUT_S,
        claude_code: Any = None,
        remote_check: RemoteCheck | None = None,
        loader: Callable[[], None] = preload,
        effort: str = DEFAULT_CLAUDE_EFFORT,
    ) -> None:
        """`claude_code` : client de Claude Code (`ClaudeCodeClient` par défaut), avec
        `available()` ; les autres fournisseurs passent par `client` (litellm par défaut).
        `remote_check` : test de modèles dans un processus à part (`check_worker.run`) ;
        `loader` : import de litellm ; `effort` : effort des modèles Claude (modifiable,
        comme `models`, pour les commentaires suivants)."""
        self.models = tuple(models)
        self.effort = effort
        self._keys = keys
        self._client = client
        self._claude_code = claude_code
        self._timeout = timeout
        self._quick_timeout = quick_timeout
        self._remote_check = remote_check
        self._loader = loader

    def _credential(self, m: CoachModel) -> str | None:
        """Clé du modèle (`""` pour Claude Code installé), ou `None` s'il faut le sauter."""
        if m.provider == CLAUDE_CODE:
            return "" if self._claude_code_client().available() else None
        return self._keys.get(m.provider) or None

    def preferred(self) -> CoachModel | None:
        """Modèle privilégié : le premier de la chaîne qui a sa clé (ou Claude Code installé).

        Un maillon sans clé est un choix (fournisseur non utilisé), pas une panne : il ne
        compte pas. Si un autre modèle répond, c'est un **repli**.
        """
        return next((m for m in self.models if self._credential(m) is not None), None)

    def _needs_litellm(self, m: CoachModel) -> bool:
        """Ce modèle passe-t-il par litellm, pas encore importé ?"""
        real = self._client is None or isinstance(self._client, LiteLLMClient)
        return m.provider != CLAUDE_CODE and real and not litellm_loaded()

    def preload_for(self, m: CoachModel) -> None:
        """Importe litellm si ce modèle passe par lui (≈ 3 s)."""
        if self._needs_litellm(m):
            self._loader()

    def preload_if_preferred(self) -> None:
        """Importe litellm si le modèle privilégié passe par lui (Claude Code absent)."""
        preferred = self.preferred()
        if preferred is not None:
            self.preload_for(preferred)

    def _claude_code_client(self) -> Any:
        if self._claude_code is None:
            from chess_analyzer.coach.claude_code import ClaudeCodeClient

            self._claude_code = ClaudeCodeClient()
        return self._claude_code

    def _client_for(self, m: CoachModel) -> LLMClient:
        if m.provider == CLAUDE_CODE:
            return self._claude_code_client()  # type: ignore[no-any-return]
        if self._client is None:
            self._client = LiteLLMClient()
        return self._client

    def comment(self, request: CoachRequest, only_preferred: bool = False) -> CoachResponse:
        """Commentaire du coup ; `CoachError` si aucun modèle n'a pu répondre.

        Les modèles sont essayés dans l'ordre ; un modèle qui ne répond pas en
        `quick_timeout` secondes laisse sa place au suivant, mais son appel continue : la
        première bonne réponse, d'où qu'elle vienne, est gardée. Après le dernier modèle, on
        attend les appels encore en cours jusqu'à `timeout` secondes (échéance stricte :
        litellm dépasse parfois son propre délai).

        `only_preferred` (préparation à l'avance, choix de Florian) : le modèle privilégié
        seul, sans repli, pour ne pas garder des réponses moins justes ; attendu au plus deux
        fois `quick_timeout`, car une partie ouverte entre-temps peut attendre ce commentaire.
        """
        from chess_analyzer.coach.prompt import build_messages

        messages = build_messages(request)
        effort = self.effort
        chain = [(m, key) for m in self.models if (key := self._credential(m)) is not None]
        if only_preferred:
            chain = chain[:1]
        if not chain:
            raise CoachError(
                "Aucune clé API configurée pour le coach (ni Claude Code installé) : "
                "ajoute-en une dans ⚙ Paramètres."
            )
        timeout, last_wait = self._timeout, self._timeout
        if only_preferred:
            last_wait = min(last_wait, self._quick_timeout)
            timeout = min(timeout, 2 * self._quick_timeout)

        def call(model: CoachModel, key: str) -> str:
            client = self._client_for(model)
            return clean_text(client.complete(messages, model.model, key, timeout, effort))

        failures: list[str] = []
        pending: dict[Future[str], tuple[CoachModel, float]] = {}
        for m, key in chain:
            if self._needs_litellm(m):
                # Import avant de lancer le chronomètre : compté dans `quick_timeout`, il
                # ferait appeler le modèle suivant pour rien (quota). Les appels déjà lancés
                # restent écoutés pendant l'import : une réponse arrivée juste après le délai
                # rapide (Opus, effort élevé) n'attend pas 3 à 7 s de plus.
                response = self._load_while_waiting(pending, failures)
                if response:
                    return response
            pending[_in_thread(partial(call, m, key))] = (m, time.monotonic())
            response = self._first_answer(pending, self._quick_timeout, failures)
            if response:
                return response
        response = self._first_answer(pending, last_wait, failures)
        if response:
            return response
        for m, _ in pending.values():
            failures.append(f"{_label(m.provider)} : {KIND_LABELS['timeout']}")
        raise CoachError("Commentaire impossible — " + " · ".join(failures))

    def _load_while_waiting(
        self,
        pending: dict[Future[str], tuple[CoachModel, float]],
        failures: list[str],
    ) -> CoachResponse | None:
        """Importe litellm en écoutant les appels en cours : la première bonne réponse arrivée
        pendant l'import est rendue tout de suite (l'import continue en arrière-plan, pour le
        commentaire suivant). `None` une fois litellm importé sans réponse."""
        if not pending:
            self._loader()
            return None
        loading = _in_thread(self._loader)
        response = self._first_answer(pending, DEFAULT_TIMEOUT_S, failures, until=loading)
        if response:
            return response
        loading.result()  # import fini (ou appels tous en échec : on l'attend) ; erreur levée
        return None

    @staticmethod
    def _first_answer(
        pending: dict[Future[str], tuple[CoachModel, float]],
        wait_s: float,
        failures: list[str],
        until: Future[Any] | None = None,
    ) -> CoachResponse | None:
        """Attend au plus `wait_s` la première bonne réponse parmi les appels en cours.

        Les appels terminés en échec sont retirés de `pending` et notés dans `failures` ;
        un appel lent qui répond pendant l'attente d'un suivant l'emporte. Les modèles
        encore en cours au moment de la réponse sont signalés « délai dépassé ».
        `until` : l'attente s'arrête aussi quand cette tâche se termine (import de litellm).
        """
        deadline = time.monotonic() + wait_s
        while pending and (left := deadline - time.monotonic()) > 0:
            watched: list[Future[Any]] = [*pending, *([until] if until is not None else [])]
            done, _ = wait(watched, timeout=left, return_when=FIRST_COMPLETED)
            for future in done:
                if future is until:
                    continue
                m, started = pending.pop(future)
                try:
                    text = future.result()
                except ProviderError as exc:
                    reason = failure_reason(m.provider, exc.kind, str(exc))
                    failures.append(f"{_label(m.provider)} : {reason}")
                    continue
                except Exception:  # noqa: BLE001 — erreur inattendue : on passe au suivant
                    failures.append(f"{_label(m.provider)} : {KIND_LABELS['other']}")
                    continue
                if not text:
                    failures.append(f"{_label(m.provider)} : {KIND_LABELS['empty']}")
                    continue
                slow = [
                    f"{_label(p.provider)} : {KIND_LABELS['timeout']}" for p, _ in pending.values()
                ]
                return CoachResponse(
                    text,
                    m.provider,
                    m.model,
                    round(time.monotonic() - started, 2),
                    tuple(failures + slow),
                )
            if until is not None and until.done():
                return None
        return None

    def check(
        self,
        timeout: float = CHECK_TIMEOUT_S,
        models: Sequence[CoachModel] | None = None,
        isolate: bool = True,
    ) -> list[ModelCheck]:
        """Teste chaque modèle (toute la chaîne par défaut, en parallèle) : répond-il ?

        Un modèle sans clé n'est pas appelé (`no_key`). Le message d'erreur du fournisseur
        est gardé (tronqué) sans jamais contenir la clé. Les modèles de litellm sont testés
        dans un processus à part tant que litellm n'est pas importé ici (≈ 250 Mo) ;
        `isolate=False` : tout dans ce processus.
        """
        chain = list(self.models if models is None else models)
        remote = [
            m
            for m in chain
            if isolate and self._needs_litellm(m) and self._credential(m) is not None
        ]
        if not isolate and any(self._needs_litellm(m) for m in chain):
            self._loader()  # avant de lancer le chronomètre

        # Échéance stricte : litellm ne respecte pas toujours `timeout` (vu : 31 s pour 10).
        # Un modèle sans réponse à temps est déclaré « délai dépassé » ; son appel se
        # termine seul en arrière-plan.
        # Chaque modèle a sa propre échéance (Claude Code plus longue : `check_timeout`).
        delays = {m: check_timeout(m, timeout) for m in chain}
        started = time.monotonic()
        local = {m: _in_thread(partial(self._check_one, m, delays[m])) for m in chain
                 if m not in remote}  # fmt: skip
        far = _in_thread(partial(self._remote(), remote, timeout)) if remote else None
        results: dict[CoachModel, ModelCheck] = {}
        for m, future in sorted(local.items(), key=lambda item: delays[item[0]]):
            wait([future], timeout=max(0.0, started + delays[m] - time.monotonic()))
            if future.done():
                results[m] = future.result()
        if far is not None:
            try:
                results |= dict(zip(remote, far.result(timeout + REMOTE_START_S), strict=True))
            except Exception as exc:  # noqa: BLE001 — processus de test en échec : affiché
                kind = "timeout" if isinstance(exc, TimeoutError) else "other"
                for m in remote:
                    results[m] = ModelCheck(m.provider, m.model, False, kind, KIND_LABELS[kind])
        return [results.get(m) or _timed_out(m, delays[m]) for m in chain]

    def _remote(self) -> RemoteCheck:
        if self._remote_check is None:
            from chess_analyzer.coach import check_worker

            self._remote_check = check_worker.run
        return self._remote_check

    def _check_one(self, m: CoachModel, timeout: float) -> ModelCheck:
        key = self._credential(m)
        if key is None:
            reason = "non installé : sauté" if m.provider == CLAUDE_CODE else "sans clé : sauté"
            return ModelCheck(m.provider, m.model, False, "no_key", reason)
        started = time.monotonic()
        try:
            text = self._client_for(m).complete(CHECK_PROMPT, m.model, key, timeout, CHECK_EFFORT)
        except ProviderError as exc:
            detail = _hide(str(exc), key)[:CHECK_DETAIL_MAX]
            reason = failure_reason(m.provider, exc.kind, str(exc))
            return ModelCheck(m.provider, m.model, False, exc.kind, reason, detail)
        except Exception as exc:  # noqa: BLE001 — erreur inattendue : affichée, pas levée
            detail = _hide(str(exc), key)[:CHECK_DETAIL_MAX]
            return ModelCheck(m.provider, m.model, False, "other", KIND_LABELS["other"], detail)
        duration = round(time.monotonic() - started, 2)
        if not text.strip():
            return ModelCheck(m.provider, m.model, False, "empty", KIND_LABELS["empty"])
        return ModelCheck(m.provider, m.model, True, None, "fonctionne", "", duration)

    def check_main(self, timeout: float = CHECK_TIMEOUT_S) -> list[ModelCheck]:
        """Test du démarrage, avec le moins d'appels possible (quota) : le moteur principal et
        le 1er repli (un moteur = un fournisseur), puis le reste de la chaîne seulement si
        aucun des deux ne répond.

        Un moteur fonctionne si l'un de ses modèles répond : son modèle suivant n'est testé
        que si le précédent échoue. Résultats dans l'ordre de la chaîne, sans les modèles non
        testés.
        """
        engines: dict[str, list[CoachModel]] = {}
        for m in self.models:
            if self._credential(m) is not None:
                engines.setdefault(m.provider, []).append(m)
        left = list(engines.values())[:MAIN_ENGINES]
        results: dict[CoachModel, ModelCheck] = {}
        while batch := [models[0] for models in left if models]:
            checked = dict(zip(batch, self.check(timeout, batch), strict=True))
            results |= checked
            left = [models[1:] for models in left if models and not checked[models[0]].ok]
        if not any(c.ok for c in results.values()):
            others = [m for m in self.models if m not in results]
            results |= dict(zip(others, self.check(timeout, others), strict=True))
        return [results[m] for m in self.models if m in results]


def check_timeout(m: CoachModel, timeout: float) -> float:
    """Délai du test d'un modèle : plus long pour Claude Code (commande à démarrer)."""
    return max(timeout, CLAUDE_CODE_CHECK_TIMEOUT_S) if m.provider == CLAUDE_CODE else timeout


def _timed_out(m: CoachModel, timeout: float) -> ModelCheck:
    return ModelCheck(
        m.provider,
        m.model,
        False,
        "timeout",
        KIND_LABELS["timeout"],
        f"Pas de réponse en {timeout:.0f} s",
    )


def _hide(text: str, key: str) -> str:
    """Message sans la clé (Claude Code n'en a pas : `key` vide, rien à masquer)."""
    return text.replace(key, "<clé>") if key else text


def _label(provider_id: str) -> str:
    try:
        return provider(provider_id).label
    except ValueError:
        return provider_id


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : commente un demi-coup d'une partie de la base."""
    from chess_analyzer.analysis.engine import EngineError, open_engines
    from chess_analyzer.analysis.game_analyzer import GameAnalyzer, read_pgn
    from chess_analyzer.coach.prompt import build_messages, build_request
    from chess_analyzer.config.secrets import KeyringStore
    from chess_analyzer.config.settings import load_settings
    from chess_analyzer.models import Site
    from chess_analyzer.storage.database import GameDatabase, default_db_path

    parser = argparse.ArgumentParser(description="Commente un coup avec le coach LLM.")
    parser.add_argument("--last", metavar="PSEUDO", required=True, help="dernière partie du joueur")
    parser.add_argument("--site", type=Site, choices=list(Site), help="site")
    parser.add_argument("--ply", type=int, required=True, help="demi-coup (1 = premier coup)")
    parser.add_argument("--style", type=CoachStyle, choices=list(CoachStyle), help="style")
    parser.add_argument(
        "--dry-run", action="store_true", help="affiche le prompt sans appeler le LLM"
    )
    parser.add_argument("--db", default=str(default_db_path()), help="fichier SQLite")
    args = parser.parse_args(argv)

    settings = load_settings()
    with GameDatabase(args.db) as db:
        metas = db.list_games(args.last, args.site, limit=1)
        game = db.get_game(metas[0].site, metas[0].game_id) if metas else None
    if game is None:
        print("Erreur : partie introuvable dans la base", file=sys.stderr)
        return 1
    try:
        with open_engines() as engines:
            analysis = GameAnalyzer(engines).analyse_game_detailed(game)
        request = build_request(
            analysis,
            args.ply,
            game.meta,
            args.style or settings.coach_style,
            chess960=read_pgn(game.pgn).board().chess960,
        )
    except (EngineError, ValueError) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        for message in build_messages(request):
            print(f"--- {message['role']} ---\n{message['content']}\n")
        return 0
    try:
        coach = Coach(settings.coach_models, KeyringStore(), effort=settings.claude_effort)
        response = coach.comment(request)
    except CoachError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(response.text)
    print(f"\n— {_label(response.provider)} ({response.model}), {response.duration_s} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
