"""Test des modèles du coach dans un processus à part, pour ne pas charger litellm (≈ 250 Mo)
dans l'application tant qu'aucun commentaire n'en a besoin.

`run` lance `python -m chess_analyzer.coach.check_worker` : la demande (modèles et délai) arrive
en JSON sur l'entrée standard, les résultats (`ModelCheck`) repartent en JSON sur la sortie
standard. **Les clés ne passent jamais par là** : le processus les lit lui-même dans le trousseau
(ou dans les variables d'environnement, héritées), et les messages d'erreur ne les contiennent
pas (`llm_client._hide`).
"""

import contextlib
import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import asdict

from chess_analyzer.coach import processes
from chess_analyzer.coach.llm_client import REMOTE_START_S, Coach
from chess_analyzer.config.secrets import KeyringStore, KeyStore
from chess_analyzer.models import CoachModel, ModelCheck


def run(models: Sequence[CoachModel], timeout: float) -> list[ModelCheck]:
    """Teste `models` dans un autre processus ; lève une exception s'il échoue ou s'éternise."""
    request = {"models": [[m.provider, m.model] for m in models], "timeout": timeout}
    try:
        done = processes.run(  # arrêté à la fermeture de l'application
            [sys.executable, "-m", "chess_analyzer.coach.check_worker"],
            input=json.dumps(request),
            timeout=timeout + REMOTE_START_S,
            check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(str(exc)) from exc
    return [ModelCheck(**item) for item in json.loads(done.stdout)]


def check(request: str, keys: KeyStore | None = None) -> str:
    """Réponse (JSON) à une demande (JSON)."""
    data = json.loads(request)
    models = [CoachModel(provider, model) for provider, model in data["models"]]
    coach = Coach(models, keys or KeyringStore())
    return json.dumps([asdict(c) for c in coach.check(float(data["timeout"]), isolate=False)])


def main() -> int:
    """Point d'entrée du processus de test (entrée et sortie standard)."""
    # litellm écrit parfois sur la sortie standard (« Give Feedback / Get Help ») : seul le
    # résultat doit y arriver.
    with contextlib.redirect_stdout(sys.stderr):
        answer = check(sys.stdin.read())
    print(answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
