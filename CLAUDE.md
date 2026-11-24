# CLAUDE.md — Analyseur de parties d'échecs

## Objectif du projet

Application de bureau en Python avec interface Qt qui :

1. **télécharge, met à jour et stocke** en local les parties d'un pseudo **Lichess** et **Chess.com** ;
2. **affiche un échiquier** pour la partie choisie et permet de **rejouer les coups** ;
3. **analyse avec Stockfish** et affiche les meilleurs coups par des **flèches** sur le plateau ;
4. affiche le **graphique de précision et d'évaluation**, les **compteurs par catégorie** (brillant, bon, imprécision, erreur, gaffe…) et la **barre d'évaluation** blancs/noirs ;
5. propose un bouton **« Commentaire »** : la position, le coup joué et la meilleure ligne sont envoyés à un **LLM** (via litellm), qui renvoie une explication **lue à voix haute** par synthèse vocale.

Utilisateur : Florian (GitHub `vtflosa`), sous Linux Mint, développe dans **PyCharm**.

## Principe d'architecture (à respecter)

- **Le cœur ne dépend pas de Qt.** `sources/`, `storage/`, `analysis/`, `coach/`, `speech/` et `config/` sont du Python pur, testables seuls avec pytest et lançables en ligne de commande (`python -m chess_analyzer.<module>`).
- **Seul `ui/` importe PyQt6.** La couche UI assemble les modules et exécute les appels longs (Stockfish, réseau, LLM, voix) dans des workers hors du thread graphique.
- **Les modules échangent uniquement les dataclasses de `models.py`.** Ne pas faire circuler de dict ad hoc entre modules.
- Chaque module externe (source de parties, LLM, moteur vocal) est derrière une **interface** (classe abstraite ou `Protocol`), avec des implémentations interchangeables.

## Arborescence cible

```
chess_analyzer/
├── CLAUDE.md
├── pyproject.toml
├── requirements.txt          # optionnel, miroir des dépendances
├── README.md
├── src/chess_analyzer/
│   ├── __main__.py           # python -m chess_analyzer
│   ├── app.py                # assemble les modules, crée la fenêtre
│   ├── models.py             # dataclasses partagées
│   ├── config/settings.py    # paramètres TOML + secrets keyring
│   ├── sources/
│   │   ├── base.py           # interface GameSource
│   │   ├── lichess.py        # berserk
│   │   └── chesscom.py       # httpx, PubAPI
│   ├── storage/
│   │   ├── database.py       # SQLite
│   │   └── sync.py           # mise à jour incrémentale
│   ├── analysis/
│   │   ├── engine.py         # Stockfish via chess.engine
│   │   ├── stockfish_install.py  # téléchargement de la version épinglée
│   │   ├── classify.py       # win %, précision, catégories
│   │   └── game_analyzer.py  # Game -> GameReport
│   ├── coach/
│   │   ├── prompt.py         # contexte envoyé au LLM
│   │   └── llm_client.py     # litellm + fallbacks
│   ├── speech/tts.py         # interface + Piper / edge-tts
│   └── ui/
│       ├── main_window.py
│       ├── game_browser.py
│       ├── board_widget.py   # solution A (SVG), passage prévu à B
│       ├── eval_bar.py
│       ├── accuracy_chart.py # pyqtgraph
│       ├── move_list.py
│       ├── settings_dialog.py
│       └── workers.py        # QThread / QThreadPool
└── tests/
    ├── fixtures/             # PGN et réponses JSON enregistrées
    └── test_*.py
```

## Contrat de données (`models.py`)

- `GameMeta` : id, site (`lichess` | `chesscom`), date, blancs, noirs, Elo, cadence, résultat, ouverture (ECO + nom)
- `Game` : `GameMeta` + PGN brut
- `MoveEval` : n° du demi-coup, coup joué (SAN + UCI), FEN avant, éval avant/après (cp ou mat), meilleur coup, PV (liste UCI), win % avant/après, précision du coup, classification
- `GameReport` : liste de `MoveEval` + précision moyenne et compteurs par catégorie, pour chaque camp
- `CoachRequest` / `CoachResponse` : contexte envoyé au LLM et texte renvoyé

## Choix techniques validés

| Sujet | Choix |
|---|---|
| Interface | **PyQt6** |
| Échiquier | **Solution A** : `chess.svg` + `QSvgWidget` (surbrillances natives ; flèches d'épaisseur variable dessinées par nous dans le SVG). Garder une interface `set_position(fen, arrows, highlights, orientation)` pour passer plus tard à la **solution B** (`QGraphicsView` maison : animations, glisser-déposer) sans toucher au reste |
| Graphique | **pyqtgraph** (clic sur un point = aller au coup) |
| Barre d'évaluation | widget `QPainter` maison, affiche le win % |
| Règles, PGN, moteur | **python-chess** (paquet PyPI `chess`), `chess.engine.SimpleEngine` |
| Lichess | **berserk** (client officiel) |
| Chess.com | **httpx** directement sur la PubAPI |
| Stockage | **SQLite** (`sqlite3` de la stdlib) + export PGN |
| Concurrence | **QThread / QThreadPool** + signaux (pas d'asyncio/qasync) |
| LLM | **litellm**, avec une liste de modèles et un fallback automatique |
| Synthèse vocale | **Piper** (`piper-tts`, local) par défaut, **edge-tts** en option, derrière la même interface |
| Lecture audio | `QMediaPlayer` (PyQt6.QtMultimedia) sur un fichier WAV |
| Paramètres | fichier **TOML** (`~/.config/chess_analyzer/config.toml`, lecture `tomllib`, écriture `tomli-w`) |
| Secrets | **keyring** (trousseau de Linux Mint) — jamais en clair, jamais dans le dépôt |
| Tests | **pytest**, **pytest-qt** pour l'UI, **respx** (mock httpx), **responses** (mock requests, utilisé par berserk) |
| Environnement | **venv + pip à la main** (pas de uv, pas de poetry) |

## Environnement de développement (sans uv)

Python 3.11 minimum (pour `tomllib`).

```bash
sudo apt install python3-venv stockfish   # ou binaire officiel stockfishchess.org (plus récent)
cd chess_analyzer
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"                  # installe le paquet en mode éditable + outils de dev
python -m chess_analyzer                 # lancer l'application
pytest                                   # lancer les tests
```

Dépendances à déclarer dans `pyproject.toml` (layout `src/`, build backend setuptools) :

- **runtime** : `chess`, `berserk`, `httpx`, `PyQt6`, `pyqtgraph`, `litellm`, `keyring`, `tomli-w`, `piper-tts`
- **optionnel `[tts-online]`** : `edge-tts`
- **dev `[dev]`** : `pytest`, `pytest-qt`, `respx`, `responses`, `ruff`

PyCharm :
- Interpréteur : *Settings → Python Interpreter → Add → Existing* → `.venv/bin/python`
- `src/` marqué *Sources Root* ; pytest comme lanceur de tests par défaut
- Configuration *Run* de type *Module* : `chess_analyzer`

Le `.venv/`, les bases SQLite locales, les fichiers WAV générés et les voix Piper téléchargées sont dans `.gitignore`.

## Notes techniques par module

### sources/
- Interface : `fetch_games(username: str, since: datetime | None) -> Iterator[Game]`.
- **Lichess** : export des parties d'un joueur avec `since` (timestamp ms) pour l'incrémental ; demander les évaluations quand elles existent (parties déjà analysées sur Lichess) pour économiser Stockfish. Token facultatif (débit plus élevé).
  **User-Agent identifiable obligatoire** : `/api/games/user/{user}` renvoie **404** (comme un pseudo inconnu) aux User-Agent génériques (`python-requests`, `curl`), d'où `DEFAULT_USER_AGENT` dans `sources/base.py`. Le flux anonyme passe vite en 429 si on répète les appels.
  **Filtre `perfType`** (cadences classiques + chess960) envoyé à Lichess : sans lui, les variantes (antichess, atomic…) sont renvoyées puis jetées, et comme elles ne font pas avancer la date de reprise, elles seraient retéléchargées à chaque synchro (mesuré sur Pionnier : 68 → 55 parties reçues, aucune perdue). Les parties `fromPosition` sont rangées sous leur cadence (lila `PerfKey.byVariant`) donc conservées. **Piège** : avec `perfType`, Lichess traite `since` comme strict (exclut la partie commencée à la milliseconde exacte), alors qu'il est inclusif sans filtre → on envoie `since - 1 ms`.
- **Chess.com** : `GET /pub/player/{user}/games/archives` (liste des mois), puis `GET /pub/player/{user}/games/{YYYY}/{MM}`. Pas de clé. **User-Agent identifiable obligatoire** (nom de l'outil + contact ; `chess-analyzer/0.1.0` sans contact est accepté pour l'instant, contact à rendre configurable). Gérer les 429 avec une pause. Les archives regroupent les parties par mois de **fin** ; le JSON n'a pas d'heure de début pour les parties live (seulement `end_time`) ; les parties bughouse n'ont pas de PGN.

### storage/
- Tables : `games` (clé unique site + id, métadonnées, PGN), `sync_state` (dernière partie par compte et par site), `reports` (migration 2 : **résumé** de la dernière analyse par partie — moteur, profondeur, précision, ACPL et compteurs par camp ; clé étrangère vers `games` en cascade).
- Sync Lichess : `since` = date de la dernière partie stockée. Sync Chess.com : retélécharger le mois en cours + les mois absents.
- **Décision : pas d'analyse coup par coup ni de cache d'évaluations en base.** La partie est réanalysée à l'ouverture (≈ 2,5 à 5 s avec le pool de moteurs déjà démarré). Mesuré sur 6 parties de 72 demi-coups : PGN 2,5 Ko/partie, résumé +0,22 Ko, éval + meilleur coup par demi-coup +1,7 Ko, analyse complète (2 lignes avec variantes) +27,5 Ko (≈ 434 Mo pour 10 000 parties). Le coût réel du stockage complet serait la gestion des versions du moteur et de l'invalidation, pas la taille. Le résumé sert à la liste des parties et aux statistiques sans réanalyse.

### analysis/
- **Installation de Stockfish (décision validée)** : version **épinglée et testée** (Stockfish 19, tag `sf_19`, binaires « universels » qui choisissent seuls AVX2/AVX-512…), téléchargée à la demande depuis GitHub avec **vérification SHA-256**, dans `~/.local/share/chess_analyzer/engines/stockfish-19/` (sans sudo, licence `Copying.txt` conservée). Jamais de mise à jour automatique vers « la dernière » : les évaluations changent d'une version à l'autre et les noms des fichiers publiés aussi (changés entre SF 18 et SF 19). Changer de version = mettre à jour `STOCKFISH_VERSION`, `RELEASE_TAG` et `ASSETS` (champ `digest` de l'API GitHub) après tests. apt ne propose que SF 16. Pas de binaire officiel sur PyPI (le paquet `stockfish` n'est qu'une surcouche) et pip n'exécute rien après l'installation. Plus tard : boîte de dialogue « Télécharger (81 Mo) / Choisir un fichier », et éventuellement binaire embarqué dans un AppImage ou un Flatpak (GPLv3 : joindre la licence et le lien vers les sources).
- **Recherche du moteur** (`find_stockfish`) : chemin des paramètres > `STOCKFISH_PATH` > version installée par l'appli > `stockfish` dans le `PATH` > `/usr/games/stockfish`.
- **Nom du moteur** (`PositionAnalysis.engine_name`) gardé dans chaque analyse et dans le résumé en base.
- **`MultiPV = 2`** : deux flèches (le meilleur coup et le suivant). Mesuré à profondeur 14 : 1 ligne 0,12 s, 2 lignes 0,14 s, 3 lignes 0,30 s par position.
- **Flèches (choix de Florian)** : coup n°1 le plus épais et opaque ; coup n°2 plus fin proportionnellement à l'écart de win % avec le n°1 (même épaisseur s'ils se valent, minimum à partir de 15 points) et un peu transparent (`analysis/arrows.py`, `MoveArrow`). `chess.svg` gère la transparence mais pas l'épaisseur (fixée à 0,2 case) : `board_widget.py` dessinera lui-même les flèches dans le SVG.
- Analyse **progressive** : passe rapide sur toute la partie (graphique), puis approfondissement de la position affichée.
- Chaque position est analysée **une fois** : son analyse sert d'« après » au coup précédent et d'« avant » au suivant (n coups → n + 1 analyses, évals cohérentes).
- **Profondeur (mesurée contre une référence p24, i7-6700, SF 19)** : p12 0,09 s/position, catégorie et 2 meilleurs coups identiques à la référence 3 fois sur 7 ; **p14 0,31 s, 5/7** ; p16 0,93 s, 5/7 ; p18 1,6 s, 6/7 ; p20 3,2 s, 5/7 ; **p30 : 36 à 450 s pour une seule position** (1 à 7 h par partie), inutilisable, et pas plus stable (meilleur coup différent de p24 une fois sur deux). Les gaffes et erreurs sont stables dès p12 ; les écarts concernent les coups limites. Choix : **profondeur 14** (`QUICK_DEPTH`).
- **Parallélisme** : à profondeur fixe, plusieurs threads dans un même Stockfish ralentissent (Lazy SMP explore beaucoup plus de nœuds). On lance donc un **pool de moteurs à 1 thread** (`open_engines`, `default_pool_size()` = cœurs − 1, au plus 6, hash 16 Mo, ≈ 170 Mo par moteur NNUE compris) qui se partagent les positions. Partie de 72 demi-coups : 1 moteur 11,4 s, 4 moteurs 3,9 s, 6 moteurs 3,2 s (≈ 1 Go). Démarrage ≈ 0,35 s par moteur : l'UI garde le pool ouvert toute la session. Plusieurs threads restent utiles pour approfondir **une** position avec une limite de temps.
- Formules Lichess (code source de lila) :
  - win % = `50 + 50 * (2 / (1 + exp(-0.00368208 * cp)) - 1)` (du point de vue du joueur au trait)
  - win % : cp borné à ±1000, un mat compte comme ±1000 (scalachess `WinPercent`)
  - précision d'un coup = `103.1668 * exp(-0.04354 * (win%_avant - win%_après)) - 3.1669` **+ 1** (« bonus d'incertitude » de lila), bornée à [0, 100], 100 si le coup ne perd rien
  - précision de la partie = moyenne (pondérée par la volatilité : écart type des win % sur une fenêtre glissante de 2 à 8 coups, poids bornés à [0,5 ; 12]) et harmonique, divisée par 2 (lila `AccuracyPercent.gameAccuracy`, tests de lila portés dans `test_analysis_classify.py`)
  - catégories selon la perte de win % : imprécision ≥ 5, erreur ≥ 10, gaffe ≥ 15 points (lila : 0,1 / 0,2 / 0,3 de « winning chances »), plus les règles de lila pour les mats (mat forcé perdu, mat adverse rendu inévitable : gravité selon l'éval en cp de l'autre côté, seuils 999 / 700). Seuils dans des constantes ajustables de `classify.py`
- « Brillant » et « Très bon coup » : notions propres à Chess.com, algorithme non public → **heuristique maison**, isolée dans `classify.py` et testée :
  - **Brillant** : meilleur coup + sacrifice ≥ 2 points (échange simple sur la case d'arrivée, captures légales seulement, donc pièces clouées exclues) + le **2e meilleur coup** ne gagnait pas déjà (win % ≤ 90 ; l'éval avant le coup inclut le sacrifice gagnant, d'où le 2e coup) + position non perdante après (win % ≥ 50)
  - **Très bon coup** : meilleur coup alors que le 2e meilleur perdait ≥ 10 points de win %, sauf pour conclure un mat forcé
  - **Meilleur** : coup du moteur ou perte ≤ 1 point ; **Excellent** ≤ 2 ; **Bon** < 5 ; **Forcé** : seul coup légal. Le coup du moteur n'est jamais classé comme faute (écart = bruit entre profondeurs), mais sa précision suit la formule de Lichess
  - Pas encore de catégorie « Livre » (ouvertures) ni « Occasion manquée »

### coach/
- Le prompt fournit **les faits du moteur** : FEN, coup joué, meilleur coup, PV en SAN (4 à 6 coups), évaluations avant/après, catégorie, phase de jeu, Elo. Le LLM **explique** ; il ne doit pas analyser lui-même ni inventer de variantes.
- Réponse demandée : **français**, courte, **sans markdown**, puisqu'elle sera lue à voix haute.
- Chaîne de modèles par défaut, dans la configuration : **Gemini Flash** (gratuit) → **Mistral** ou **Groq** (gratuits) en fallback sur erreur 429 → modèle payant optionnel (Claude) pour comparer.
- Tests : faux client qui renvoie un texte fixe ; test du prompt sur un `MoveEval` donné.

### speech/
- Interface : `synthesize(text) -> Path` (WAV) + `stop()` ; lecture par l'UI.
- Piper : voix française `fr_FR-siwis-medium` (fichiers `.onnx` + `.onnx.json`, téléchargés une fois, non versionnés).

### ui/
- Ne jamais appeler Stockfish, le réseau, le LLM ou la synthèse vocale dans le thread graphique.
- Navigation dans les coups : flèches clavier ← →, début/fin, clic dans la liste des coups ou sur le graphique.

## Conventions

- Identifiants en anglais ; docstrings, commentaires et textes de l'interface en **français**.
- Annotations de type partout ; `ruff` pour le style.
- Chaque module du cœur est livré avec ses tests et un petit point d'entrée CLI pour le tester à la main.
- Ne jamais écrire de clé API dans le code, les tests ou les fixtures.
- Avant d'ajouter une dépendance non listée ici, demander à Florian.

## Ordre de développement

1. `models.py` + `sources/` + `storage/` (testables en CLI, sans interface)
2. `analysis/` (script qui affiche le rapport d'une partie dans le terminal)
3. UI minimale : liste des parties + échiquier SVG + navigation
4. Flèches, barre d'évaluation, graphique, compteurs
5. `coach/` puis `speech/`
6. Fenêtre des paramètres, finitions, passage éventuel à l'échiquier `QGraphicsView`

## État actuel

Squelette en place : `pyproject.toml` (dépendances ajoutées module par module : runtime = berserk, chess, httpx ; dev = pytest, ruff, responses, respx), `src/chess_analyzer/` (`__init__`, `__main__`, `app.main()` qui affiche la version), `tests/test_app.py`. `models.py` : enums `Site` et `Result`, dataclasses figées `GameMeta` (date obligatoirement avec fuseau, clé `key = (site, game_id)`, `color_of(username)`) et `Game` ; `MoveEval`, `GameReport`, `CoachRequest`/`CoachResponse` restent à écrire avec leurs modules. `sources/base.py` : `Protocol` `GameSource` (`site` + `fetch_games`, `since` inclus, ordre non garanti, erreurs levées dès l'appel), exceptions `SourceError` > `UserNotFoundError` / `RateLimitError`, helper `check_since`. `sources/memory.py` : `InMemorySource`, implémentation de référence pour les tests. `tests/conftest.py` : fixtures `make_meta` / `make_game`. `sources/lichess.py` : `LichessSource` (berserk, JSON + PGN inclus avec `[%eval]` et `[%clk]`, ignore parties annulées et variantes autres que standard/chess960/fromPosition, IA nommée « Stockfish niveau N », anonyme « Anonyme », cadence `-` en correspondance), CLI `python -m chess_analyzer.sources.lichess <pseudo>` (jeton via `LICHESS_TOKEN`). Fixture `tests/fixtures/lichess/games.ndjson`. `sources/chesscom.py` : `ChessComSource` (httpx, archives mensuelles téléchargées au fil de l'itération, mois antérieurs à `since` sautés, date de début lue dans les balises PGN `UTCDate`/`UTCTime`, id = `uuid`, nom d'ouverture tiré de `ECOUrl`, variantes autres que chess/chess960 ignorées, 429 : pause `Retry-After` puis 3 nouveaux essais), CLI `python -m chess_analyzer.sources.chesscom <pseudo>` (affiche les plus récentes). Fixtures réelles dans `tests/fixtures/chesscom/`. Testé en réel avec le pseudo **Pionnier** sur les deux sites. `models.py` a aussi `SyncState` (site, pseudo, date de la dernière partie, date de synchro). `storage/database.py` : `GameDatabase` (SQLite, base par défaut `~/.local/share/chess_analyzer/games.sqlite` via `XDG_DATA_HOME`, schéma versionné par `PRAGMA user_version` + tuple `MIGRATIONS` — les tables `analyses` et cache d'évaluations viendront en migration 2 avec `analysis/` ; tables `games` et `sync_state`, pseudos `COLLATE NOCASE`, dates en texte ISO UTC à la ms, `add_game(s)` = ajout ou mise à jour (renvoie le nombre de nouvelles), `list_games` sans PGN, `get_game`, `count_games`, `latest_game_date`, `export_pgn`, une connexion par thread, WAL), CLI `python -m chess_analyzer.storage.database stats|list|export`. `storage/__init__.py` ne réexporte rien (sinon `python -m` affiche un RuntimeWarning). pytest : `filterwarnings = error`. `storage/sync.py` : `Synchronizer(db, sources)` avec `sync(site, pseudo, full=, on_progress=, should_stop=)` → `SyncReport` (dans `models.py`) et `sync_all(comptes)` (une erreur n'arrête pas les autres comptes) ; `since` = `SyncState.last_game_date` de la dernière synchro **terminée** ; enregistrement par lots de 50 ; en cas d'interruption (`SyncCancelled`, `SourceError`, Ctrl+C) les parties reçues sont gardées mais l'état n'avance pas (Lichess envoie les plus récentes d'abord) ; CLI `python -m chess_analyzer.storage.sync --lichess X --chesscom Y [--full]`. Étape 1 de l'ordre de développement terminée. `models.py` : `Score` (point de vue des blancs, `cp` ou `mate` non nul, `to_text()`), `EngineLine`, `PositionAnalysis` (`lines` vide si partie finie). `analysis/stockfish_install.py` : `install_stockfish()` / `installed_stockfish()`, CLI `python -m chess_analyzer.analysis.stockfish_install`. `analysis/engine.py` : `find_stockfish`, `StockfishEngine(path, threads, hash_mb)` avec `analyse(fen, depth, time_s, multipv=3)`, `open_engine`, `EngineError` / `EngineNotFoundError`, CLI `python -m chess_analyzer.analysis.engine [FEN]`. Dépendance `chess` ajoutée. Marqueur pytest `engine` (tests ignorés sans Stockfish ; `pytest -m "not engine"`). Stockfish 19 installé sur la machine de dev. `models.py` : `MoveCategory` (libellés français, symboles `!!`, `?!`…), `MoveEval`, `SideReport` (précision, ACPL, compteurs), `GameReport`. `analysis/classify.py` : `win_percent`, `move_accuracy`, `game_accuracy`, `material_sacrificed`, `classify`, `evaluate_move(board, move, before, after) -> MoveEval`, `build_report(moves, engine_name, depth) -> GameReport` ; CLI `python -m chess_analyzer.analysis.classify "<FEN>" <coup>` (analyse avec Stockfish). `analysis/game_analyzer.py` : `GameAnalyzer(moteur)` (tout objet avec `name` + `analyse`, protocole `PositionAnalyser`, faux moteur scripté dans les tests), `analyse_game(game)` / `analyse_pgn(pgn, depth=12, on_progress=, should_stop=)` → `GameReport` (`AnalysisCancelled`), `read_pgn` (position de départ FEN / Chess960 respectée), `format_report` ; CLI `python -m chess_analyzer.analysis.game_analyzer --last <pseudo> [--site …] | --id … | --pgn fichier`. **Étape 2 terminée.** À faire plus tard dans `analysis/` : réutilisation des `[%eval]` Lichess, catégories « Livre » et « Occasion manquée ». Profondeur 14 et MultiPV 2 par défaut ; `GameAnalyzer` accepte une liste de moteurs (analyse en parallèle, `ThreadPoolExecutor` + file des moteurs libres), `analysis/engine.py` : `open_engines` / `EnginePool` / `default_pool_size`, CLI `game_analyzer --engines N`. `analysis/arrows.py` : `best_move_arrows(analysis) -> tuple[MoveArrow, ...]`. `storage/database.py` : migration 2 (`reports`), `save_report_summary` / `get_report_summary` → `ReportSummary`. Prochaine étape : 3. UI minimale (liste des parties + échiquier SVG + navigation) — ajoutera PyQt6.
