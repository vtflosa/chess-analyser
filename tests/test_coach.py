"""Tests du coach : prompt (faits du moteur), chaîne de modèles et repli, sans réseau."""

import json
import threading
import time
from collections.abc import Callable
from typing import Any

import chess
import pytest
from conftest import GameFactory

from chess_analyzer.analysis.game_analyzer import GameAnalyzer
from chess_analyzer.analysis.phases import game_phase
from chess_analyzer.coach.llm_client import (
    Coach,
    CoachError,
    LiteLLMClient,
    ProviderError,
    clean_text,
    failure_reason,
)
from chess_analyzer.coach.processes import ClosingError
from chess_analyzer.coach.prompt import (
    build_messages,
    build_request,
    describe_line,
    describe_move,
)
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
        self,
        fen: str,
        depth: int | None = None,
        time_s: float | None = None,
        multipv: int = 2,
        chess960: bool = False,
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
    assert r.category.startswith("Manqué (")  # « Manqué » avec sa gravité
    assert r.category in ("Manqué (erreur)", "Manqué (gaffe)")
    assert (r.player_elo, r.opponent_elo) == (1200, 1150)
    assert r.phase == "ouverture"
    text = "\n".join(m["content"] for m in build_messages(r))
    for fact in ("1. a3", "Nxe5", "1...Nxf3", "+3.00", "Elo 1200", "Prise manquée", "ouverture"):
        assert fact in text, fact
    assert f"Catégorie selon le moteur : {r.category}." in text


def test_request_contains_the_move_idea(request_for: Callable[..., CoachRequest]) -> None:
    """La phrase du coup affichée au joueur (`coach/ideas.py`) est donnée au LLM, dans la voix
    de celui à qui il parle."""
    mine, theirs = request_for(viewer="white"), request_for(viewer="black")
    assert mine.idea.startswith("Tu as laissé passer une occasion de capturer")
    assert theirs.idea.startswith("Ton adversaire a manqué une occasion de capturer")
    facts = build_messages(mine)[1]["content"]
    assert "Idée du coup, déjà affichée au joueur" in facts and mine.idea in facts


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


def test_opponent_rule_keeps_the_length_of_each_style(
    request_for: Callable[..., CoachRequest],
) -> None:
    """« Comment en profiter » tient dans les 4 phrases du style coach (sinon 6 à 7 phrases,
    vu le 06/12/2026) ; le style détaillé garde ses 6 à 8 phrases."""
    coach = build_messages(request_for(CoachStyle.COACH, viewer="black"))[0]["content"]
    assert "comment le joueur peut en profiter, toujours 4 phrases au plus en tout" in coach
    detailed = build_messages(request_for(CoachStyle.DETAILED, viewer="black"))[0]["content"]
    assert "6 à 8 phrases" in detailed and "4 phrases au plus" not in detailed
    assert "comment le joueur peut en profiter" in detailed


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
    assert f"Cette réponse, en clair : {r.reply_line_text}." in facts
    assert f"Cette suite, en clair : {r.best_line_text}." in facts
    assert r.best_line_text.startswith(r.best_text)


def test_describe_line_shows_the_escape() -> None:
    """6...Be7 7. e5 Nd5 : en clair, on voit le cavalier s'échapper (partie pionnier – joueur_k)."""
    board = chess.Board("r1bqk2r/pppp1ppp/2nbpn2/8/3PP3/2PB1N2/PP3PPP/RNBQ1RK1 b kq - 6 6")
    moves = [board.parse_san("Be7")]
    after = board.copy()
    after.push(moves[0])
    moves.append(after.parse_san("e5"))
    after.push(moves[1])
    moves.append(after.parse_san("Nd5"))
    assert describe_line(board, moves) == (
        "le fou noir va de d6 en e7, puis le pion blanc va d'e4 en e5, "
        "puis le cavalier noir va de f6 en d5"
    )


def test_no_username_sent(request_for: Callable[..., CoachRequest]) -> None:
    """Aucun pseudo n'est envoyé au fournisseur de LLM."""
    text = "\n".join(m["content"] for m in build_messages(request_for()))
    assert "SecretWhite" not in text and "SecretBlack" not in text


def test_styles_change_instructions(request_for: Callable[..., CoachRequest]) -> None:
    """Les trois styles donnent des consignes différentes (longueur, tutoiement)."""
    systems = {s: build_messages(request_for(s))[0]["content"] for s in CoachStyle}
    assert len(set(systems.values())) == 3
    assert "3 ou 4 phrases au total, jamais plus, 70 mots au plus" in systems[CoachStyle.COACH]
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
    assert game_phase(chess.Board(fen)).label.lower() == phase


# --- Chaîne de modèles --------------------------------------------------------------------


class FakeClient:
    """Faux client : réponses ou erreurs scriptées par modèle ; garde la trace des appels."""

    def __init__(self, behaviour: dict[str, Any]) -> None:
        self.behaviour = behaviour
        self.calls: list[tuple[str, str]] = []
        self.efforts: list[str] = []  # effort demandé à chaque appel

    def complete(
        self,
        messages: list[dict[str, str]],
        model: str,
        api_key: str,
        timeout: float,
        effort: str = "low",
    ) -> str:
        self.calls.append((model, api_key))
        self.efforts.append(effort)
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
    assert "Claude (clé API) : clé refusée" in message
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
            self,
            messages: list[dict[str, str]],
            model: str,
            api_key: str,
            timeout: float,
            effort: str = "low",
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
            self,
            messages: list[dict[str, str]],
            model: str,
            api_key: str,
            timeout: float,
            effort: str = "low",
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


class SlowClient(FakeClient):
    """Faux client dont certains modèles répondent tard (`delays`, en s) ou jamais (`None`)."""

    def __init__(self, behaviour: dict[str, Any], delays: dict[str, float | None]) -> None:
        super().__init__(behaviour)
        self.delays = delays
        self.release = threading.Event()

    def complete(
        self,
        messages: list[dict[str, str]],
        model: str,
        api_key: str,
        timeout: float,
        effort: str = "low",
    ) -> str:
        delay = self.delays.get(model, 0.0)
        if delay is None:
            self.release.wait(5)  # ne répond pas (ignore le délai demandé, comme litellm)
        elif delay:
            self.release.wait(delay)
        return super().complete(messages, model, api_key, timeout, effort)


def test_slow_model_hands_over_to_next(request_for: Callable[..., CoachRequest]) -> None:
    """Gemini muet au-delà du délai court : Groq est lancé et sa réponse est gardée."""
    client = SlowClient({"g": "Gemini.", "q": "Groq."}, {"g": None})
    keys = MemoryKeyStore({"gemini": "a", "groq": "c"})
    started = time.monotonic()
    response = Coach(MODELS, keys, client, quick_timeout=0.2).comment(request_for())
    client.release.set()
    assert time.monotonic() - started < 2
    assert response.provider == "groq"
    assert response.failures == ("Gemini (Google) : délai dépassé",)


def test_slow_model_still_answers_when_the_next_fail(
    request_for: Callable[..., CoachRequest],
) -> None:
    """L'appel lent n'est pas abandonné : si les suivants échouent, on attend sa réponse."""
    client = SlowClient(
        {"g": "Gemini, en retard.", "q": ProviderError("rate_limit", "429")}, {"g": 0.5}
    )
    keys = MemoryKeyStore({"gemini": "a", "groq": "c"})
    response = Coach(MODELS, keys, client, timeout=5, quick_timeout=0.1).comment(request_for())
    assert (response.provider, response.text) == ("gemini", "Gemini, en retard.")
    assert response.failures == ("Groq : quota dépassé",)
    assert [model for model, _ in client.calls] == ["q", "g"]  # un seul appel à Gemini


def test_nobody_answers_hard_deadline(request_for: Callable[..., CoachRequest]) -> None:
    """Aucun modèle ne répond : échec à l'échéance longue, sans attendre les appels bloqués."""
    client = SlowClient({"g": "x", "q": "x"}, {"g": None, "q": None})
    keys = MemoryKeyStore({"gemini": "a", "groq": "c"})
    started = time.monotonic()
    with pytest.raises(CoachError) as excinfo:
        Coach(MODELS, keys, client, timeout=0.3, quick_timeout=0.1).comment(request_for())
    client.release.set()
    assert time.monotonic() - started < 2
    assert "Gemini (Google) : délai dépassé" in str(excinfo.value)
    assert "Groq : délai dépassé" in str(excinfo.value)


def test_unexpected_client_error_falls_back(request_for: Callable[..., CoachRequest]) -> None:
    """Une exception inattendue d'un fournisseur ne casse pas la chaîne."""
    client = FakeClient({"g": RuntimeError("bizarre"), "q": "Groq."})
    keys = MemoryKeyStore({"gemini": "a", "groq": "c"})
    response = Coach(MODELS, keys, client).comment(request_for())
    assert response.provider == "groq"
    assert response.failures == ("Gemini (Google) : erreur",)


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


def test_clean_text_restores_apostrophes_replaced_by_spaces() -> None:
    """« C est » (Gemini lite) redevient « C'est », sans toucher aux colonnes et aux cases."""
    assert clean_text("C est un bon coup. C était d ailleurs le meilleur, qu il fallait.") == (
        "C'est un bon coup. C'était d'ailleurs le meilleur, qu'il fallait."
    )
    assert clean_text("L avantage est net, j ai vu, n est-ce pas ?") == (
        "L'avantage est net, j'ai vu, n'est-ce pas ?"
    )
    for text in (
        "La colonne d est ouverte.",
        "Le fou va en d et prend.",
        "La tour en h est forte.",
        "Le pion c avance.",
        "Le pion c est pris.",
        "Le pion d a avancé.",
    ):
        assert clean_text(text) == text


# --- Claude (abonnement Claude Code, clé API) ---------------------------------------------


class FakeClaudeCode(FakeClient):
    """Faux Claude Code : installé ou non."""

    def __init__(self, behaviour: dict[str, Any], installed: bool = True) -> None:
        super().__init__(behaviour)
        self.installed = installed

    def available(self) -> bool:
        return self.installed


CLAUDE_CHAIN = [CoachModel("claude-code", "claude-sonnet-5-5"), CoachModel("gemini", "g")]


def test_claude_code_needs_no_key(request_for: Callable[..., CoachRequest]) -> None:
    """Claude Code installé répond sans clé, par son propre client."""
    claude = FakeClaudeCode({"claude-sonnet-5-5": "Très bon coup."})
    other = FakeClient({"g": "Gemini"})
    coach = Coach(CLAUDE_CHAIN, MemoryKeyStore({"gemini": "k"}), other, claude_code=claude)
    response = coach.comment(request_for())
    assert (response.provider, response.text) == ("claude-code", "Très bon coup.")
    assert claude.calls == [("claude-sonnet-5-5", "")] and other.calls == []


def test_claude_code_not_installed_is_skipped(request_for: Callable[..., CoachRequest]) -> None:
    """Claude Code absent : sauté comme un fournisseur sans clé, au test aussi."""
    claude = FakeClaudeCode({}, installed=False)
    coach = Coach(
        CLAUDE_CHAIN,
        MemoryKeyStore({"gemini": "k"}),
        FakeClient({"g": "Gemini"}),
        claude_code=claude,
    )
    assert coach.comment(request_for()).provider == "gemini"
    first = coach.check(timeout=2)[0]
    assert (first.ok, first.kind, first.reason) == (False, "no_key", "non installé : sauté")
    with pytest.raises(CoachError, match="Claude Code"):
        Coach(CLAUDE_CHAIN[:1], MemoryKeyStore(), claude_code=claude).comment(request_for())


def test_claude_api_sends_effort_and_no_temperature(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude par clé API : effort low (Sonnet 5.5 refuse une autre température que 1)."""
    import litellm

    seen: list[dict[str, Any]] = []

    class Response:
        class _Choice:
            class message:
                content = "OK"

        choices = (_Choice(),)

    def complete(**kwargs: Any) -> Response:
        seen.append(kwargs)
        return Response()

    monkeypatch.setattr(litellm, "completion", complete)
    LiteLLMClient().complete([], "anthropic/claude-sonnet-5-5", "k", 5.0)
    LiteLLMClient().complete([], "gemini/gemini-flash-lite-latest", "k", 5.0)
    LiteLLMClient().complete([], "anthropic/claude-opus-5-5", "k", 5.0, "max")
    LiteLLMClient().complete([], "gemini/gemini-flash-lite-latest", "k", 5.0, "max")
    assert seen[0]["reasoning_effort"] == "low" and "temperature" not in seen[0]
    assert seen[1]["temperature"] == 0.4 and "reasoning_effort" not in seen[1]
    assert seen[2]["reasoning_effort"] == "max" and "temperature" not in seen[2]
    assert seen[3]["temperature"] == 0.4 and "reasoning_effort" not in seen[3]


def test_claude_effort_is_chosen_but_check_stays_low(
    request_for: Callable[..., CoachRequest],
) -> None:
    """Effort choisi dans ⚙ Paramètres : envoyé à Claude, modifiable pour les commentaires
    suivants ; le test des clés reste en effort faible (il vérifie seulement la réponse)."""
    claude = FakeClaudeCode({"claude-sonnet-5-5": "Très bon coup."})
    coach = Coach(CLAUDE_CHAIN, MemoryKeyStore(), FakeClient({}), claude_code=claude, effort="high")
    coach.comment(request_for())
    coach.effort = "max"
    coach.comment(request_for())
    assert coach.check(timeout=2)[0].ok
    assert claude.efforts == ["high", "max", "low"]


# --- Client Claude Code (commande claude -p) ----------------------------------------------


class Completed:
    def __init__(self, stdout: str, stderr: str = "") -> None:
        self.stdout, self.stderr = stdout, stderr


def run_claude(
    monkeypatch: pytest.MonkeyPatch,
    outcome: Any,
    env: dict[str, str] | None = None,
    effort: str = "low",
) -> tuple[str, dict[str, Any]]:
    """Appelle `ClaudeCodeClient` avec un faux `processes.run` ; renvoie le texte et l'appel."""
    from chess_analyzer.coach import claude_code, processes

    seen: dict[str, Any] = {}

    def run(args: list[str], **kwargs: Any) -> Completed:
        seen.update(kwargs, args=args)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(processes, "run", run)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    messages = [{"role": "system", "content": "Consignes"}, {"role": "user", "content": "Faits"}]
    client = claude_code.ClaudeCodeClient(command="/opt/claude")
    return client.complete(messages, "claude-sonnet-5-5", "", 9.0, effort), seen


def test_claude_code_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """Modèle, effort, consignes, sans outils ; faits sur l'entrée standard, dossier vide,
    jamais de clé API dans l'environnement (l'abonnement paie, pas l'usage)."""
    from chess_analyzer.coach.claude_code import WORK_DIR

    ok = Completed('{"result": "Bon coup.", "is_error": false}')
    text, seen = run_claude(monkeypatch, ok, {"ANTHROPIC_API_KEY": "sk-test", "LANG": "fr"})
    assert text == "Bon coup."
    args = seen["args"]
    assert args[:2] == ["/opt/claude", "-p"]
    pairs = dict(zip(args[2::2], args[3::2], strict=False))
    assert pairs["--model"] == "claude-sonnet-5-5" and pairs["--effort"] == "low"
    assert args[args.index("--system-prompt") + 1] == "Consignes"
    assert args[args.index("--tools") + 1] == "" and "--strict-mcp-config" in args
    assert (seen["input"], seen["timeout"], seen["cwd"]) == ("Faits", 9.0, WORK_DIR)
    assert "ANTHROPIC_API_KEY" not in seen["env"] and seen["env"]["LANG"] == "fr"


def test_claude_code_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    """L'effort choisi est passé à la commande (sinon celui de ~/.claude/settings.json)."""
    ok = Completed('{"result": "Bon coup.", "is_error": false}')
    _, seen = run_claude(monkeypatch, ok, effort="xhigh")
    args = seen["args"]
    assert args[args.index("--effort") + 1] == "xhigh"


FABLE_CREDITS = (
    "Fable 5.2 requires usage credits. Switch to another model, or manage usage credits at "
    "https://claude.ai/settings/usage?from=cc_cli_limit_message, to continue."
)


@pytest.mark.parametrize(
    ("outcome", "kind"),
    [
        (Completed('{"result": "You\'ve hit your 5-hour limit", "is_error": true}'), "rate_limit"),
        (Completed('{"result": "Not logged in · Please run /login", "is_error": true}'), "auth"),
        # Message réel (06/12/2026) : « limit » n'est que dans l'adresse, c'est un modèle payant.
        (Completed(json.dumps({"result": FABLE_CREDITS, "is_error": True})), "billing"),
        (Completed('{"result": "", "is_error": false}'), "empty"),
        (Completed("", "Error: boom"), "other"),
        (FileNotFoundError("claude"), "not_installed"),
        (ClosingError("application en cours de fermeture"), "unavailable"),
    ],
)
def test_claude_code_errors(monkeypatch: pytest.MonkeyPatch, outcome: Any, kind: str) -> None:
    with pytest.raises(ProviderError) as excinfo:
        run_claude(monkeypatch, outcome)
    assert excinfo.value.kind == kind


def test_claude_code_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    with pytest.raises(ProviderError) as excinfo:
        run_claude(monkeypatch, subprocess.TimeoutExpired("claude", 9.0))
    assert excinfo.value.kind == "timeout"


@pytest.mark.parametrize(
    ("kind", "message", "expected"),
    [
        ("auth", "Not logged in · Please run /login", "connexion à refaire : lance claude dans"),
        (
            "rate_limit",
            "You've hit your 5-hour limit · resets 2pm (Europe/Paris)",
            "(reprise à 14 h)",
        ),
        ("rate_limit", "limit · resets 9:30am", "(reprise à 9 h 30)"),
        ("rate_limit", "limit · resets 12am", "(reprise à 0 h)"),
        ("timeout", "", "délai dépassé"),
        ("billing", FABLE_CREDITS, "modèle hors abonnement (crédits d'utilisation requis)"),
    ],
)
def test_claude_code_failure_reasons(kind: str, message: str, expected: str) -> None:
    """Claude Code dit quoi faire (pas de « clé refusée » : il n'a pas de clé)."""
    assert expected in failure_reason("claude-code", kind, message)
    assert failure_reason("groq", "auth", message) == "clé refusée"


def test_claude_code_logged_out_is_reported(request_for: Callable[..., CoachRequest]) -> None:
    """Déconnecté : un autre modèle répond, et la raison est donnée sous le commentaire."""
    claude = FakeClaudeCode({"claude-sonnet-5-5": ProviderError("auth", "Not logged in")})
    coach = Coach(
        CLAUDE_CHAIN,
        MemoryKeyStore({"gemini": "k"}),
        FakeClient({"g": "Gemini"}),
        claude_code=claude,
    )
    response = coach.comment(request_for())
    assert response.provider == "gemini"
    reason = "connexion à refaire : lance claude dans un terminal, puis /login"
    assert response.failures == (f"Claude Code (abonnement) : {reason}",)


def test_only_preferred_has_no_fallback(request_for: Callable[..., CoachRequest]) -> None:
    """Préparation à l'avance : le modèle privilégié (1er avec sa clé) seul, sans repli."""
    client = FakeClient({"g": "x", "m": ProviderError("rate_limit", "429"), "q": "Repli."})
    coach = Coach(MODELS, MemoryKeyStore({"anthropic": "km", "groq": "kq"}), client)
    with pytest.raises(CoachError):
        coach.comment(request_for(), only_preferred=True)
    assert client.calls == [("m", "km")]
    assert coach.comment(request_for()).text == "Repli."
    client.behaviour["m"] = "Bien joué."
    assert coach.comment(request_for(), only_preferred=True).provider == "anthropic"


def test_only_preferred_does_not_wait_long(request_for: Callable[..., CoachRequest]) -> None:
    """Modèle muet : deux fois le délai rapide au plus (une partie ouverte peut l'attendre)."""

    class SlowClient(FakeClient):
        def complete(
            self,
            messages: list[dict[str, str]],
            model: str,
            api_key: str,
            timeout: float,
            effort: str = "low",
        ) -> str:
            assert timeout == pytest.approx(0.4)
            time.sleep(0.6)
            return "trop tard"

    coach = Coach(MODELS, MemoryKeyStore({"gemini": "a"}), SlowClient({}), quick_timeout=0.2)
    started = time.monotonic()
    with pytest.raises(CoachError):
        coach.comment(request_for(), only_preferred=True)
    assert time.monotonic() - started < 0.55
