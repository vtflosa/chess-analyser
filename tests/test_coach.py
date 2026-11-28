"""Tests du coach : prompt (faits du moteur), chaîne de modèles et repli, sans réseau."""

from collections.abc import Callable
from typing import Any

import chess
import pytest
from conftest import GameFactory

from chess_analyzer.analysis.game_analyzer import GameAnalyzer
from chess_analyzer.coach.llm_client import (
    Coach,
    CoachError,
    LiteLLMClient,
    ProviderError,
    clean_text,
)
from chess_analyzer.coach.prompt import build_messages, build_request, describe_move, game_phase
from chess_analyzer.config.secrets import MemoryKeyStore
from chess_analyzer.models import (
    CoachModel,
    CoachRequest,
    CoachStyle,
    EngineLine,
    PositionAnalysis,
    Score,
)

# Cavalier noir en prise en e5 ; les blancs jouent a3 au lieu de Nxe5.
FEN = "rnbqkb1r/pppppppp/8/4n3/3P4/5N2/PPP1PPPP/RNBQKB1R w KQkq - 0 1"
AFTER = "rnbqkb1r/pppppppp/8/4n3/3P4/P4N2/1PP1PPPP/RNBQKB1R b KQkq - 0 1"
PGN = f'[SetUp "1"]\n[FEN "{FEN}"]\n[White "SecretWhite"]\n[Black "SecretBlack"]\n[Result "*"]\n\n1. a3 *\n'


class Engine:
    name = "test"

    def analyse(
        self, fen: str, depth: int | None = None, time_s: float | None = None, multipv: int = 2
    ) -> PositionAnalysis:
        lines = {
            FEN: (EngineLine(1, Score(cp=300), ("f3e5",), 10),),
            AFTER: (EngineLine(1, Score(cp=10), ("e5f3", "e2f3"), 10),),
        }[fen]
        return PositionAnalysis(fen, 10, "test", lines)


@pytest.fixture
def request_for(make_game: GameFactory) -> Callable[..., CoachRequest]:
    game = make_game(
        pgn=PGN, white="SecretWhite", black="SecretBlack", white_elo=1200, black_elo=1150
    )
    analysis = GameAnalyzer(Engine()).analyse_game_detailed(game)

    def build(style: CoachStyle = CoachStyle.COACH, viewer: str | None = None) -> CoachRequest:
        return build_request(analysis, 1, game.meta, style, viewer=viewer)

    return build


# --- Prompt -------------------------------------------------------------------------------


def test_request_contains_engine_facts(request_for: Callable[..., CoachRequest]) -> None:
    """Coup joué, meilleur coup, suites, évals, catégorie, prise manquée, Elo, phase."""
    r = request_for()
    assert (r.san, r.best_move, r.move_number, r.is_white) == ("a3", "Nxe5", 1, True)
    assert r.best_line.startswith("1. Nxe5")
    assert r.reply_line.startswith("1...Nxf3")
    assert (r.eval_before, r.eval_after) == ("+3.00", "+0.10")
    assert r.missed == "Prise manquée"
    assert (r.player_elo, r.opponent_elo) == (1200, 1150)
    assert r.phase == "ouverture"
    text = "\n".join(m["content"] for m in build_messages(r))
    for fact in ("1. a3", "Nxe5", "1...Nxf3", "+3.00", "Elo 1200", "Prise manquée", "ouverture"):
        assert fact in text, fact


def test_opponent_move_is_commented_from_the_opponent_side(
    request_for: Callable[..., CoachRequest],
) -> None:
    """Coup de l'adversaire (le joueur a les noirs, 1. a3 est blanc) : « ton adversaire »."""
    mine = request_for(viewer="white")
    theirs = request_for(viewer="black")
    assert not mine.by_opponent and theirs.by_opponent
    assert not request_for().by_opponent  # sans couleur : comme avant
    system, facts = (m["content"] for m in build_messages(theirs))
    assert "ton adversaire" in system and "jamais de « ton coup »" in system
    assert "ADVERSAIRE du joueur à qui tu parles" in facts
    assert "Niveau du joueur à qui tu parles : Elo 1150" in facts
    assert "Meilleure réponse du joueur après le coup joué" in facts
    mine_system = build_messages(mine)[0]["content"]
    assert "ton adversaire" not in mine_system
    short = build_messages(request_for(CoachStyle.SHORT, viewer="black"))[0]["content"]
    assert "« l'adversaire »" in short


@pytest.mark.parametrize(
    ("fen", "san", "expected"),
    [
        ("r1b1R3/p7/2p1R3/1p4k1/8/2P5/2P5/1K6 b - - 0 34", "Bxe6",
         "le fou noir va de c8 en e6 et prend la tour blanche"),
        ("r1b1R3/p7/2p1R3/1p4k1/8/2P5/2P5/1K6 b - - 0 34", "c5", "le pion noir va de c6 en c5"),
        ("r3k2r/8/8/3pP3/8/8/8/R3K2R w KQkq d6 0 1", "exd6",
         "le pion blanc va d'e5 en d6 et prend le pion noir en passant"),
        ("r3k2r/8/8/3pP3/8/8/8/R3K2R w KQkq d6 0 1", "O-O-O", "les blancs font le grand roque"),
        ("1n5k/P7/8/8/8/8/8/K7 w - - 0 1", "axb8=Q+",
         "le pion blanc va d'a7 en b8 et prend le cavalier noir, et devient une dame (échec)"),
    ],
)  # fmt: skip
def test_describe_move(fen: str, san: str, expected: str) -> None:
    """Le coup en clair : le LLM n'a plus à deviner quelle pièce est sur une case."""
    board = chess.Board(fen)
    assert describe_move(board, board.parse_san(san)) == expected


def test_facts_name_the_pieces(request_for: Callable[..., CoachRequest]) -> None:
    """Coup joué, meilleur coup et réponse de l'adversaire décrits en clair dans les faits."""
    r = request_for()
    facts = build_messages(r)[1]["content"]
    assert r.played_text.startswith("le pion blanc va d'a2 en a3")
    assert "prend le cavalier noir" in r.best_text  # Nxe5
    assert f"Le coup joué, en clair : {r.played_text}." in facts
    assert f"Meilleur coup selon le moteur : Nxe5 ({r.best_text})." in facts
    assert "Premier coup de cette réponse, en clair : " in facts


def test_no_username_sent(request_for: Callable[..., CoachRequest]) -> None:
    """Aucun pseudo n'est envoyé au fournisseur de LLM."""
    text = "\n".join(m["content"] for m in build_messages(request_for()))
    assert "SecretWhite" not in text and "SecretBlack" not in text


def test_styles_change_instructions(request_for: Callable[..., CoachRequest]) -> None:
    """Les trois styles donnent des consignes différentes (longueur, tutoiement)."""
    systems = {s: build_messages(request_for(s))[0]["content"] for s in CoachStyle}
    assert len(set(systems.values())) == 3
    assert "3 à 5 phrases" in systems[CoachStyle.COACH]
    assert "impersonnel" in systems[CoachStyle.SHORT]
    assert "6 à 8 phrases" in systems[CoachStyle.DETAILED]
    assert all("markdown" in s for s in systems.values())


def test_ply_out_of_range(request_for: Callable[..., CoachRequest], make_game: GameFactory) -> None:
    analysis = GameAnalyzer(Engine()).analyse_game_detailed(make_game(pgn=PGN))
    with pytest.raises(ValueError, match="hors"):
        build_request(analysis, 2, make_game().meta)


@pytest.mark.parametrize(
    ("fen", "phase"),
    [
        (chess.STARTING_FEN, "ouverture"),
        ("r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP2BPPP/R2QKB1R w KQ - 2 15", "milieu de partie"),
        ("8/5pk1/6p1/8/8/2R3P1/5PK1/3r4 w - - 0 40", "finale"),
    ],
)
def test_game_phase(fen: str, phase: str) -> None:
    assert game_phase(chess.Board(fen)) == phase


# --- Chaîne de modèles --------------------------------------------------------------------


class FakeClient:
    """Faux client : réponses ou erreurs scriptées par modèle ; garde la trace des appels."""

    def __init__(self, behaviour: dict[str, Any]) -> None:
        self.behaviour = behaviour
        self.calls: list[tuple[str, str]] = []

    def complete(
        self, messages: list[dict[str, str]], model: str, api_key: str, timeout: float
    ) -> str:
        self.calls.append((model, api_key))
        result = self.behaviour[model]
        if isinstance(result, Exception):
            raise result
        return result


MODELS = [CoachModel("gemini", "g"), CoachModel("anthropic", "m"), CoachModel("groq", "q")]


def test_first_model_answers(request_for: Callable[..., CoachRequest]) -> None:
    client = FakeClient({"g": "Bien joué.", "m": "x", "q": "x"})
    keys = MemoryKeyStore({"gemini": "kg", "anthropic": "km", "groq": "kq"})
    response = Coach(MODELS, keys, client).comment(request_for())
    assert (response.text, response.provider, response.model) == ("Bien joué.", "gemini", "g")
    assert response.failures == ()
    assert client.calls == [("g", "kg")]


def test_fallback_on_rate_limit_and_missing_key(request_for: Callable[..., CoachRequest]) -> None:
    """Gemini en 429 → Claude sans clé (sauté) → Groq répond."""
    client = FakeClient({"g": ProviderError("rate_limit", "429"), "q": "Réponse de Groq."})
    keys = MemoryKeyStore({"gemini": "kg", "groq": "kq"})
    response = Coach(MODELS, keys, client).comment(request_for())
    assert response.provider == "groq"
    assert [model for model, _ in client.calls] == ["g", "q"]
    # l'échec de Gemini est rapporté (un fournisseur sans clé n'est pas un échec)
    assert response.failures == ("Gemini (Google) : quota dépassé",)


def test_all_failing(request_for: Callable[..., CoachRequest]) -> None:
    """Tous en échec : un seul message en français, fournisseur par fournisseur."""
    client = FakeClient(
        {"g": ProviderError("rate_limit", "429"), "m": ProviderError("auth", "401"), "q": "   "}
    )
    keys = MemoryKeyStore({"gemini": "a", "anthropic": "b", "groq": "c"})
    with pytest.raises(CoachError) as excinfo:
        Coach(MODELS, keys, client).comment(request_for())
    message = str(excinfo.value)
    assert "Gemini (Google) : quota dépassé" in message
    assert "Claude (Anthropic) : clé refusée" in message
    assert "Groq : réponse vide" in message


def test_no_key_at_all(request_for: Callable[..., CoachRequest]) -> None:
    with pytest.raises(CoachError, match="Paramètres"):
        Coach(MODELS, MemoryKeyStore(), FakeClient({})).comment(request_for())


def test_markdown_is_cleaned(request_for: Callable[..., CoachRequest]) -> None:
    client = FakeClient({"g": "## Analyse\n**Gaffe** :\n- ta dame est perdue\n- `Bb4` cloue"})
    response = Coach(MODELS, MemoryKeyStore({"gemini": "k"}), client).comment(request_for())
    assert response.text == "Analyse Gaffe : ta dame est perdue Bb4 cloue"


def test_clean_text() -> None:
    assert clean_text("1. Premier point\n2. Second  point") == "Premier point Second point"
    assert clean_text("  Texte   simple.  ") == "Texte simple."


def test_check_tests_each_model_in_parallel() -> None:
    """Test des clés : un appel par modèle (sauf sans clé), raison en français, clé masquée."""
    client = FakeClient(
        {
            "g": ProviderError("auth", "API key kg not valid"),
            "q": "OK",
        }
    )
    keys = MemoryKeyStore({"gemini": "kg", "groq": "kq"})
    checks = Coach(MODELS, keys, client).check(timeout=2)
    assert [(c.provider, c.ok, c.kind, c.reason) for c in checks] == [
        ("gemini", False, "auth", "clé refusée"),
        ("anthropic", False, "no_key", "sans clé : sauté"),
        ("groq", True, None, "fonctionne"),
    ]
    assert "kg" not in checks[0].detail and "<clé>" in checks[0].detail
    assert sorted(model for model, _ in client.calls) == ["g", "q"]  # pas d'appel sans clé


def test_check_runs_models_concurrently() -> None:
    """Les modèles sont testés en même temps : la durée totale est celle du plus lent."""
    import time

    class SlowClient(FakeClient):
        def complete(
            self, messages: list[dict[str, str]], model: str, api_key: str, timeout: float
        ) -> str:
            time.sleep(0.3)
            return "OK"

    keys = MemoryKeyStore({"gemini": "a", "anthropic": "b", "groq": "c"})
    started = time.monotonic()
    checks = Coach(MODELS, keys, SlowClient({})).check()
    assert all(c.ok for c in checks)
    assert time.monotonic() - started < 0.8


# --- Traduction des erreurs de litellm ----------------------------------------------------


@pytest.mark.parametrize(
    ("make_error", "kind"),
    [
        (lambda l: l.RateLimitError("429", llm_provider="gemini", model="g"), "rate_limit"),
        (lambda l: l.AuthenticationError("401", llm_provider="gemini", model="g"), "auth"),
        (lambda l: l.Timeout("lent", model="g", llm_provider="gemini"), "timeout"),
        (
            lambda l: l.ServiceUnavailableError("503", llm_provider="gemini", model="g"),
            "unavailable",
        ),
        (lambda l: l.APIConnectionError("réseau", llm_provider="gemini", model="g"), "connection"),
        (lambda l: l.BadRequestError("400", model="g", llm_provider="gemini"), "bad_request"),
        # clé valide, compte sans forfait (Mistral : billing_no_api_budget_configured)
        (
            lambda l: l.APIError(402, "subscription", llm_provider="mistral", model="m"),
            "billing",
        ),
    ],
)
def test_litellm_errors_are_translated(
    monkeypatch: pytest.MonkeyPatch, make_error: Callable[[Any], Exception], kind: str
) -> None:
    import litellm

    def fail(**kwargs: Any) -> None:
        raise make_error(litellm)

    monkeypatch.setattr(litellm, "completion", fail)
    with pytest.raises(ProviderError) as excinfo:
        LiteLLMClient().complete([], "g", "k", 1.0)
    assert excinfo.value.kind == kind


def test_litellm_success_and_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    """La clé, le délai et l'absence de nouvel essai sont transmis ; le texte est renvoyé."""
    import litellm

    seen: dict[str, Any] = {}

    class Message:
        content = "Très bon coup."

    class Choice:
        message = Message()

    class Response:
        choices = (Choice(),)

    def complete(**kwargs: Any) -> Response:
        seen.update(kwargs)
        return Response()

    monkeypatch.setattr(litellm, "completion", complete)
    assert (
        LiteLLMClient().complete([{"role": "user", "content": "x"}], "g", "cle", 12.0)
        == "Très bon coup."
    )
    assert (seen["model"], seen["api_key"], seen["timeout"], seen["num_retries"]) == (
        "g",
        "cle",
        12.0,
        0,
    )


def test_check_has_a_hard_deadline() -> None:
    """Un modèle qui ne répond pas à temps est « délai dépassé », sans attendre son appel."""
    import threading
    import time

    release = threading.Event()

    class HangingClient(FakeClient):
        def complete(
            self, messages: list[dict[str, str]], model: str, api_key: str, timeout: float
        ) -> str:
            if model == "g":
                release.wait(5)  # ignore le délai demandé, comme litellm parfois
            return "OK"

    keys = MemoryKeyStore({"gemini": "a", "groq": "c"})
    started = time.monotonic()
    checks = Coach(MODELS, keys, HangingClient({})).check(timeout=0.2)
    release.set()
    assert time.monotonic() - started < 2
    assert (checks[0].kind, checks[0].reason) == ("timeout", "délai dépassé")
    assert checks[2].ok


def test_tactical_facts_in_prompt(request_for: Callable[..., CoachRequest]) -> None:
    """Faits tactiques calculés : bilan de la meilleure suite (Nxe5 gagnait un cavalier)."""
    request = request_for()
    assert request.best_material == "les blancs prennent un cavalier : +3 pour les blancs"
    system, user = build_messages(request)
    assert "faits tactiques" in system["content"].lower()
    assert "Faits tactiques calculés (valeurs : pion 1" in user["content"]
    assert (
        "Bilan des prises de la meilleure suite : les blancs prennent un cavalier : "
        "+3 pour les blancs." in user["content"]
    )


def test_clean_text_keeps_apostrophes() -> None:
    """« C`est » (accent grave pris pour une apostrophe) ne devient pas « C est »."""
    assert clean_text("C`est un bon coup, d´ailleurs. `e4`") == "C'est un bon coup, d'ailleurs. e4"
