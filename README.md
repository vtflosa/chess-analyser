# Analyseur de parties d'échecs

Application de bureau (Python + PyQt6) qui télécharge vos parties Lichess et Chess.com,
les analyse avec Stockfish et explique les coups à voix haute grâce à un LLM.

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
```

## Utilisation

```bash
python -m chess_analyzer   # ou : chess-analyzer
pytest                     # lancer les tests
```
