"""Appel du LLM avec une chaîne de modèles et un repli automatique.

`Coach.comment(request)` essaie les modèles de la chaîne dans l'ordre (par défaut Gemini →
Groq) : un fournisseur sans clé API est sauté, une erreur (quota 429, clé
refusée, délai, panne) fait passer au suivant. Le texte est nettoyé pour la lecture à voix
haute (pas de markdown).

`Coach` ne dépend pas de litellm : il passe par un `LLMClient`. `LiteLLMClient` (le vrai)
importe litellm au premier appel seulement (≈ 5 s d'import) et traduit ses exceptions en
`ProviderError`.

Test manuel (analyse la partie avec Stockfish, puis commente un demi-coup) :

    python -m chess_analyzer.coach.llm_client --last <pseudo> --ply 9 [--style short] [--dry-run]
"""

import argparse
import re
import sys
import time
from collections.abc import Sequence
from typing import Any, Protocol

from chess_analyzer.config.secrets import KeyStore, provider
from chess_analyzer.models import (
    CoachModel,
    CoachRequest,
    CoachResponse,
    CoachStyle,
    ModelCheck,
)

DEFAULT_TIMEOUT_S = 30.0
# Test des clés (⚙ Paramètres) : un modèle qui marche répond en moins d'une seconde ; au-delà
# de 4 s il est déclaré « délai dépassé » (choix de Florian), les autres s'affichent quand même.
CHECK_TIMEOUT_S = 4.0
CHECK_PROMPT = [{"role": "user", "content": "Réponds juste : OK"}]
CHECK_DETAIL_MAX = 300
# Large : certains modèles (Gemini récents, gpt-oss) « réfléchissent » sur ce budget.
MAX_TOKENS = 2048
TEMPERATURE = 0.4

KIND_LABELS = {
    "rate_limit": "quota dépassé",
    "auth": "clé refusée",
    "timeout": "délai dépassé",
    "unavailable": "service indisponible",
    "connection": "connexion impossible",
    "bad_request": "requête refusée",
    "billing": "abonnement ou crédit requis",
    "empty": "réponse vide",
    "other": "erreur",
}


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
                temperature=TEMPERATURE,
                max_tokens=MAX_TOKENS,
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
    ) -> None:
        self.models = tuple(models)
        self._keys = keys
        self._client = client
        self._timeout = timeout

    def comment(self, request: CoachRequest) -> CoachResponse:
        """Commentaire du coup ; `CoachError` si aucun modèle n'a pu répondre."""
        from chess_analyzer.coach.prompt import build_messages

        messages = build_messages(request)
        failures: list[str] = []
        tried = 0
        for m in self.models:
            key = self._keys.get(m.provider)
            if not key:
                continue
            tried += 1
            if self._client is None:
                self._client = LiteLLMClient()
            started = time.monotonic()
            try:
                text = clean_text(self._client.complete(messages, m.model, key, self._timeout))
            except ProviderError as exc:
                failures.append(f"{_label(m.provider)} : {KIND_LABELS.get(exc.kind, exc.kind)}")
                continue
            if not text:
                failures.append(f"{_label(m.provider)} : {KIND_LABELS['empty']}")
                continue
            return CoachResponse(
                text, m.provider, m.model, round(time.monotonic() - started, 2), tuple(failures)
            )
        if tried == 0:
            raise CoachError(
                "Aucune clé API configurée pour le coach : ajoute-en une dans ⚙ Paramètres."
            )
        raise CoachError("Commentaire impossible — " + " · ".join(failures))

    def check(self, timeout: float = CHECK_TIMEOUT_S) -> list[ModelCheck]:
        """Teste chaque modèle de la chaîne (en parallèle) : répond-il avec sa clé ?

        Un modèle sans clé n'est pas appelé (`no_key`). Le message d'erreur du fournisseur
        est gardé (tronqué) sans jamais contenir la clé.
        """
        from concurrent.futures import ThreadPoolExecutor, wait

        if self._client is None:
            self._client = LiteLLMClient()
        client = self._client

        def one(m: CoachModel) -> ModelCheck:
            key = self._keys.get(m.provider)
            if not key:
                return ModelCheck(m.provider, m.model, False, "no_key", "sans clé : sauté")
            started = time.monotonic()
            try:
                text = client.complete(CHECK_PROMPT, m.model, key, timeout)
            except ProviderError as exc:
                detail = str(exc).replace(key, "<clé>")[:CHECK_DETAIL_MAX]
                reason = KIND_LABELS.get(exc.kind, exc.kind)
                return ModelCheck(m.provider, m.model, False, exc.kind, reason, detail)
            except Exception as exc:  # noqa: BLE001 — erreur inattendue : affichée, pas levée
                detail = str(exc).replace(key, "<clé>")[:CHECK_DETAIL_MAX]
                return ModelCheck(m.provider, m.model, False, "other", KIND_LABELS["other"], detail)
            duration = round(time.monotonic() - started, 2)
            if not text.strip():
                return ModelCheck(m.provider, m.model, False, "empty", KIND_LABELS["empty"])
            return ModelCheck(m.provider, m.model, True, None, "fonctionne", "", duration)

        models = list(self.models)
        if not models:
            return []
        if isinstance(client, LiteLLMClient):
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
