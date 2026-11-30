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
import re
import sys
import time
from collections.abc import Sequence
from concurrent.futures import Future
from typing import Any, Protocol

from chess_analyzer.config.secrets import CLAUDE_CODE, KeyStore, provider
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
CHECK_PROMPT = [{"role": "user", "content": "Réponds juste : OK"}]
CHECK_DETAIL_MAX = 300
# Large : certains modèles (Gemini récents, gpt-oss) « réfléchissent » sur ce budget.
MAX_TOKENS = 2048
TEMPERATURE = 0.4
# Claude : meilleur rapport vitesse / qualité du banc d'essai v7 (29/11/2026, 58 positions,
# arbitre Opus à l'aveugle) : Sonnet effort low, 8,1/10, 3,4 s, aussi juste que medium et
# qu'Opus. Même réglage par l'abonnement (Claude Code) et par clé API. Sonnet 5.5 refuse une
# température autre que 1 : elle n'est pas envoyée aux modèles Claude.
CLAUDE_MODEL = "claude-sonnet-5-5"
CLAUDE_EFFORT = "low"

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


class ProviderError(Exception):
    """Échec d'un appel à un fournisseur ; `kind` est une clé de `KIND_LABELS`."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class CoachError(Exception):
    """Aucun modèle de la chaîne n'a pu répondre (message en français, pour l'interface)."""


class LLMClient(Protocol):
    """Appel d'un modèle ; lève `ProviderError` en cas d'échec."""

    def complete(
        self, messages: list[dict[str, str]], model: str, api_key: str, timeout: float
    ) -> str: ...


def model_params(model: str) -> dict[str, Any]:
    """Réglages propres au modèle : effort pour Claude (pas de température), sinon température."""
    if model.startswith("anthropic/"):
        return {"reasoning_effort": CLAUDE_EFFORT}  # litellm → output_config.effort
    return {"temperature": TEMPERATURE}


def preload() -> None:
    """Importe litellm (≈ 4 s) à l'avance, dans un thread au démarrage de l'application."""
    import litellm  # noqa: F401


class LiteLLMClient:
    """Client réel, via litellm (import différé : il est lent)."""

    def complete(
        self, messages: list[dict[str, str]], model: str, api_key: str, timeout: float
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
                **model_params(model),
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
    ) -> None:
        """`claude_code` : client de Claude Code (`ClaudeCodeClient` par défaut), avec
        `available()` ; les autres fournisseurs passent par `client` (litellm par défaut)."""
        self.models = tuple(models)
        self._keys = keys
        self._client = client
        self._claude_code = claude_code
        self._timeout = timeout
        self._quick_timeout = quick_timeout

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

    def comment(self, request: CoachRequest) -> CoachResponse:
        """Commentaire du coup ; `CoachError` si aucun modèle n'a pu répondre.

        Les modèles sont essayés dans l'ordre ; un modèle qui ne répond pas en
        `quick_timeout` secondes laisse sa place au suivant, mais son appel continue : la
        première bonne réponse, d'où qu'elle vienne, est gardée. Après le dernier modèle, on
        attend les appels encore en cours jusqu'à `timeout` secondes (échéance stricte :
        litellm dépasse parfois son propre délai).
        """
        from concurrent.futures import ThreadPoolExecutor

        from chess_analyzer.coach.prompt import build_messages

        messages = build_messages(request)
        chain = [(m, key) for m in self.models if (key := self._credential(m)) is not None]
        if not chain:
            raise CoachError(
                "Aucune clé API configurée pour le coach (ni Claude Code installé) : "
                "ajoute-en une dans ⚙ Paramètres."
            )
        timeout = self._timeout

        def call(model: CoachModel, key: str) -> str:
            client = self._client_for(model)
            return clean_text(client.complete(messages, model.model, key, timeout))

        failures: list[str] = []
        pending: dict[Future[str], tuple[CoachModel, float]] = {}
        # Threads non attendus à la sortie : un appel lent se termine seul en arrière-plan.
        pool = ThreadPoolExecutor(max_workers=len(chain), thread_name_prefix="coach")
        try:
            for m, key in chain:
                pending[pool.submit(call, m, key)] = (m, time.monotonic())
                response = self._first_answer(pending, self._quick_timeout, failures)
                if response:
                    return response
            response = self._first_answer(pending, timeout, failures)
            if response:
                return response
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        for m, _ in pending.values():
            failures.append(f"{_label(m.provider)} : {KIND_LABELS['timeout']}")
        raise CoachError("Commentaire impossible — " + " · ".join(failures))

    @staticmethod
    def _first_answer(
        pending: dict[Future[str], tuple[CoachModel, float]],
        wait_s: float,
        failures: list[str],
    ) -> CoachResponse | None:
        """Attend au plus `wait_s` la première bonne réponse parmi les appels en cours.

        Les appels terminés en échec sont retirés de `pending` et notés dans `failures` ;
        un appel lent qui répond pendant l'attente d'un suivant l'emporte. Les modèles
        encore en cours au moment de la réponse sont signalés « délai dépassé ».
        """
        from concurrent.futures import FIRST_COMPLETED, wait

        deadline = time.monotonic() + wait_s
        while pending and (left := deadline - time.monotonic()) > 0:
            done, _ = wait(pending, timeout=left, return_when=FIRST_COMPLETED)
            for future in done:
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
        return None

    def check(self, timeout: float = CHECK_TIMEOUT_S) -> list[ModelCheck]:
        """Teste chaque modèle de la chaîne (en parallèle) : répond-il avec sa clé ?

        Un modèle sans clé n'est pas appelé (`no_key`). Le message d'erreur du fournisseur
        est gardé (tronqué) sans jamais contenir la clé.
        """
        from concurrent.futures import ThreadPoolExecutor, wait

        def one(m: CoachModel) -> ModelCheck:
            key = self._credential(m)
            if key is None:
                reason = "non installé : sauté" if m.provider == CLAUDE_CODE else "sans clé : sauté"
                return ModelCheck(m.provider, m.model, False, "no_key", reason)
            started = time.monotonic()
            try:
                text = self._client_for(m).complete(CHECK_PROMPT, m.model, key, timeout)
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

        models = list(self.models)
        if not models:
            return []
        if any(m.provider != CLAUDE_CODE for m in models) and (
            self._client is None or isinstance(self._client, LiteLLMClient)
        ):
            import litellm  # noqa: F401 — import (≈ 4 s) avant de lancer le chronomètre

        # Échéance stricte : litellm ne respecte pas toujours `timeout` (vu : 31 s pour 10).
        # Un modèle sans réponse à temps est déclaré « délai dépassé » ; son appel se
        # termine seul en arrière-plan.
        pool = ThreadPoolExecutor(max_workers=len(models))
        futures = [pool.submit(one, m) for m in models]
        done, _ = wait(futures, timeout=timeout)
        pool.shutdown(wait=False, cancel_futures=True)
        return [
            f.result()
            if f in done
            else ModelCheck(
                m.provider,
                m.model,
                False,
                "timeout",
                KIND_LABELS["timeout"],
                f"Pas de réponse en {timeout:.0f} s",
            )
            for f, m in zip(futures, models, strict=True)
        ]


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
        response = Coach(settings.coach_models, KeyringStore()).comment(request)
    except CoachError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(response.text)
    print(f"\n— {_label(response.provider)} ({response.model}), {response.duration_s} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
