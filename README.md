# Analyseur d'échecs

[![tests](https://github.com/vtflosa/chess-analyser/actions/workflows/tests.yml/badge.svg)](https://github.com/vtflosa/chess-analyser/actions/workflows/tests.yml)

Application de bureau pour Linux qui télécharge tes parties **Lichess** et **Chess.com**, les
analyse avec **Stockfish** et en fait une revue façon Chess.com : catégorie de chaque coup,
flèches, précision, classement de la partie. Un **coach** (IA) explique les coups à voix haute.

*Vibecodé avec Amour et Claude par Flo.*

![Revue d'une partie](docs/captures/partie.png)

![Liste des parties](docs/captures/accueil.png)

## Ce qu'il fait

- **Tes parties, chez toi** : téléchargées depuis Lichess et Chess.com (un ou plusieurs comptes),
  gardées sur ton ordinateur et mises à jour à chaque lancement.
- **Analyse Stockfish 19** de chaque partie en arrière-plan, puis analyse en direct de la position
  affichée (flèches des meilleurs coups qui évoluent avec la profondeur, barre d'évaluation).
- **Revue façon Chess.com** : Brillant, Excellent, Meilleur, Très bien, Bon, Théorique,
  Imprécision, Erreur, Manqué, Gaffe, avec leurs icônes, sur l'échiquier et dans la liste des
  coups ; précision, classement de la partie et phases de jeu ; graphique de l'avantage.
- **Coach** : chaque coup, le tien comme celui de l'adversaire, est commenté et **lu à voix
  haute en arrivant dessus** : la phrase du coup, ou l'explication de l'IA sur les fautes
  (pourquoi c'est une faute, ce qu'il fallait jouer ; pour l'adversaire, comment en profiter),
  préparées à l'avance ; « 🔊 Écouter / ⏹ Stop » sous l'échiquier, « 💬 Commentaire » pour
  redemander l'IA.
- **Échiquier d'analyse** : joue tes propres coups depuis n'importe quelle position, ils forment
  une branche analysée en direct ; les règles (roque, prise en passant, promotion…) sont
  vérifiées par python-chess.
- **Tri de la liste** par précision, classement, bons coups, fautes, ouverture…

## Installation (Linux Mint / Ubuntu)

Dans un terminal :

```bash
curl -fsSL https://raw.githubusercontent.com/vtflosa/chess-analyser/main/install.sh -o /tmp/install-chess-analyzer.sh && bash /tmp/install-chess-analyzer.sh
```

Le script :

1. vérifie Python (3.11 ou plus) et installe les paquets système qui manquent (fenêtre WebKitGTK,
   son GStreamer) : c'est la seule étape qui demande ton mot de passe ;
2. crée un environnement Python dans ton dossier personnel et y installe les dépendances ;
3. télécharge la dernière version **dont les tests ont réussi** sur GitHub, puis Stockfish 19
   (version officielle, empreinte vérifiée) ;
4. ajoute l'**Analyseur d'échecs** au menu (Jeux), un raccourci sur le Bureau et la commande
   `chess-analyzer`.

Testé sur Linux Mint 22 (Ubuntu 24.04). Place nécessaire : environ 700 Mo (dépendances Python
≈ 510 Mo, Stockfish ≈ 100 Mo), plus 60 Mo par voix locale si tu en choisis une, et le cache
disque (300 Mo à 1 Go au plus, 500 Mo par défaut, réglable). Relancer la même commande répare
l'installation sans toucher à tes parties ni à tes réglages.

## Premiers pas

1. **Ajoute ton compte** : ton pseudo Lichess et/ou Chess.com. Les parties sont téléchargées,
   puis analysées en arrière-plan (« Analyse : n/N » en haut).
2. **Ouvre une partie** : ← → pour avancer, clic sur un coup ou sur le graphique.
3. **Coach (facultatif)**, dans ⚙ Paramètres :
   - **Claude Code**, si tu as un abonnement Claude : rien à saisir, il suffit que la commande
     `claude` soit installée et connectée ;
   - ou une **clé API** : Gemini (Google, offre gratuite), Groq, Anthropic. Les clés sont rangées
     dans le trousseau du système, jamais dans un fichier ;
   - modèle de Claude (Sonnet 5.5 par défaut, ou Haiku, Opus, Fable ; Fable demande des crédits d'utilisation en plus de l'abonnement) et effort de réflexion
     (faible par défaut), les mêmes par l'abonnement et par la clé API.
4. **Voix** : edge-tts (en ligne, voix Microsoft) par défaut, ou Piper (locale, téléchargée à la
   première lecture).

L'aide complète est dans l'application : bouton **« ? Aide »** ou **F1**.

## Mises à jour automatiques

Le programme se met à jour tout seul depuis la branche `main` de ce dépôt :

- au démarrage, puis toutes les 30 minutes, il regarde s'il y a un nouveau commit **dont les tests
  ont réussi sur GitHub** (un commit en échec n'est jamais installé) ;
- la nouvelle version est préparée en arrière-plan, dans un dossier à part : dépendances
  installées si elles ont changé, Stockfish vérifié, test de démarrage ;
- elle devient active **au lancement suivant**, ou tout de suite par le bouton
  « ⬆ Mise à jour installée · Redémarrer » de la barre d'état ; les nouveautés s'affichent
  ensuite une fois ;
- la session en cours n'est jamais modifiée pendant que tu l'utilises.

Dans **⚙ Paramètres**, section « Mises à jour » (tout en bas) : la case **« Mises à jour
automatiques »** (cochée au départ) les coupe, et le bouton **« Rechercher les mises à jour »**
en cherche une tout de suite, même quand elles sont coupées.

En ligne de commande :

```bash
chess-analyzer --version     # version et commit installés
chess-analyzer --update      # chercher et installer une mise à jour maintenant
chess-analyzer --rollback    # revenir à la version précédente (application fermée)
```

Après un retour arrière, la version écartée n'est pas réinstallée : seule une version plus récente
le sera. La base des parties est sauvegardée avant chaque changement de format et restaurée par
`--rollback` si besoin. Journal : `~/.local/share/chess_analyzer/app/update.log`.

## Désinstallation

```bash
~/.local/share/chess_analyzer/app/uninstall.sh
```

Le script demande s'il faut aussi effacer tes parties, Stockfish, les voix, les réglages et les
clés API ; sinon, ils sont gardés.

## Données et vie privée

Tout est rangé sur ton ordinateur. Ce qui en sort :

| Vers | Quoi | Quand |
|---|---|---|
| Lichess, Chess.com | ton pseudo (pour télécharger tes parties) | mise à jour de la liste |
| le service d'IA choisi (Anthropic, Google, Groq) | les faits de la position : coups, évaluations, Elo, **sans aucun pseudo** | 💬 Commentaire, coups clés de la partie ouverte et des 3 dernières parties au plus (préparés d'avance, case à décocher dans ⚙ Paramètres), court test au démarrage (sans partie) |
| Microsoft (edge-tts) | le texte du commentaire à lire | lecture à voix haute avec edge-tts, préparée d'avance comme les commentaires (Piper reste local) |
| GitHub | rien de personnel (vérification des mises à jour, téléchargements) | démarrage, toutes les 30 min (désactivable dans ⚙ Paramètres), « Rechercher les mises à jour » |

Les clés API restent dans le trousseau du système (GNOME Keyring) et ne sont jamais affichées
ni écrites dans un fichier.

| Emplacement | Contenu |
|---|---|
| `~/.local/share/chess_analyzer/games.sqlite` | tes parties, leurs analyses et les commentaires de l'IA déjà reçus |
| `~/.local/share/chess_analyzer/engines/`, `voices/`, `speech/` | Stockfish, voix Piper, audios des commentaires |
| `~/.local/share/chess_analyzer/app/` | le programme (versions, environnement Python, journal) |
| `~/.config/chess_analyzer/config.toml` | tes réglages |

### Dernières parties préparées à l'avance

Au démarrage et dès qu'une mise à jour apporte des parties, l'analyse, les commentaires et la voix
de la dernière partie (les 3 plus récentes s'il y en a plusieurs nouvelles) du compte affiché sont
préparés : à l'ouverture, tout est prêt. Ouvrir une partie suspend cette préparation, revenir à la
liste la reprend. Elle n'utilise que le premier service d'IA configuré, sans repli. Pour économiser
son quota : ⚙ Paramètres, décocher « Préparer à l'avance… ».

### Cache disque

Ce qui coûte du temps ou du quota est gardé : une partie déjà analysée se rouvre tout de suite,
sans relancer Stockfish ni réinterroger l'IA, et sa voix est relue depuis le disque. La taille se
règle dans ⚙ Paramètres (300 Mo à 1 Go), avec l'occupation de chaque usage et un bouton pour le
vider. Une fois plein, ce qui a servi le moins récemment est effacé ; tes parties ne le sont
jamais.

## Revue de partie (comme Chess.com)

- **Catégories de Chess.com**, avec leurs icônes et couleurs : Brillant !!, Excellent !,
  Meilleur ★, Très bien 👍, Bon ✓, Théorique 📖, Imprécision ?!, Erreur ?, Manqué ✗, Gaffe ??
  (et Forcé □). Seuils de Chess.com : 5 / 10 / 20 points de chances de gain perdus, chances
  calculées **selon l'Elo du joueur** (courbe calée sur 27 bilans de Chess.com). « Meilleur » :
  le coup de Stockfish seulement. « Manqué » : une faute qui laisse passer une prise ou la
  punition d'une faute adverse.
- **Une phrase pour chaque coup**, des deux camps, sans IA : « Ce coup permet à ton fou d'entrer
  en jeu », « Une reprise évidente », « Fourchette ! Ton fou attaque le roi adverse et la tour
  adverse à la fois » ; sur une faute : « Ton meilleur coup était de développer un cavalier. Tu
  as permis à ton adversaire de prendre un avant-poste avec un cavalier. »
- **Échiquier** : cases du coup à la couleur de sa catégorie, icône sur la case d'arrivée,
  flèches vertes foncées de Stockfish et flèches de l'entraîneur, aux couleurs de Chess.com :
  **orange**, ce que le coup permet ensuite (fourchette, fou libéré vers sa case, pion passé vers
  la promotion, colonne ouverte, avant-poste…) ; après une faute, **vert** le coup qu'il fallait
  jouer, **rouge** la réponse adverse qui punit ta faute, **bleu** ta chance après une faute de
  l'adversaire. Choix dans ⚙ Paramètres.
- **Joueurs** : pièces prises et avance en points (+3), pendule de chacun au coup affiché.
- Les flèches orange d'une prise montrent aussi la suite d'échanges (la reprise adverse), comme
  Chess.com ; les phrases reconnaissent aussi les idées vues par le moteur (« Ton adversaire t'a
  empêché de mater », « Ce coup change le cours de la partie ! », « Tu as manqué le seul coup
  qui tenait »).
- **Liste des coups** (hauteur fixe, 15 coups en plein écran) : icônes des coups clés, coup en
  cours remonté en haut ; **💡 Expliquer**
  et **★ Meilleur** jouent la meilleure suite en branche, comme les coups joués à la main.
- **Bilan** : précision, nombre de coups par catégorie, **classement de la partie** (niveau
  estimé auquel chacun a joué) et icône par phase de jeu (ouverture jusqu'au coup 12 ; finale
  dès que les dames sont échangées ou qu'un camp n'a plus que 16 points de pièces ou moins).

La précision est celle de Lichess. Le classement de la partie est une approximation (la formule
de Chess.com n'est pas publiée), calculée d'après la perte moyenne par coup (ACPL) et calée sur
34 classements relevés sur Chess.com (≈ 150 Elo d'écart en moyenne) ;
`python tools/calibrate_game_rating.py <relevés.csv>` l'ajuste sur d'autres relevés.

## Raccourcis et annotations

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

## Dépannage

- **La fenêtre ne s'ouvre pas** : relance la commande d'installation, elle remet les paquets
  système et les dépendances. `chess-analyzer` lancé dans un terminal affiche l'erreur.
- **Pas de son** : il faut les greffons GStreamer (`sudo apt install gstreamer1.0-plugins-good`).
- **Le coach ne répond pas** : ⚙ Paramètres teste chaque modèle et dit pourquoi il échoue (clé
  refusée, quota dépassé…) ; la barre d'état indique le modèle en service.
- **Mise à jour** : `chess-analyzer --version` et le journal `update.log` (voir plus haut). Une
  mise à jour attend tant que les tests du dernier commit n'ont pas réussi sur GitHub.

## Développement

Le programme est en Python (cœur testable sans interface) avec une interface web dans une fenêtre
pywebview. L'architecture et les choix techniques sont décrits dans [CLAUDE.md](CLAUDE.md).

```bash
sudo apt install python3-venv python3-gi gir1.2-webkit2-4.1   # déjà présents sur Mint 22
python3 -m venv --system-site-packages .venv                   # PyGObject vient du système
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
python -m chess_analyzer.analysis.stockfish_install            # Stockfish 19 officiel, vérifié
python -m chess_analyzer                                       # --debug : inspecteur web
pytest                                                         # tests (≈ 30 s)
ruff check . && ruff format --check .
```

Interface dans un navigateur, sans Python ni Stockfish (données factices) :
`python -m http.server 8765 -d src/chess_analyzer/ui/web`. Les données de test sont anonymisées.
Une copie de développement ne se met jamais à jour toute seule.

## Licences et crédits

Ce programme est un logiciel libre sous **licence GPL-3.0 ou ultérieure** ([LICENSE](LICENSE)).

Livré avec le programme :

- [chessground](https://github.com/lichess-org/chessground) 10.5 (l'échiquier de Lichess), GPL-3.0 ;
- [ECharts](https://echarts.apache.org) 6.1, Apache-2.0 (licence et NOTICE dans
  `src/chess_analyzer/ui/web/vendor/`) ;
- les ouvertures de [lichess-org/chess-openings](https://github.com/lichess-org/chess-openings), CC0 ;
- le son des pièces, enregistré par Flo.

Téléchargés à part, à l'installation ou à la première utilisation :

- [Stockfish](https://stockfishchess.org) 19, GPL-3.0 ;
- les voix [Piper](https://huggingface.co/rhasspy/piper-voices) (licence indiquée dans la fiche
  de chaque voix) ;
- les bibliothèques Python : python-chess (GPL-3.0), berserk (GPL-3.0), piper-tts (GPL-3.0),
  edge-tts (LGPL-3.0), httpx (BSD-3-Clause), pywebview (BSD-3-Clause), litellm (MIT),
  keyring (MIT), tomli-w (MIT).

Projet personnel, **non affilié à Lichess ni à Chess.com**. Les noms et logos Lichess et
Chess.com appartiennent à leurs propriétaires ; ils indiquent seulement d'où vient chaque partie.
