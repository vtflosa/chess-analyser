# Analyseur de parties d'échecs

Application de bureau (Python + interface web pywebview, échiquier chessground de Lichess)
qui télécharge vos parties Lichess et Chess.com, les analyse avec Stockfish et explique
les coups à voix haute grâce à un LLM.

*Vibecodé avec Amour et Claude par Flo.*

## Installation (Linux Mint / Ubuntu)

pywebview utilise WebKitGTK et PyGObject fournis par le système : le venv voit donc
les paquets système (`--system-site-packages`).

```bash
sudo apt install python3-venv python3-gi gir1.2-webkit2-4.1   # déjà présents sur Mint 22
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
python -m chess_analyzer.analysis.stockfish_install   # Stockfish 19 officiel, vérifié
```

## Utilisation

```bash
python -m chess_analyzer            # ou : chess-analyzer   (--debug : inspecteur web)
pytest                              # lancer les tests
```

Outils en ligne de commande : `python -m chess_analyzer.storage.sync --lichess <pseudo>
--chesscom <pseudo>`, `python -m chess_analyzer.analysis.game_analyzer --last <pseudo>`.
