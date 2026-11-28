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

## Raccourcis et annotations

L'aide complète est dans l'application : bouton **« ? Aide »** en haut à droite, ou **F1** / **?**.

| Touche / geste | Action |
|---|---|
| ← → | coup précédent / suivant (dans une variante : la parcourir) |
| ↑ ou Début, ↓ ou Fin | position de départ, dernier coup |
| F | tourner l'échiquier |
| Échap | quitter la variante, puis revenir à la liste des parties |
| clic ou glisser une pièce | jouer un coup : ouvre une variante analysée en direct par Stockfish |
| clic droit glissé | flèche orange (Ctrl : rouge, Maj : verte, Ctrl + Maj : bleue) |
| clic droit sur une case | case rouge (Ctrl : orange, Maj : verte, Ctrl + Maj : bleue) |
| même geste, même couleur | retire la flèche ou la case |
| clic gauche sur l'échiquier | efface les dessins de la position |

Les dessins sont gardés pour chaque position jusqu'à la fermeture de la partie. Le bleu se fait
avec Ctrl + Maj (Chess.com utilise Alt, mais sous Linux Mint Alt + clic déplace ou redimensionne
la fenêtre).
