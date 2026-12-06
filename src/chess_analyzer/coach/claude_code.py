"""Claude par l'abonnement claude.ai, sans clé API : la commande `claude -p` de Claude Code.

Testé le 28/11/2026 (Claude Code 2.1.332, connexion claude.ai) puis mesuré par le banc
d'essai v7 (`TEMP/banc-coach/`, 29/11/2026, 58 positions, arbitre Opus à l'aveugle) :
**Sonnet effort `low`** donne la meilleure note (8,1/10, 2 % d'erreurs graves) en 3,4 s
(98 % des réponses en moins de 6 s, aucun échec). Sonnet medium n'est pas meilleur (8,2) et
plus lent par moments ; Opus low 7,5 en 6,7 s ; Haiku low 4,1 (erreurs d'échecs). C'est le
réglage par défaut ; modèle et effort se choisissent dans ⚙ Paramètres (`config/settings.py`).

Règles d'appel :

- `--effort` **toujours** donné : sinon c'est l'`effortLevel` de `~/.claude/settings.json`
  de l'utilisateur qui s'applique (xhigh chez Florian : 2 à 4 fois plus lent, pas mieux) ;
- lancé **depuis un dossier vide** : sinon le `CLAUDE.md` du dossier courant est chargé ;
- sans outils, sans MCP, sans session gardée ; message système remplacé (`--system-prompt`),
  message de l'utilisateur sur l'entrée standard ; `--bare` exclu (il exige une clé API) ;
- `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` retirés de l'environnement : l'appel passe par
  l'abonnement, jamais par une clé facturée à l'usage ;
- lancé par `processes.run` : arrêté à la fermeture de l'application.

Test manuel : `python -m chess_analyzer.coach.claude_code "Réponds juste : OK"`.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from chess_analyzer.coach import processes
from chess_analyzer.coach.llm_client import ProviderError
from chess_analyzer.config.settings import DEFAULT_CLAUDE_EFFORT, DEFAULT_CLAUDE_MODEL

# Dossier vide d'où la commande est lancée (pas de CLAUDE.md, pas de projet).
WORK_DIR = Path(tempfile.gettempdir()) / "chess-analyzer-claude-code"
# Variables qui feraient payer à l'usage au lieu de l'abonnement.
_BILLED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def find_claude() -> str | None:
    """Chemin de la commande `claude`, ou `None` si Claude Code n'est pas installé.

    `~/.local/bin` (installation officielle) n'est pas toujours dans le `PATH` d'une
    application lancée depuis le menu : on l'y cherche aussi.
    """
    found = shutil.which("claude")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "claude"
    return str(local) if local.is_file() and os.access(local, os.X_OK) else None


def _error_kind(message: str) -> str:
    """Genre d'erreur (`KIND_LABELS`) d'après le message de Claude Code."""
    text = message.lower()
    # « Fable 5.2 requires usage credits… https://claude.ai/settings/usage?from=cc_cli_limit_message »
    # (06/12/2026) : modèle hors abonnement, pas une limite atteinte (« limit » est dans l'adresse).
    if "credit" in text or "billing" in text:
        return "billing"
    if "limit" in text or "quota" in text:
        return "rate_limit"  # « You've hit your 5-hour limit · resets 2pm »
    if "log in" in text or "login" in text or "auth" in text or "credential" in text:
        return "auth"
    if "overloaded" in text or "529" in text or "503" in text:
        return "unavailable"
    return "other"


class ClaudeCodeClient:
    """`LLMClient` qui appelle `claude -p` ; `api_key` est ignorée (abonnement)."""

    def __init__(self, command: str | None = None) -> None:
        self._command = command

    def available(self) -> bool:
        """Claude Code est-il installé ? (la connexion au compte n'est vérifiée qu'à l'appel)"""
        return bool(self._command or find_claude())

    def complete(
        self,
        messages: list[dict[str, str]],
        model: str,
        api_key: str,
        timeout: float,
        effort: str = DEFAULT_CLAUDE_EFFORT,
    ) -> str:
        command = self._command or find_claude()
        if not command:
            raise ProviderError("not_installed", "commande claude introuvable")
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        user = "\n\n".join(m["content"] for m in messages if m["role"] != "system")
        args = [
            command, "-p",
            "--model", model,
            "--effort", effort,
            "--tools", "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--output-format", "json",
        ]  # fmt: skip
        if system:
            args += ["--system-prompt", system]
        env = {k: v for k, v in os.environ.items() if k not in _BILLED_ENV}
        WORK_DIR.mkdir(exist_ok=True)
        try:
            # Par `processes` : arrêté à la fermeture de l'application (sinon il continuait seul).
            done = processes.run(args, input=user, timeout=timeout, cwd=WORK_DIR, env=env)
        except subprocess.TimeoutExpired as exc:
            raise ProviderError("timeout", f"pas de réponse en {timeout:.0f} s") from exc
        except processes.ClosingError as exc:
            raise ProviderError("unavailable", str(exc)) from exc
        except OSError as exc:
            raise ProviderError("not_installed", str(exc)) from exc
        try:
            data = json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            detail = (done.stderr or done.stdout).strip()[:300]
            raise ProviderError(_error_kind(detail), detail or "réponse illisible") from exc
        result = str(data.get("result") or "")
        if data.get("is_error"):
            raise ProviderError(_error_kind(result), result[:300] or "erreur de Claude Code")
        if not result.strip():
            raise ProviderError("empty", "réponse vide")
        return result


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : envoie un message à Claude Code et affiche la réponse."""
    import argparse
    import time

    parser = argparse.ArgumentParser(description="Appelle Claude par l'abonnement (claude -p).")
    parser.add_argument("text", help="message de l'utilisateur")
    parser.add_argument("--model", default=DEFAULT_CLAUDE_MODEL)
    parser.add_argument("--effort", default=DEFAULT_CLAUDE_EFFORT)
    args = parser.parse_args(argv)
    client = ClaudeCodeClient()
    if not client.available():
        print("Erreur : Claude Code n'est pas installé (commande claude)", file=sys.stderr)
        return 1
    started = time.monotonic()
    try:
        messages = [{"role": "user", "content": args.text}]
        text = client.complete(messages, args.model, "", 60, args.effort)
    except ProviderError as exc:
        print(f"Erreur ({exc.kind}) : {exc}", file=sys.stderr)
        return 1
    print(f"{text}\n— {args.model}, effort {args.effort}, {time.monotonic() - started:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
