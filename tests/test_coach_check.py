"""Coach : litellm chargé seulement si besoin, test dans un processus à part, test réduit."""

import json
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import Any

import pytest

from chess_analyzer.coach import check_worker, llm_client
from chess_analyzer.coach.llm_client import Coach, ProviderError
from chess_analyzer.config.secrets import MemoryKeyStore
from chess_analyzer.models import CoachModel, ModelCheck

CLAUDE = CoachModel("claude-code", "claude-sonnet-5-5")
LITE = CoachModel("gemini", "gemini/lite")
FLASH = CoachModel("gemini", "gemini/flash")
GROQ = CoachModel("groq", "groq/oss")
CHAIN = (CLAUDE, LITE, FLASH, GROQ)
KEYS = {"gemini": "cle-gemini", "groq": "cle-groq"}


class FakeClaude:
    """Faux Claude Code : installé ou non, réponse ou erreur."""

    def __init__(self, answer: str | Exception = "OK", installed: bool = True) -> None:
        self.answer, self.installed = answer, installed
        self.calls = 0

    def available(self) -> bool:
        return self.installed

    def complete(self, messages: Any, model: str, api_key: str, timeout: float, *_: Any) -> str:
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Remote:
    """Faux processus de test : note les modèles demandés ; `down` : ceux en panne."""

    def __init__(self, down: Sequence[CoachModel] = ()) -> None:
        self.down = set(down)
        self.batches: list[list[CoachModel]] = []

    def __call__(self, models: Sequence[CoachModel], timeout: float) -> list[ModelCheck]:
        self.batches.append(list(models))
        return [
            ModelCheck(m.provider, m.model, False, "rate_limit", "quota dépassé")
            if m in self.down
            else ModelCheck(m.provider, m.model, True, None, "fonctionne", "", 0.5)
            for m in models
        ]


@pytest.fixture(autouse=True)
def litellm_not_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Comme au démarrage, même si un autre test a importé litellm."""
    monkeypatch.setattr(llm_client, "litellm_loaded", lambda: False)


def forbidden() -> None:
    raise AssertionError("litellm ne devait pas être importé")


def make(claude: FakeClaude, remote: Remote, loader: Any = forbidden) -> Coach:
    keys = MemoryKeyStore(dict(KEYS))
    return Coach(CHAIN, keys, claude_code=claude, remote_check=remote, loader=loader)


# --- Processus à part --------------------------------------------------------------------------


def test_check_uses_another_process_for_litellm() -> None:
    remote = Remote(down=[FLASH])
    checks = make(FakeClaude(), remote).check()
    assert [(c.model, c.ok) for c in checks] == [
        (CLAUDE.model, True),
        (LITE.model, True),
        (FLASH.model, False),
        (GROQ.model, True),
    ]
    assert remote.batches == [[LITE, FLASH, GROQ]]


def test_check_runs_here_when_litellm_is_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_client, "litellm_loaded", lambda: True)
    called: list[str] = []

    def complete(self: Any, messages: Any, model: str, api_key: str, *_: Any) -> str:
        called.append(model)
        return "OK"

    monkeypatch.setattr(llm_client.LiteLLMClient, "complete", complete)
    remote = Remote()
    assert all(c.ok for c in make(FakeClaude(), remote).check())
    assert remote.batches == [] and len(called) == 3


def test_models_without_key_are_not_sent_to_the_process() -> None:
    remote = Remote()
    coach = Coach(CHAIN, MemoryKeyStore({}), claude_code=FakeClaude(), remote_check=remote)
    assert [c.kind for c in coach.check()] == [None, "no_key", "no_key", "no_key"]
    assert remote.batches == []


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (TimeoutError(), "timeout"),
        (subprocess.CalledProcessError(1, "python"), "other"),
        (json.JSONDecodeError("x", "", 0), "other"),
    ],
)
def test_failed_process_is_reported(error: Exception, kind: str) -> None:
    """Processus de test en échec : ses modèles sont en erreur, les autres gardent leur résultat."""

    def broken(models: Sequence[CoachModel], timeout: float) -> list[ModelCheck]:
        raise error

    coach = Coach(CHAIN, MemoryKeyStore(dict(KEYS)), claude_code=FakeClaude(), remote_check=broken)
    checks = coach.check()
    assert checks[0].ok
    assert [c.kind for c in checks[1:]] == [kind] * 3


def test_worker_answers_with_the_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """La réponse du processus ne contient jamais la clé, même citée dans l'erreur."""

    def complete(self: Any, messages: Any, model: str, api_key: str, *_: Any) -> str:
        if model == FLASH.model:
            raise ProviderError("auth", f"API key {api_key} not valid")
        return "OK"

    monkeypatch.setattr(llm_client.LiteLLMClient, "complete", complete)
    monkeypatch.setattr(llm_client, "preload", lambda: None)
    monkeypatch.setattr(llm_client, "litellm_loaded", lambda: True)
    request = json.dumps({"models": [[m.provider, m.model] for m in (LITE, FLASH)], "timeout": 2})
    answer = check_worker.check(request, MemoryKeyStore(dict(KEYS)))
    checks = [ModelCheck(**item) for item in json.loads(answer)]
    assert [(c.ok, c.kind) for c in checks] == [(True, None), (False, "auth")]
    assert "cle-gemini" not in answer


def test_run_sends_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ni dans les arguments, ni sur l'entrée standard du processus."""
    seen: dict[str, Any] = {}

    def fake_run(args: list[str], **kwargs: Any) -> Any:
        seen.update(args=args, **kwargs)
        item = {"provider": "gemini", "model": LITE.model, "ok": True, "kind": None}
        item |= {"reason": "fonctionne", "detail": "", "duration_s": 0.4}
        return subprocess.CompletedProcess(args, 0, json.dumps([item]), "")

    monkeypatch.setattr(check_worker.processes, "run", fake_run)
    (result,) = check_worker.run([LITE], 4)
    assert result.ok and result.duration_s == 0.4
    assert json.loads(seen["input"]) == {"models": [["gemini", LITE.model]], "timeout": 4}
    assert seen["timeout"] > 4 and seen["args"][0] == sys.executable


def test_run_reports_a_process_that_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(args: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(check_worker.processes, "run", hang)
    with pytest.raises(TimeoutError):
        check_worker.run([LITE], 4)


def test_worker_process_for_real() -> None:
    """Le vrai processus, sans aucun modèle : démarre, répond une liste vide, rien d'autre."""
    assert check_worker.run([], 1) == []


def test_worker_keeps_stdout_clean(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """litellm écrit parfois sur la sortie standard : seul le résultat doit y arriver."""

    def noisy(request: str) -> str:
        print("Give Feedback / Get Help")
        return "[]"

    monkeypatch.setattr(check_worker, "check", noisy)
    monkeypatch.setattr(sys, "stdin", type("In", (), {"read": staticmethod(lambda: "{}")}))
    assert check_worker.main() == 0
    assert capsys.readouterr().out == "[]\n"


# --- Délai du test de Claude Code ----------------------------------------------------------------


class SlowClaude(FakeClaude):
    """Claude Code qui démarre à froid : répond après `delay` secondes."""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay
        self.timeouts: list[float] = []

    def complete(self, messages: Any, model: str, api_key: str, timeout: float, *_: Any) -> str:
        self.timeouts.append(timeout)
        time.sleep(self.delay)
        return super().complete(messages, model, api_key, timeout)


def test_slow_claude_code_start_is_not_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Au lancement, claude démarre à froid et dépassait 4 s : le coach était déclaré
    « délai dépassé » alors qu'il fonctionnait (07/12/2026). Il a son propre délai."""
    monkeypatch.setattr(llm_client, "CLAUDE_CODE_CHECK_TIMEOUT_S", 0.5)
    claude = SlowClaude(0.2)
    checks = make(claude, Remote()).check_main(timeout=0.05)
    assert checks[0].model == CLAUDE.model and checks[0].ok
    assert claude.timeouts == [0.5]  # le délai donné à la commande aussi


def test_claude_code_still_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_client, "CLAUDE_CODE_CHECK_TIMEOUT_S", 0.1)
    started = time.monotonic()
    [check] = make(SlowClaude(1.0), Remote()).check(timeout=0.05, models=[CLAUDE])
    assert time.monotonic() - started < 0.5
    assert (check.ok, check.kind, check.detail) == (False, "timeout", "Pas de réponse en 0 s")


def test_other_models_keep_their_own_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le délai plus long de Claude Code ne profite pas aux autres modèles testés ici."""
    monkeypatch.setattr(llm_client, "litellm_loaded", lambda: True)
    monkeypatch.setattr(llm_client, "CLAUDE_CODE_CHECK_TIMEOUT_S", 0.6)

    def complete(self: Any, messages: Any, model: str, *_: Any) -> str:
        time.sleep(0.3)
        return "OK"

    monkeypatch.setattr(llm_client.LiteLLMClient, "complete", complete)
    checks = make(SlowClaude(0.4), Remote()).check(timeout=0.1, models=[CLAUDE, LITE])
    assert [(c.ok, c.kind) for c in checks] == [(True, None), (False, "timeout")]


# --- Test réduit du démarrage --------------------------------------------------------------------


def test_startup_tests_only_the_main_engine_and_the_first_fallback() -> None:
    """Claude Code et Gemini répondent : deux appels (au lieu de quatre), Groq n'est pas appelé."""
    claude, remote = FakeClaude(), Remote()
    checks = make(claude, remote).check_main()
    assert [c.model for c in checks] == [CLAUDE.model, LITE.model]
    assert claude.calls == 1 and remote.batches == [[LITE]]


def test_startup_tries_the_next_model_of_a_failing_engine() -> None:
    """Un moteur fonctionne si l'un de ses modèles répond (règle de ⚙ Paramètres)."""
    remote = Remote(down=[LITE])
    checks = make(FakeClaude(), remote).check_main()
    assert [(c.model, c.ok) for c in checks] == [
        (CLAUDE.model, True),
        (LITE.model, False),
        (FLASH.model, True),
    ]
    assert remote.batches == [[LITE], [FLASH]]


def test_startup_keeps_the_fallback_failure_when_the_main_engine_works() -> None:
    remote = Remote(down=[LITE, FLASH])
    checks = make(FakeClaude(), remote).check_main()
    assert [c.ok for c in checks] == [True, False, False]
    assert GROQ not in [m for batch in remote.batches for m in batch]


def test_startup_tests_everything_when_both_fail() -> None:
    claude = FakeClaude(ProviderError("auth", "Not logged in"))
    remote = Remote(down=[LITE, FLASH])
    checks = make(claude, remote).check_main()
    assert [(c.model, c.ok) for c in checks] == [
        (CLAUDE.model, False),
        (LITE.model, False),
        (FLASH.model, False),
        (GROQ.model, True),
    ]
    assert claude.calls == 1  # pas rappelé


def test_startup_skips_engines_without_key() -> None:
    """Claude Code absent : le principal est Gemini, le 1er repli Groq."""
    remote = Remote()
    checks = make(FakeClaude(installed=False), remote).check_main()
    assert [c.model for c in checks] == [LITE.model, GROQ.model]


def test_startup_without_any_key() -> None:
    coach = Coach(CHAIN, MemoryKeyStore({}), claude_code=FakeClaude(installed=False))
    assert [c.kind for c in coach.check_main()] == ["no_key"] * 4


# --- litellm seulement si besoin -----------------------------------------------------------------


def comment(coach: Coach, monkeypatch: pytest.MonkeyPatch) -> Any:
    from chess_analyzer.coach import prompt

    monkeypatch.setattr(prompt, "build_messages", lambda request: [])
    return coach.comment(None)  # type: ignore[arg-type]


def test_comment_by_claude_code_never_loads_litellm(monkeypatch: pytest.MonkeyPatch) -> None:
    response = comment(make(FakeClaude("Bien joué."), Remote()), monkeypatch)
    assert (response.provider, response.text) == ("claude-code", "Bien joué.")


def test_fallback_loads_litellm_before_the_clock_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """L'import (3 s) n'est pas compté dans le délai du modèle : le suivant n'est pas appelé."""
    called: list[str] = []
    loaded: list[int] = []

    def complete(self: Any, messages: Any, model: str, api_key: str, *_: Any) -> str:
        called.append(model)
        return "Réponse."

    def loader() -> None:
        time.sleep(0.3)  # plus long que le délai rapide
        loaded.append(1)
        monkeypatch.setattr(llm_client, "litellm_loaded", lambda: True)

    monkeypatch.setattr(llm_client.LiteLLMClient, "complete", complete)
    coach = Coach(
        CHAIN,
        MemoryKeyStore(dict(KEYS)),
        claude_code=FakeClaude(ProviderError("auth", "Not logged in")),
        quick_timeout=0.1,
        loader=loader,
    )
    assert comment(coach, monkeypatch).provider == "gemini"
    assert called == [LITE.model] and loaded == [1]


def test_slow_claude_answer_during_the_import_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude répond pendant l'import de litellm : Gemini n'est pas appelé (quota)."""

    class Slow(FakeClaude):
        def complete(self, *args: Any) -> str:
            time.sleep(0.2)
            return "Enfin."

    coach = Coach(
        CHAIN,
        MemoryKeyStore(dict(KEYS)),
        claude_code=Slow(),
        quick_timeout=0.05,
        loader=lambda: time.sleep(0.5),
    )
    assert comment(coach, monkeypatch).text == "Enfin."


def test_claude_answer_is_not_held_up_by_the_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude répond juste après le délai rapide : sa réponse est rendue sans attendre la fin de
    l'import de litellm (vu le 06/12/2026 : commentaire prêt en 6 s, affiché en 13 s)."""
    release = threading.Event()

    class Slow(FakeClaude):
        def complete(self, *args: Any) -> str:
            time.sleep(0.2)
            return "Enfin."

    coach = Coach(
        CHAIN,
        MemoryKeyStore(dict(KEYS)),
        claude_code=Slow(),
        quick_timeout=0.05,
        loader=lambda: release.wait(5),
    )
    started = time.monotonic()
    try:
        response = comment(coach, monkeypatch)
    finally:
        release.set()
    assert response.text == "Enfin." and response.provider == "claude-code"
    assert time.monotonic() - started < 1.0


def test_claude_failing_during_the_import_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude échoue pendant l'import : Gemini est appelé une fois litellm importé."""
    called: list[str] = []

    class Failing(FakeClaude):
        def complete(self, *args: Any) -> str:
            time.sleep(0.1)
            raise ProviderError("rate_limit", "You've hit your 5-hour limit")

    def complete(self: Any, messages: Any, model: str, api_key: str, *_: Any) -> str:
        called.append(model)
        return "Réponse de Gemini."

    def loader() -> None:
        time.sleep(0.3)
        monkeypatch.setattr(llm_client, "litellm_loaded", lambda: True)

    monkeypatch.setattr(llm_client.LiteLLMClient, "complete", complete)
    coach = Coach(
        CHAIN,
        MemoryKeyStore(dict(KEYS)),
        claude_code=Failing(),
        quick_timeout=0.05,
        loader=loader,
    )
    response = comment(coach, monkeypatch)
    assert (response.provider, called) == ("gemini", [LITE.model])
    assert any("limite de l'abonnement" in failure for failure in response.failures)


def test_import_error_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """Import de litellm impossible pendant un appel lent qui échoue : l'erreur remonte."""

    class Failing(FakeClaude):
        def complete(self, *args: Any) -> str:
            time.sleep(0.1)
            raise ProviderError("auth", "Not logged in")

    def loader() -> None:
        raise ImportError("litellm")

    coach = Coach(
        CHAIN,
        MemoryKeyStore(dict(KEYS)),
        claude_code=Failing(),
        quick_timeout=0.05,
        loader=loader,
    )
    with pytest.raises(ImportError):
        comment(coach, monkeypatch)


@pytest.mark.parametrize(("installed", "expected"), [(True, 0), (False, 1)])
def test_preload_only_if_the_preferred_model_needs_it(installed: bool, expected: int) -> None:
    loaded: list[int] = []
    coach = make(FakeClaude(installed=installed), Remote(), lambda: loaded.append(1))
    coach.preload_if_preferred()
    assert len(loaded) == expected


def test_price_table_is_not_downloaded() -> None:
    """litellm ne va pas chercher sa table des prix sur GitHub."""
    import os

    assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"


def test_slow_call_does_not_delay_the_exit() -> None:
    """Fermer pendant un appel lent : le processus se termine sans attendre la réponse (12 s
    mesurées avant, 30 s au plus)."""
    code = (
        "import threading, time\n"
        "from chess_analyzer.coach import llm_client, prompt\n"
        "from chess_analyzer.config.secrets import MemoryKeyStore\n"
        "from chess_analyzer.models import CoachModel\n"
        "prompt.build_messages = lambda request: []\n"
        "class Slow:\n"
        "    def complete(self, *args): time.sleep(20); return 'x'\n"
        "coach = llm_client.Coach([CoachModel('gemini', 'x')],"
        " MemoryKeyStore({'gemini': 'k'}), Slow())\n"
        "threading.Thread(target=lambda: coach.comment(None), daemon=True).start()\n"
        "time.sleep(0.3)\n"
    )
    started = time.monotonic()
    assert subprocess.run([sys.executable, "-c", code], timeout=15, check=False).returncode == 0
    assert time.monotonic() - started < 10
