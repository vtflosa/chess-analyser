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

## Revue de partie (comme Chess.com)

- **Catégories de Chess.com**, avec leurs icônes et couleurs : Brillant !!, Excellent !,
  Meilleur ★, Très bien 👍, Bon ✓, Théorique 📖, Imprécision ?!, Erreur ?, Manqué ✗, Gaffe ??
  (et Forcé □). Seuils de Chess.com : 5 / 10 / 20 points de chances de gain perdus, chances
  calculées **selon l'Elo du joueur** (courbe calée sur vos propres parties :
  `python tools/calibrate_win_curve.py`). « Manqué » : une faute qui laisse passer une prise
  ou la punition d'une faute adverse.
- **Échiquier** : cases du coup à la couleur de sa catégorie, icône sur la case d'arrivée,
  flèches vertes de Stockfish et flèches de l'entraîneur (orange : idée du coup, rouge : pièce
  en prise, bleue : réponse de l'adversaire après une faute) ; choix dans ⚙ Paramètres.
- **Liste des coups** : icônes des coups clés, coup en cours remonté en haut ; **💡 Expliquer**
  et **★ Meilleur** jouent la meilleure suite en branche, comme les coups joués à la main.
- **Bilan** : précision, nombre de coups par catégorie, **classement de la partie** (niveau
  estimé auquel chacun a joué) et icône par phase de jeu (ouverture, milieu, finale). La liste
  des parties montre aussi le classement, les fautes et les manqués, triables.

La précision reste celle de Lichess. Le classement de la partie est approché (formule de
Chess.com non publiée) : `python tools/calibrate_game_rating.py TEMP/classements-chesscom.csv`
l'ajuste sur des classements relevés sur Chess.com.

## Raccourcis et annotations

L'aide complète est dans l'application : bouton **« ? Aide »** en haut à droite, ou **F1** / **?**.

| Touche / geste | Action |
|---|---|
| ← → | coup précédent / suivant (dans une variante : la parcourir) |
| ↑ ou Début, ↓ ou Fin | position de départ, dernier coup |
| F | tourner l'échiquier |
| Échap | quitter la variante (branche), puis revenir à la liste des parties |
| clic ou glisser une pièce | jouer un coup : ouvre une branche analysée en direct par Stockfish |
| 💡 Expliquer, ★ Meilleur | meilleure suite après le coup / le coup qu'il fallait, en branche |
| clic droit glissé | flèche orange (Ctrl : rouge, Maj : verte, Ctrl + Maj : bleue) |
| clic droit sur une case | case rouge (Ctrl : orange, Maj : verte, Ctrl + Maj : bleue) |
| même geste, même couleur | retire la flèche ou la case |
| clic gauche sur l'échiquier | efface les dessins de la position |

Les dessins sont gardés pour chaque position jusqu'à la fermeture de la partie. Le bleu se fait
avec Ctrl + Maj (Chess.com utilise Alt, mais sous Linux Mint Alt + clic déplace ou redimensionne
la fenêtre).
