# CLAUDE.md — Analyseur de parties d'échecs

*Vibecodé avec Amour et Claude par Flo.*

## Objectif du projet

Application de bureau en Python, avec une **interface web dans une fenêtre pywebview**, qui :

1. **télécharge, met à jour et stocke** en local les parties d'un pseudo **Lichess** et **Chess.com** ;
2. **affiche un échiquier** pour la partie choisie et permet de **rejouer les coups** ;
3. **analyse avec Stockfish** et affiche les meilleurs coups par des **flèches** sur le plateau ;
4. affiche le **graphique de précision et d'évaluation**, les **compteurs par catégorie** (brillant, bon, imprécision, erreur, gaffe…) et la **barre d'évaluation** blancs/noirs ;
5. propose un bouton **« Commentaire »** : la position, le coup joué et la meilleure ligne sont envoyés à un **LLM** (via litellm), qui renvoie une explication **lue à voix haute** par synthèse vocale.

Utilisateur : Florian (GitHub `vtflosa`), sous Linux Mint, développe dans **PyCharm**.
Distribution : privée, ou publique et gratuite sur GitHub (pas de vente).

## Principe d'architecture (à respecter)

- **Le cœur ne dépend pas de l'interface.** `sources/`, `storage/`, `analysis/`, `coach/`, `speech/` et `config/` sont du Python pur, testables seuls avec pytest et lançables en ligne de commande (`python -m chess_analyzer.<module>`).
- **Seul `app.py` importe `webview`.** `ui/api.py` (appelé depuis le JavaScript) et `ui/game_view.py` / `ui/serialize.py` sont du Python pur, testés sans fenêtre.
- **Le JavaScript ne contient aucune logique d'échecs.** Python (python-chess) calcule FEN, SAN, dernier coup, trait, orientation, analyses ; le JS (`ui/web/`) ne fait qu'afficher et transmettre les clics.
- **Les modules du cœur échangent uniquement les dataclasses de `models.py`.** Seule la frontière Python ↔ JavaScript passe par des dictionnaires JSON, construits dans `ui/serialize.py` / `ui/game_view.py` (clés snake_case, dates ISO, enums par valeur).
- Chaque module externe (source de parties, LLM, moteur vocal) est derrière une **interface** (classe abstraite ou `Protocol`), avec des implémentations interchangeables.
- Concurrence : pywebview exécute **chaque appel JS → Python dans son propre thread**. Donc une `GameDatabase` par appel (une connexion SQLite par thread), un verrou pour ce qui ne doit pas tourner deux fois (synchro), et la progression publiée via `window.state` (`pywebview.state` côté JS, événement `change`). Pas d'asyncio.

## Arborescence

```
chess-analyser/
├── CLAUDE.md
├── pyproject.toml
├── README.md
├── src/chess_analyzer/
│   ├── __main__.py           # python -m chess_analyzer
│   ├── app.py                # crée l'Api et la fenêtre pywebview (seul import de webview)
│   ├── models.py             # dataclasses partagées
│   ├── downloads.py          # téléchargement + vérification SHA-256 (Stockfish, voix)
│   ├── translate.py          # français : noms d'ouvertures et fins de partie venus des sites
│   ├── config/
│   │   ├── settings.py       # paramètres TOML (style du coach, chaîne de modèles)
│   │   └── secrets.py        # clés API dans le trousseau (keyring), fournisseurs
│   ├── sources/
│   │   ├── base.py           # interface GameSource, exceptions, DEFAULT_USER_AGENT
│   │   ├── memory.py         # InMemorySource (référence, tests)
│   │   ├── lichess.py        # berserk
│   │   └── chesscom.py       # httpx, PubAPI
│   ├── storage/
│   │   ├── database.py       # SQLite (migrations versionnées)
│   │   └── sync.py           # mise à jour incrémentale
│   ├── analysis/
│   │   ├── engine.py         # Stockfish via chess.engine, pool de moteurs
│   │   ├── stockfish_install.py  # téléchargement de la version épinglée
│   │   ├── classify.py       # win %, précision, catégories, rapport
│   │   ├── book.py           # livre d'ouvertures (coups théoriques), lu depuis openings/book.tsv
│   │   ├── openings/         # TSV de lichess-org/chess-openings (CC0) + book.tsv pré-calculé
│   │   ├── arrows.py         # flèches des 1 à 3 meilleurs coups
│   │   ├── live.py           # analyse en direct de la position affichée (temps limité, moteur dédié)
│   │   └── game_analyzer.py  # Game -> GameReport (parallèle)
│   ├── coach/
│   │   ├── prompt.py         # faits du moteur -> messages (consignes selon le style)
│   │   ├── llm_client.py     # Coach : chaîne de modèles + repli (litellm)
│   │   ├── tactics.py        # faits tactiques du prompt (menaces, pièces en prise, bilan des prises)
│   │   └── standard.py       # commentaires préparés (théorique, meilleur, excellent, bon) sans LLM
│   ├── speech/
│   │   ├── voices.py         # voix Piper épinglées (commit Hugging Face + SHA-256)
│   │   ├── text.py           # notation restante -> français oral (Qc3 -> « dame c3 »)
│   │   ├── cache.py          # cache disque des audios (phrases standards gardées, commentaires élagués)
│   │   └── tts.py            # Speaker : Piper (local) ou edge-tts (en ligne), repli Piper
│   └── ui/
│       ├── api.py            # méthodes exposées au JS (pywebview.api.*)
│       ├── analysis_service.py  # thread d'analyse : partie ouverte prioritaire + arrière-plan
│       ├── comment_preparer.py  # commentaires + voix des fautes du joueur, préparés en tâche de fond
│       ├── game_view.py      # partie / analyse -> positions, coups, flèches prêts à afficher
│       ├── serialize.py      # dataclasses -> dict JSON
│       └── web/
│           ├── index.html    # deux écrans : #home (liste) et #game (partie)
│           ├── css/app.css   # thème sombre (variables CSS, color-scheme: dark)
│           ├── img/          # icon.png (fenêtre, 256 px), lichess.png et chesscom.png (colonne « Site »)
│           ├── sound/        # move.wav : son des coups (fait par Florian)
│           ├── js/           # modules ES : main (écrans), home, game, board, chart, evalbar, explain,
│           │                 # moves, navigation, format, api, mock, mock-data (généré) ; board : échiquier d'analyse
│           └── vendor/       # chessground, ECharts (versions épinglées, voir vendor/README.md)
├── tools/make_mock_data.py   # régénère js/mock-data.js (vraies analyses Stockfish des fixtures)
├── tools/make_opening_book.py  # régénère analysis/openings/book.tsv depuis les TSV de Lichess
├── tools/make_move_sound.py  # son de secours synthétisé (move.wav actuel : son fait par Florian)
└── tests/
    ├── fixtures/             # réponses JSON / NDJSON enregistrées
    └── test_*.py
```

## Contrat de données (`models.py`)

- `GameMeta` : id, site (`lichess` | `chesscom`), date (avec fuseau), blancs, noirs, Elo, cadence (format PGN `TimeControl`), résultat, ouverture (ECO + nom) ; `Game` : `GameMeta` + PGN brut
- `Player` : un joueur (une personne), pseudo `lichess` et/ou `chesscom` (différents possibles), `accounts` → `[(site, pseudo)]`
- `SyncState`, `SyncReport` : état et bilan de synchronisation d'un compte
- `Score` (point de vue des blancs, `cp` ou `mate`), `EngineLine`, `PositionAnalysis` (lignes MultiPV, nom du moteur), `MoveArrow`
- `MoveEval` (+ `missed: MissKind | None`), `MoveCategory`, `MissKind`, `SideReport` (compteurs + occasions manquées), `GameReport`, `GameAnalysis` (rapport + analyse de chaque position, pour les flèches), `ReportSummary` (résumé gardé en base)
- `CoachStyle`, `CoachModel`, `CoachRequest` (faits du moteur, **sans pseudo**, `by_opponent`), `CoachResponse`, `ModelCheck` (test d'un modèle : ok, `kind`, raison en français, détail sans la clé)
- `SpeechEngine` (`piper` | `edge`), `SpeechAudio` (octets WAV/MP3 en mémoire, moteur, voix, `note` de repli)

## Choix techniques validés

| Sujet | Choix |
|---|---|
| Interface | **pywebview** (fenêtre de bureau, moteur WebKitGTK sous Linux) + HTML/CSS/**JavaScript** (modules ES natifs, sans build : Node n'est pas installé) |
| Échiquier | **chessground** (l'échiquier de Lichess, v10.5.0, GPL-3) : animations, flèches avec épaisseur (`modifiers.lineWidth`) et opacité par flèche |
| Graphique | **ECharts 6.1.0** (module ES dans `vendor/echarts/`, Apache-2.0) ; clic n'importe où = aller au coup le plus proche. **Piège** : `visualMap` plante (`d[0].coord`) avec un axe numérique → deux aires séparées au-dessus / en dessous de 50 % |
| Barre d'évaluation | élément HTML/CSS maison, affiche le win % |
| Règles, PGN, moteur | **python-chess** (paquet PyPI `chess`), `chess.engine.SimpleEngine` |
| Lichess | **berserk** (client officiel) |
| Chess.com | **httpx** directement sur la PubAPI |
| Stockage | **SQLite** (`sqlite3` de la stdlib) + export PGN |
| Concurrence | threads (appels pywebview, `ThreadPoolExecutor` pour le pool de moteurs) ; pas d'asyncio |
| LLM | **litellm**, avec une liste de modèles et un fallback automatique |
| Synthèse vocale | **edge-tts** (en ligne, Microsoft) par défaut, **Piper** (`piper-tts` 1.8, local, GPL-3) en repli automatique ou au choix, derrière la même interface |
| Lecture audio | élément HTML5 `<audio>` sur un **data URI** (WAV/MP3 produit en mémoire par Python, pas de fichier temporaire) ; WebKitGTK passe par GStreamer |
| Paramètres | fichier **TOML** (`~/.config/chess_analyzer/config.toml`, lecture `tomllib`, écriture `tomli-w`) |
| Secrets | **keyring** (trousseau de Linux Mint) — jamais en clair, jamais dans le dépôt |
| Tests | **pytest**, **respx** (mock httpx), **responses** (mock requests, utilisé par berserk). Pas de tests JS automatiques (pas de Node) : vérification visuelle |
| Environnement | **venv + pip à la main** (pas de uv, pas de poetry) |
| Licence | chessground est en **GPL-3** : une publication du dépôt devra être sous GPL-3 (ajouter `LICENSE` à ce moment-là). Stockfish (GPL-3) est téléchargé à part |

Bibliothèques JS : copiées dans `ui/web/vendor/` (versions épinglées, hors ligne), listées avec leur source dans `ui/web/vendor/README.md`.

## Environnement de développement (sans uv)

Python 3.11 minimum (pour `tomllib`). pywebview a besoin de **PyGObject + WebKitGTK**, fournis par le système (PyPI ne distribue PyGObject qu'en sources) : le venv est donc créé avec **`--system-site-packages`**.

```bash
sudo apt install python3-venv python3-gi gir1.2-webkit2-4.1   # déjà présents sur Linux Mint 22
cd chess-analyser
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
python -m chess_analyzer.analysis.stockfish_install   # Stockfish 19 vérifié, sans sudo
python -m chess_analyzer.speech.voices   # voix Piper siwis (63 Mo, sinon téléchargée à la 1re lecture)
python -m chess_analyzer                 # lancer l'application (--debug : inspecteur web, --db FICHIER)
pytest                                   # lancer les tests (pytest -m "not engine and not piper" sans Stockfish ni voix)
```

Dépendances (`pyproject.toml`, layout `src/`, setuptools, fichiers `ui/web/**` en `package-data`) :

- **runtime actuel** : `berserk`, `chess`, `edge-tts`, `httpx`, `keyring`, `litellm`, `piper-tts`, `pywebview`, `tomli-w`
- **`[tts-online]`** : ancienne option (edge-tts), gardée pour les commandes déjà écrites
- **dev `[dev]`** : `pytest`, `ruff`, `responses`, `respx`

Développer l'interface dans un navigateur, sans Python : `python -m http.server 8765 -d src/chess_analyzer/ui/web`. Hors pywebview, `js/api.js` bascule sur `js/mock.js` (bandeau « Données factices »). `js/mock-data.js` est **généré** par `game_view()` à partir des fixtures de tests (ne pas l'éditer à la main).

PyCharm :
- Interpréteur : *Settings → Python Interpreter → Add → Existing* → `.venv/bin/python`
- `src/` marqué *Sources Root* ; pytest comme lanceur de tests par défaut
- Configuration *Run* de type *Module* : `chess_analyzer`

Le `.venv/`, les bases SQLite locales, les fichiers WAV générés et les voix Piper téléchargées sont dans `.gitignore`.

## Notes techniques par module

### sources/
- Interface : `fetch_games(username: str, since: datetime | None) -> Iterator[Game]` ; `since` inclus, ordre non garanti, erreurs levées dès l'appel.
- **Lichess** : export des parties d'un joueur avec `since` (timestamp ms) pour l'incrémental ; demander les évaluations quand elles existent (parties déjà analysées sur Lichess) pour économiser Stockfish. Token facultatif (débit plus élevé).
  **User-Agent identifiable obligatoire** : `/api/games/user/{user}` renvoie **404** (comme un pseudo inconnu) aux User-Agent génériques (`python-requests`, `curl`), d'où `DEFAULT_USER_AGENT` dans `sources/base.py`. Le flux anonyme passe vite en 429 si on répète les appels.
  **Filtre `perfType`** (cadences classiques + chess960) envoyé à Lichess : sans lui, les variantes (antichess, atomic…) sont renvoyées puis jetées, et comme elles ne font pas avancer la date de reprise, elles seraient retéléchargées à chaque synchro (mesuré sur Pionnier : 68 → 55 parties reçues, aucune perdue). Les parties `fromPosition` sont rangées sous leur cadence (lila `PerfKey.byVariant`) donc conservées. **Piège** : avec `perfType`, Lichess traite `since` comme strict (exclut la partie commencée à la milliseconde exacte), alors qu'il est inclusif sans filtre → on envoie `since - 1 ms`.
- **Chess.com** : `GET /pub/player/{user}/games/archives` (liste des mois), puis `GET /pub/player/{user}/games/{YYYY}/{MM}`. Pas de clé. **User-Agent identifiable obligatoire** (nom de l'outil + contact ; `chess-analyzer/0.1.0` sans contact est accepté pour l'instant, contact à rendre configurable). Gérer les 429 avec une pause. Les archives regroupent les parties par mois de **fin** ; le JSON n'a pas d'heure de début pour les parties live (seulement `end_time`) ; les parties bughouse n'ont pas de PGN.

### storage/
- Tables : `games` (clé unique site + id, métadonnées, PGN), `sync_state` (dernière partie par compte et par site), `reports` (migration 2 : **résumé** de la dernière analyse par partie — moteur, profondeur, précision, ACPL et compteurs par camp ; clé étrangère vers `games` en cascade), `players` (migration 3 : pseudos Lichess et/ou Chess.com d'une même personne, chacun unique sans casse ; la migration a regroupé les comptes déjà synchronisés de même pseudo). `delete_player` nettoie la base : joueur, `sync_state` de ses comptes, ses parties et leurs résumés (cascade), sauf les parties jouées contre un autre compte enregistré. Les parties d'un joueur = `list_games(accounts=player.accounts)` (chaque pseudo sur son site). Schéma versionné par `PRAGMA user_version` + tuple `MIGRATIONS` (ne jamais modifier une migration publiée).
- Synchro : `since` = date de la dernière partie de la dernière synchro **terminée** ; enregistrement par lots ; une interruption garde les parties reçues mais ne fait pas avancer l'état (Lichess envoie les plus récentes d'abord). Chess.com : la source saute les mois antérieurs à `since`.
- **Décision : pas d'analyse coup par coup ni de cache d'évaluations en base.** La partie est réanalysée à l'ouverture (≈ 2,5 à 5 s avec le pool de moteurs déjà démarré). Mesuré sur 6 parties de 72 demi-coups : PGN 2,5 Ko/partie, résumé +0,22 Ko, éval + meilleur coup par demi-coup +1,7 Ko, analyse complète (2 lignes avec variantes) +27,5 Ko (≈ 434 Mo pour 10 000 parties). Le coût réel du stockage complet serait la gestion des versions du moteur et de l'invalidation, pas la taille. Le résumé sert à la liste des parties et aux statistiques sans réanalyse.

### analysis/
- **Installation de Stockfish (décision validée)** : version **épinglée et testée** (Stockfish 19, tag `sf_19`, binaires « universels » qui choisissent seuls AVX2/AVX-512…), téléchargée à la demande depuis GitHub avec **vérification SHA-256**, dans `~/.local/share/chess_analyzer/engines/stockfish-19/` (sans sudo, licence `Copying.txt` conservée). Jamais de mise à jour automatique vers « la dernière » : les évaluations changent d'une version à l'autre et les noms des fichiers publiés aussi (changés entre SF 18 et SF 19). Changer de version = mettre à jour `STOCKFISH_VERSION`, `RELEASE_TAG` et `ASSETS` (champ `digest` de l'API GitHub) après tests. apt ne propose que SF 16. Pas de binaire officiel sur PyPI (le paquet `stockfish` n'est qu'une surcouche) et pip n'exécute rien après l'installation. Plus tard : boîte de dialogue « Télécharger (81 Mo) / Choisir un fichier », et éventuellement binaire embarqué dans un AppImage ou un Flatpak (GPLv3 : joindre la licence et le lien vers les sources).
- **Recherche du moteur** (`find_stockfish`) : chemin des paramètres > `STOCKFISH_PATH` > version installée par l'appli > `stockfish` dans le `PATH` > `/usr/games/stockfish`.
- **Nom du moteur** (`PositionAnalysis.engine_name`) gardé dans chaque analyse et dans le résumé en base.
- **`MultiPV = 2`** : deux flèches (le meilleur coup et le suivant). Mesuré à profondeur 14 : 1 ligne 0,12 s, 2 lignes 0,14 s, 3 lignes 0,30 s par position.
- **Flèches (choix de Florian)** : coup n°1 le plus épais et opaque ; coup n°2 plus fin proportionnellement à l'écart de win % avec le n°1 (même épaisseur s'ils se valent, minimum à partir de 15 points) et un peu transparent (`analysis/arrows.py`, `MoveArrow`). chessground les dessine nativement : épaisseur via `modifiers.lineWidth`, opacité via la brosse.
- Analyse **progressive** : passe rapide sur toute la partie (graphique, catégories, profondeur 14), puis **analyse en direct** de la position affichée (`analysis/live.py`, ci-dessous).
- **Analyse en direct** (choix de Florian, comme l'analyse locale de Lichess) : **limite de temps, pas de profondeur** (`[live] time_s` 4 à 12 s par pas de 2, défaut 8), `lines` 1 à 3 (flèches, la 3e à 40 %), `threads` 1 à `os.cpu_count()` (défaut cœurs − 1), `hash_mb` 16 Mo à 1 Go (au plus ¼ de la RAM). **Moteur dédié** (`LiveAnalyzer`, un thread, Stockfish à plusieurs threads, démarré au premier besoin), distinct du pool à 1 thread. `engine.analysis(board, Limit(time=…), multipv=k)` de python-chess en flux : publication à chaque **profondeur complète** (toutes les lignes reçues, bornes `lowerbound`/`upperbound` ignorées), au plus toutes les 150 ms, puis résultat final (`done`) ; une nouvelle position `stop()` la recherche aussitôt (pas de final pour une position quittée) ; nouveaux réglages : moteur reconfiguré (`Threads`, `Hash`) et position relancée. Mesuré (i7-6700, 7 threads, 8 s) : milieu de partie profondeur 21 à 24 (1,7 à 2,5 Mn/s), finale ≈ profondeur 20 en 3 s (4,5 Mn/s). CLI `python -m chess_analyzer.analysis.live [FEN] --time 8 --lines 2`.
- Chaque position est analysée **une fois** : son analyse sert d'« après » au coup précédent et d'« avant » au suivant (n coups → n + 1 analyses, évals cohérentes).
- **Profondeur (mesurée contre une référence p24, i7-6700, SF 19)** : p12 0,09 s/position, catégorie et 2 meilleurs coups identiques à la référence 3 fois sur 7 ; **p14 0,31 s, 5/7** ; p16 0,93 s, 5/7 ; p18 1,6 s, 6/7 ; p20 3,2 s, 5/7 ; **p30 : 36 à 450 s pour une seule position** (1 à 7 h par partie), inutilisable, et pas plus stable (meilleur coup différent de p24 une fois sur deux). Les gaffes et erreurs sont stables dès p12 ; les écarts concernent les coups limites. Choix : **profondeur 14** (`QUICK_DEPTH`).
- **Parallélisme** : à profondeur fixe, plusieurs threads dans un même Stockfish ralentissent (Lazy SMP explore beaucoup plus de nœuds). On lance donc un **pool de moteurs à 1 thread** (`open_engines`, `default_pool_size()` = cœurs − 1, au plus 6, hash 16 Mo, ≈ 170 Mo par moteur NNUE compris) qui se partagent les positions. Partie de 72 demi-coups : 1 moteur 11,4 s, 4 moteurs 3,9 s, 6 moteurs 3,2 s (≈ 1 Go). Démarrage ≈ 0,35 s par moteur : l'UI garde le pool ouvert toute la session. Plusieurs threads restent utiles pour approfondir **une** position avec une limite de temps (analyse en direct).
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
  - **Marques en plus de la catégorie** (`MissKind`, le coup reste compté comme erreur/gaffe), si le coup perd ≥ 5 points de win % et n'est pas celui du moteur :
    - **Prise manquée** : le meilleur coup gagnait ≥ 2 points de matériel (`material_won`, même échange simple que le sacrifice ; prendre la même pièce autrement ne compte pas) ;
    - **Occasion manquée** (« Miss » de Chess.com) : le coup adverse précédent était une erreur ou une gaffe ;
    - si les deux s'appliquent, on garde « prise manquée ». Constantes `MISSED_MIN_LOSS`, `MISSED_CAPTURE_MIN_GAIN`.
  - **Coup théorique** (`MoveCategory.BOOK`, `analysis/book.py`) : livre = toutes les positions des 3 865 lignes de `lichess-org/chess-openings` (CC0, commit épinglé `SOURCE_COMMIT`, ≈ 8 000 positions, clé Zobrist). Rejouer les lignes prend 2,5 s → `openings/book.tsv` pré-calculé (`tools/make_opening_book.py`, relu en 11 ms ; un test vérifie qu'il est à jour). Un coup est théorique si tous les coups depuis la position de départ standard l'ont été (transpositions comprises). `mark_book_moves` remplace meilleur / excellent / bon / très bon / forcé / imprécision par « Coup théorique » (précision inchangée, marque manquée retirée) ; **erreur et gaffe restent signalées** (gambits douteux nommés). Liste des coups : couleur « livre », pas de symbole.

### coach/
- Le prompt fournit **les faits du moteur** : coup joué, catégorie et marque manquée, meilleur coup, meilleure suite (6 demi-coups en SAN), **coups en clair** (`describe_move` : « le fou noir va de c8 en e6 et prend la tour blanche », roques, en passant, promotion, échec — coup joué, meilleur coup et 1er coup de la réponse ; sans ça les LLM devinaient la pièce et se trompaient, vu sur 3 positions × 4 IA le 28/11/2026), **meilleure réponse de l'adversaire après le coup joué** (c'est elle qui montre pourquoi un coup est mauvais, ex. `5...Bb4` qui cloue la dame), évaluations avant/après, chances de gain, phase de jeu (finale si matériel hors pions ≤ 13 ; ouverture jusqu'au coup 12), Elo des deux joueurs, FEN. **Aucun pseudo** n'est envoyé. Le LLM **explique** ; il ne doit pas analyser lui-même ni inventer de variantes.
- **Faits tactiques calculés** (`coach/tactics.py`, python-chess, ajoutés le 28/11/2026 après la comparaison des IA : seul Claude voyait la fourchette e4-e5) : pièces menacées par le coup joué, le meilleur coup et la réponse (non défendues ou valant plus que l'attaquant ; « attaque double » si deux), pièces du joueur laissées en prise après le coup (prises légales, clouages respectés), bilan des prises de la meilleure suite et de la réponse (6 demi-coups, prolongés par les reprises pour ne pas couper un échange ; « +2 pour les blancs »). Le message système dit qu'ils sont sûrs et qu'il faut s'en servir. Résultat (TEMP/comparaison-ia-v3.md) : les 4 modèles gratuits expliquent désormais l'attaque double. `clean_text` garde l'apostrophe tapée en accent grave (« C`est » donnait « C est »).
- Réponse demandée : **français**, **sans markdown** (nettoyage en plus côté Python : `clean_text`), coups dits « comme à l'oral », vocabulaire adapté à l'Elo.
- **Point de vue** (choix de Florian) : le JS envoie la couleur du joueur (`viewer`, celle du compte sinon celle d'en bas) avec `comment` / `speak` / `prepare_comments` ; un coup de l'autre camp donne `CoachRequest.by_opponent` → consigne `OPPONENT_RULE` (« ton adversaire fait une erreur, ça lui coûte… », jamais « ton coup », dire comment en profiter), faits réécrits (Elo du joueur à qui l'on parle, chances de gain de l'auteur du coup, meilleure réponse du joueur). Phrases standards : `OPPONENT_PHRASES` (3 par catégorie, « Ton adversaire a joué le meilleur coup. »…), soit 24 phrases à pré-générer. Clé des caches de commentaires et de voix : `(site, id, demi-coup, style, viewer)`.
- **Styles** (choix de Florian) : `coach` par défaut (tutoie, 3 à 5 phrases), `short` (neutre et impersonnel, 1 à 2 phrases), `detailed` (tutoie, 6 à 8 phrases pédagogiques). Paramètre `[coach] style` du TOML, modifiable dans ⚙ Paramètres.
- **Chaîne par défaut** (choix de Florian, gratuite) : `gemini/gemini-flash-latest` → `gemini/gemini-flash-lite-latest` (même clé, relais quand flash est surchargé) → `groq/openai/gpt-oss-120b` ; **Mistral retiré** (devenu payant, 28/11/2026 : retiré de `PROVIDERS`, un maillon `mistral` d'un ancien `config.toml` est ignoré à la lecture) ; un fournisseur sans clé est sauté, une erreur (429, clé refusée, délai, panne, réponse vide) fait passer au suivant (`num_retries=0`). Claude (`claude-haiku-5-5`) possible en ajoutant un maillon dans `[coach] models`. **Ordre d'essai** modifiable dans ⚙ Paramètres (↑ ↓, `set_coach_models`, appliqué tout de suite au `Coach`). `CoachResponse.failures` liste les fournisseurs sautés et pourquoi, affichés sous le commentaire (« Sautés : Gemini (Google) : service indisponible · … »). HTTP 402 → `billing` (« abonnement ou crédit requis »).
- **Constaté le 27/11/2026** : `gemini-flash-latest` en 503 « high demand » de façon répétée (parfois délai de 30 s dépassé), `gemini-flash-lite-latest` répond en 0,6 s, `gemini-2.5-flash` n'est plus ouvert aux nouveaux utilisateurs  ; Mistral renvoyait 402 `billing_no_api_budget_configured` (d'où son retrait). `max_tokens` large (2048) : Gemini récents et gpt-oss « réfléchissent » sur ce budget.
- litellm s'importe en **≈ 5 s** : import différé au premier commentaire (`LiteLLMClient`). `Coach` ne dépend pas de litellm (protocole `LLMClient`, `ProviderError(kind)`), testé avec un faux client ; la traduction des exceptions litellm est testée avec `monkeypatch` sur `litellm.completion`.
- **Clés API** : trousseau GNOME via `keyring` (service `chess-analyzer`, nom = fournisseur), repli sur `GEMINI_API_KEY` / `GROQ_API_KEY` / `ANTHROPIC_API_KEY` pour le développement. Saisies dans ⚙ Paramètres ; l'API ne renvoie **jamais** la clé, seulement `configured`. Les tests utilisent un backend keyring en mémoire, jamais le vrai trousseau.
- **Commentaires standards** (`coach/standard.py`, choix de Florian) : coup théorique, meilleur, excellent ou bon coup → **une des 3 phrases fixes de sa catégorie, tirée au hasard** (`PHRASES`, 12 en tout), courtes et directes, sans référence à Stockfish ni au moteur (ex. « C'est le meilleur coup, rien à redire. »), instantanée, sans LLM (`provider` = `standard`, « Commentaire standard », pas de durée affichée). Elles ne citent ni le coup, ni les %, ni l'ouverture (affichés dans l'explication) ; le style du coach ne s'y applique pas. Tirée une fois par coup puis gardée dans le cache des commentaires. Les autres catégories (brillant, très bon, forcé, fautes) passent par le LLM.
- **Test des clés** (choix de Florian) : `Coach.check()` envoie « Réponds juste : OK » à chaque modèle de la chaîne, **en parallèle**, délai **4 s** (choix de Florian) avec **échéance stricte** (litellm dépasse parfois son `timeout` : 31 s vus pour 10), litellm préchargé dans un thread au démarrage (`preload`, `app.py`) ; sans clé → `no_key`, pas d'appel. `Api.test_coach(force)` garde le résultat 10 min (`COACH_CHECK_TTL_S`), vidé par `set_api_key` / `set_coach_models`. ⚙ Paramètres teste à l'ouverture (« test en cours… ») : fournisseur « ✓ fonctionne (durée) » si un de ses modèles répond, sinon **la raison en rouge** (clé refusée, quota dépassé, abonnement requis, service indisponible, délai dépassé), message du fournisseur en infobulle ; même statut par modèle dans « Ordre d'essai » ; bouton « ↻ Retester » ; modèles en échec rappelés dans la barre d'état. Mesuré : un modèle muet (faux serveur local) est déclaré « délai dépassé » à l'échéance exacte (4,0 s).
- CLI : `python -m chess_analyzer.coach.llm_client --last <pseudo> --ply N [--style …] [--dry-run]`.

### speech/
- Interface : `Synthesizer.synthesize(text) -> SpeechAudio` (octets en mémoire). `Speaker.speak(text)` passe le texte par `speakable`, choisit le moteur selon `[speech]`, et **se rabat sur Piper** si edge-tts échoue (`note` affichée). L'arrêt de la lecture se fait côté JS (`<audio>`).
- **Choix de Florian** : **edge-tts par défaut** (`fr-FR-DeniseNeural` / `fr-FR-HenriNeural`, envoie le texte du commentaire, sans pseudo, à Microsoft), repli automatique sur Piper (voix **`fr_FR-siwis-medium`** femme, `fr_FR-tom-medium` homme) ; **lecture automatique** dès que le commentaire arrive (désactivable), boutons ⏹ Stop / 🔊 Réécouter.
- **Voix Piper épinglées** comme Stockfish : URL sur un **commit fixe** du dépôt Hugging Face `rhasspy/piper-voices` (`VOICES_COMMIT`), taille et SHA-256 par fichier (`.onnx` + `.onnx.json`), installées dans `~/.local/share/chess_analyzer/voices/<nom>/` (dossier temporaire puis renommage). Téléchargées à la première lecture (progression publiée dans `state.speech`) ou par la CLI `speech.voices`.
- Mesures (i7-6700) : siwis chargement 0,5 s, synthèse **0,8 s pour 15 s** de parole (22 kHz, ≈ 40 Ko/s de WAV) ; tom 1,7 s (44 kHz, fichiers 2× plus gros) ; edge-tts ≈ 1,8 s (MP3 24 kHz, ≈ 20 Ko pour une phrase).
- **Cache disque des audios** (`speech/cache.py`, choix de Florian) : `~/.local/share/chess_analyzer/speech/` ; clé SHA-256 de « moteur|voix|texte lu » ; `standard/` = phrases des commentaires standards (24 par voix), effacées seulement si leur texte change, `comments/` = autres audios, les moins récemment lus effacés au-delà de 100 Mo. `Speaker.speak(text, keep)` relit le disque avant de synthétiser (repli Piper gardé sous Piper). `Speaker.prepare` efface les phrases standards obsolètes de la voix (`standard/<moteur>-<voix>/`, `prune_standard`) puis pré-génère les 24 phrases avec le moteur choisi, sans repli, sans télécharger de voix Piper, arrêt à la première erreur ; `Api.prepare_standard_audio` le lance en arrière-plan au démarrage (`app.py`) et après un changement de voix ou de moteur. Mesuré (edge-tts, Denise) avec 26 phrases : 45 s une seule fois, 1,1 Mo, relecture 0,6 ms (24 phrases aujourd'hui : ≈ 40 s, 1 Mo).
- `PiperVoice` chargé une fois par voix et protégé par un verrou (appels pywebview sur plusieurs threads) ; import de `piper` différé.
- edge-tts : `Communicate(...).save_sync()` (asyncio caché dans un thread par edge-tts) ; un nom de voix refusé lève `ValueError`, une voix inexistante `NoAudioReceived` → `SpeechError` → repli.
- `text.py` (`speakable`) : garde-fou si le LLM laisse de la notation (anglaise ou française, `R` = tour) : `5...Bb4` → « coup 5 des noirs, fou b4 », `Nxf3+` → « cavalier prend f3, échec », `O-O` → « petit roque », `Qc3??` → « dame c3, une gaffe ». Une case seule (« e4 ») et la ponctuation d'une phrase (« e4? ») ne sont pas touchées.
- CLI : `python -m chess_analyzer.speech.tts "texte" [--engine edge] [--voice …] [--out f.wav]`, `python -m chess_analyzer.speech.voices [--voice …] [--list] [--force]`.

### ui/
- **Deux écrans** (choix de Florian) :
  - **accueil** (`#home`) : sélecteur de compte (= joueur) avec « ✎ Modifier ce compte… » et « + Ajouter un compte… » : formulaire à **deux champs**, pseudo Lichess et pseudo Chess.com, l'un ou l'autre ou les deux, éventuellement différents (choix de Florian) ; le compte est enregistré puis synchronisé, une erreur (pseudo mal tapé) laisse le formulaire ouvert pour corriger ; « Retirer ce compte » (en modification, confirmation en deux clics « Supprimer N parties ? », refusé pendant une mise à jour) supprime aussi ses parties de la base ; « Mettre à jour », état de l'analyse d'arrière-plan (« Analyse : n/N », ⏸/▶) ; tableau pleine largeur, une ligne par partie vue depuis le compte : date, site (logo Lichess ou Chess.com, `img/`, celui de Lichess inversé en blanc pour le thème sombre), adversaire (Elo), mon Elo, Victoire/Défaite/Nulle, ma précision / celle de l'adversaire, ?! ? ??, prises/occasions manquées (◆ ■), cadence, ouverture ; la ligne se met à jour en direct à la fin de son analyse ;
  - **partie** (`#game`) : « ← Parties » (ou Échap), ⚙ Paramètres en haut à droite ; à gauche graphique de l'avantage (hauteur fixe, points cliquables) + légende, puis bilans des deux camps ; au centre barre d'évaluation + échiquier avec les 2 flèches ; à droite coups avec symboles colorés + panneau d'explication (catégorie, chances de gain avant → après, précision, meilleur coup et sa ligne, prise/occasion manquée) + bouton **« 💬 Commentaire »** (coach LLM, « Le coach réfléchit… », texte + fournisseur et durée, gardé par coup), lu à voix haute (⏹ Stop / 🔊 Réécouter, « Téléchargement de la voix : n / 63 Mo », arrêt au retour à la liste ou à l'ouverture d'une autre partie) ;
  - **⚙ Paramètres** (`<dialog>` sur l'accueil) : style du commentaire, lecture à voix haute (automatique ou non, moteur — edge-tts grisé s'il n'est pas installé —, voix avec « installée » / « 63 Mo à télécharger »), une ligne par fournisseur (état, champ masqué, Enregistrer/Effacer, adresse pour obtenir la clé).
- **`AnalysisService`** (un thread, possède le pool de moteurs) : `analyse_now` (partie ouverte, prioritaire : interrompt l'arrière-plan à la position suivante, annule la demande prioritaire précédente) ; arrière-plan des parties sans résumé, plus récentes d'abord, pause, `wake()` après une synchro ; parties illisibles sautées pour la session ; sans Stockfish, message clair et l'arrière-plan s'arrête. `set_live_busy(bool)` : pendant l'analyse en direct, l'arrière-plan s'interrompt (à la position suivante) et attend ; la partie qu'on ouvre reste prioritaire. Publie `background`, `summary`, `analysis` dans `window.state`. Démarré par `webview.start(service.start)`, arrêté à la fermeture.
- `api.py` : `get_players` (comptes avec état de synchro et nombre de parties), `save_player(player_id, lichess, chesscom)` (création ou modification, sans téléchargement), `delete_player(player_id)` (→ `{deleted_games}`, vide les analyses et commentaires en cache), `list_games(player_id, limit, offset)` (avec `summary` de chaque partie), `open_game`, `analyse_game` (→ `analysis_view`, `None` si une autre partie a été ouverte ; garde les 5 dernières `GameAnalysis` pour le coach et **vide les commentaires** de la partie, car une réanalyse peut changer le meilleur coup), `comment(site, id, ply)` (cache par partie, demi-coup et style), `speak(site, id, ply)` (lit le commentaire en cache → `{audio: data URI, engine, voice, note}`, cache mémoire de 20 audios + cache disque, un repli n'est pas gardé en mémoire), `prepare_standard_audio()` (pré-génération en arrière-plan), `prepare_comments(site, id, couleur)` / `stop_comments()` (commentaires des fautes du joueur en tâche de fond), `get_settings` (avec `speech` : moteurs, voix et leur état) / `set_coach_style` / `set_api_key` / `set_speech` / `test_coach(force)`, `set_background_paused`, `background_status`, `sync` (une seule à la fois, progression publiée dans `state.sync`), `cancel_sync`. Échiquier d'analyse : `start_position()`, `explore_move(fen, uci, chess960)` (→ demi-coup avec `dests`), Analyse en direct : `live_analyse(fen, chess960)` (ne bloque pas ; résultats dans `state.live` = `{fen, engine, depth, nps, elapsed_s, time_s, done, error, view}`, `view` = `position_view` avec `lines` `[{eval, line}]` ; résultat final gardé par FEN + temps + lignes, LRU 200, republié tout de suite), `live_stop()` (retour à la liste), `set_live(changes)` (bornes vérifiées, appliqué tout de suite). Les exceptions deviennent des promesses rejetées côté JS ; messages en français. Les méthodes/attributs privés (`_…`) ne sont pas exposés par pywebview.
- `game_view(game, username)` : position de départ (FEN, Chess960 respectés) + pour chaque demi-coup `ply`, `move_number`, `is_white`, `san`, `uci`, `fen`, `last_move`, `check`, `turn`, `dests` (cases atteignables par pièce, `legal_dests` : clouages et échecs gérés par python-chess) ; orientation = couleur du compte ; `termination` traduite (`termination_fr`, « Normal » masqué).
- **Tout en français** (`translate.py`) : fins de partie de Lichess et de Chess.com (« X won by checkmate » → « X gagne par échec et mat », « Game drawn by agreement » → « Nulle par accord mutuel »…) ; noms d'ouvertures (`opening_fr`) des deux formats (Lichess « French Defense: Exchange Variation », Chess.com « French Defense Exchange Variation 3...exd5 » sans apostrophes) : dictionnaire `PHRASES` (familles et expressions courantes) + règles (« X Variation » → « variante X », adjectifs accordés, « Accepted » → « accepté(e) »), noms propres gardés, coups de Chess.com conservés (« O O » → « O-O »). Traduction **à l'affichage** (`meta_to_dict`, commentaires standards) : la base garde les noms des sites. Vérifié sur les 138 noms de la base, les 3 865 du livre et **4 061 noms Chess.com** collectés le 27/11/2026 sur 24 mois de parties d'Hikaru (11 132 parties, outil temporaire non gardé ; l'API Chess.com refuse les archives de MagnusCarlsen : 404). Règles en plus : adjectifs de nationalité juste après le nom (« défense sicilienne fermée »), préfixes liés (« semi-classique », « anti-Colle »), adjectifs composés (« est-indienne »), expression connue détachée en fin de segment ; il reste surtout des noms propres (Najdorf, Pterodactyl, Grand Prix…).
- `analysis_view(analysis)` : pour chaque position (`position_view`, réutilisé par l'échiquier d'analyse) `win_white`, `eval`, `arrows` (`orig`, `dest`, `width`, `opacity`, `rank`), `best_line` ; pour chaque coup catégorie, symbole, précision, `missed`, meilleur coup en SAN, chances de gain, `best_gain`. Flèches chessground : brosses `best` (opaque) / `second` (60 %), `modifiers.lineWidth` = 15 × `width` (min 4).
- **Colonnes proportionnelles** (écran de partie) : `grid-template-columns: minmax(260px, 1fr) auto minmax(260px, 1fr)` ; l'échiquier (`--board` = min(100vw − 600px, 100vh − 230px)) fixe la colonne centrale, les deux colonnes se partagent le reste. Mesuré : 260 / 400 / 260 px à 1000 px de large, 325 / 670 / 325 à 1400, 535 / 770 / 535 à 1920.
- **Son des pièces** (choix de Florian) : « poc » à chaque coup affiché, en lecture (← →, clic sur un coup ou le graphique) comme pour un coup joué à la main ; pas à l'ouverture d'une partie ni en tournant l'échiquier (`refreshBoard` compare la FEN affichée, `state.shownFen`). Son **fait par Florian** (`ui/web/sound/move.wav`, pièces posées sur un échiquier, 0,11 s, 44,1 kHz) ; `tools/make_move_sound.py` synthétise un son de secours (choc de bois, 0,09 s) et **remplacerait** le sien. Lu par `js/sound.js` (4 `<audio>` pour les coups rapprochés). Réglage `[sound] move` / `volume` (0 à 100, défaut 50) du TOML, dans ⚙ Paramètres (case + curseur, aperçu à chaque changement), `Api.set_sound`. `.gitignore` ignore `*.wav` sauf ce fichier.
- **Analyse en direct à l'écran** : chaque position affichée (partie, variante, échiquier libre) est demandée à `live_analyse` après l'analyse de la partie (pas pendant : on ne dispute pas les cœurs au pool) ; flèches et barre d'abord celles de la profondeur 14, puis celles du direct dès qu'elles arrivent (même FEN que l'affichée) ; bloc `#live` dans la colonne de droite : « ⟳ Stockfish 19 · profondeur 22 · 1,7 Mn/s · 5 / 8 s » puis « ✓ … · 8 s », et les lignes (éval + 6 demi-coups). La catégorie, la précision, le graphique et le coach restent ceux de la profondeur 14. ⚙ Paramètres, section « Analyse en direct » : 4 curseurs comme Lichess (temps, lignes « 2 / 3 », cœurs « 7 / 8 », mémoire), enregistrés au lâcher, la position affichée est relancée.
- **Dessins à la main** (choix de Florian, comme Chess.com, sans les émojis) : clic droit glissé = flèche orange (Ctrl rouge, Maj verte, **Ctrl + Maj bleue**), clic droit sur une case = case rouge (Ctrl orange, Maj verte, Ctrl + Maj bleue) ; Chess.com met le bleu sur Alt, mais sous Cinnamon Alt + clic droit redimensionne la fenêtre et Alt + clic gauche la déplace (vérifié par Florian) : Alt reste accepté, non documenté, même geste et même couleur = retrait, clic gauche = tout effacer sur la position. Gérés dans `js/board.js` (pas le dessin natif de chessground, qui suit les couleurs et modificateurs de Lichess) : case sous la souris par `getKeyAtDomPos`, flèches par `setShapes` (brosses `user-…`, à part des flèches de Stockfish en `setAutoShapes`), cases par `highlight.custom` (classes `hl-…`), `disableContextMenu`. Gardés par position (FEN sans compteurs) jusqu'à la fermeture de la partie (`clearAnnotations` dans `reset()`). Piège : chessground **masque** (`display: none`) les cases qui ne servent plus au lieu de les retirer du DOM.
- **Aide** : bouton « ? Aide » à côté de ⚙ Paramètres (choix de Florian), **F1** ou **?** ; `<dialog id="help-dialog">` en français (lire une partie, échiquier d'analyse, dessins, analyse en direct, coach) ; la navigation au clavier est coupée pendant qu'elle est ouverte. Résumé dans le README.
- Barre d'état : `status(message, isError, progress)` ; pendant l'analyse, barre de progression de gauche à droite (couleur des cases claires). Coordonnées de l'échiquier agrandies (≈ 1/28 de l'échiquier, en gras), toutes en brun foncé `#3b2a1a` (le blanc du thème brown se lisait mal sur les cases foncées).
- **Échiquier d'analyse** (choix de Florian) : bouton « ♟ Échiquier d'analyse » au milieu de la barre du haut. Accueil → **échiquier libre** (position de départ, `#game.free` : ni graphique, ni bilans, ni coups). Écran de partie : **échiquier toujours interactif** (choix de Florian, comme l'analyse de Lichess) : attraper une pièce suffit, pas de bouton à activer ; pendant une variante, bouton « ↩ Retour à la partie » au milieu de la barre (caché par `visibility` pour ne pas décaler ⚙). Pièces déplaçables (chessground `movable.dests` = `dests` de Python, point vert transparent sur les cases atteignables, anneau sur une prise) ; le coup est validé par `Api.explore_move` (`board.parse_uci`, roque « roi sur la tour » accepté, **promotion en dame** d'office, refus en français), la FEN de Python redessine l'échiquier, puis l'analyse en direct de la nouvelle position (flèches, barre, lignes) démarre comme pour toute position affichée. **Variante** `{base, moves, index}` : coupée après la position affichée à chaque nouveau coup, affichée en haut du panneau d'explication (coups cliquables) avec l'éval de la position ; le commentaire du coach du coup de la partie reste affiché (rejouer la suite qu'il explique) ; pas de lecture automatique pendant une variante. Hors pywebview (`mock.js`), `explore_move` est refusé (pas de règles en JS).
- **Icône** : `webview.start(icon=…)` + `GLib.set_prgname("chess-analyzer")` (classe de fenêtre X11) ; un raccourci `.desktop` doit avoir `StartupWMClass=chess-analyzer` pour que la barre des tâches de Cinnamon l'associe à la fenêtre.
- **Commentaires préparés en tâche de fond** (`ui/comment_preparer.py`, choix de Florian) : juste après l'analyse Stockfish, le JS appelle `prepare_comments(site, id, couleur du compte)` ; un thread prépare, dans l'ordre de la partie, le commentaire LLM puis la voix de **ses** imprécisions, erreurs et gaffes (`PREPARED_CATEGORIES`, pas l'adversaire). `comment()` / `speak()` appelés par le JS passent dans `priority()` : la tâche de fond attend avant chaque étape, puis reprend ; un verrou par commentaire évite deux appels LLM pour le même coup. Échec du coach (quota…) → arrêt pour la partie, erreur dans la barre d'état ; voix Piper non installée → voix sautée. Progression dans `state.comments` (`ready`), bouton « 💬 Commentaire (prêt) ». **En arrivant** sur une de ses fautes (300 ms sur le coup, une seule fois par arrivée), le commentaire s'affiche et se lit (lecture automatique) ; s'il n'est pas prêt, il passe en priorité. Arrêt en quittant la partie (`stop_comments`, aussi à l'ouverture d'une autre partie et à chaque nouvelle analyse) ; le prêt reste en cache. `KEPT_AUDIO` = 40. Vérifié en vraie fenêtre (faux coach à 1 s) : 3 fautes préparées sur 9 des deux camps, coup pas prêt affiché en 1 s sans double appel, rien après le retour à la liste.
- **Démarrage** : fenêtre agrandie (`maximized=True`) ; le dernier compte affiché est rétabli (`[ui] last_player` du TOML, `get_last_player` / `set_last_player`, oublié si le compte est retiré) et **mis à jour automatiquement**, comme à chaque changement de compte (« Tous les comptes » = tous). Un compte mis à jour il y a moins de 5 min est sauté (`AUTO_SYNC_MIN_INTERVAL_MS`, Lichess passe vite en 429) ; pendant une synchro, la suivante attend (`pendingSync`) ; ajouter un compte annule la synchro automatique en cours.
- ⚙ Paramètres : adresses des clés API cliquables (`target="_blank"` → navigateur du système, `OPEN_EXTERNAL_LINKS_IN_BROWSER` de pywebview).
- Navigation (écran de partie seulement) : ← → coup par coup, ↑/Début et ↓/Fin, **F** pour tourner l'échiquier, **Échap** pour revenir à la liste, clic dans la liste des coups ou sur le graphique. Dans une variante : ← → la parcourent (← depuis son début revient dans la partie), Échap ou clic sur un coup de la partie / le graphique = retour à la partie.
- Ne jamais lancer Stockfish, le réseau, le LLM ou la synthèse vocale autrement que via un appel `Api` (thread séparé).
- Lecture automatique : WebKitGTK n'exige pas de geste utilisateur pour `audio.play()` (pywebview ne change pas `media-playback-requires-user-gesture`), donc la lecture peut démarrer après l'`await` du commentaire.
- Pièges vus : `display: flex` en CSS écrase l'attribut `hidden` (règle `[hidden] { display: none !important }`) ; les listes déroulantes natives de WebKitGTK sont illisibles sans `color-scheme: dark` ; ECharts `visualMap` (voir tableau).
- Vérification visuelle : pas de Chrome disponible pour l'instant (extension non connectée) → script qui pilote la vraie fenêtre pywebview (`evaluate_js`, événements clavier/souris simulés) et capture **sa** fenêtre avec `import -window <id>` (`xwininfo -name`). **chessground ignore les événements souris non fiables** (`trustAllEvents: false`) : pour déplacer des pièces, lancer l'appli dans un X imbriqué (`Xephyr :5 -screen 1500x950`, `DISPLAY=:5`) et cliquer avec `xdotool` (vrais clics, sans toucher la souris de l'utilisateur), en ajoutant la position de la fenêtre (`xdotool getwindowgeometry`) ; remplacer `Coach.comment` par un faux (sinon la préparation des commentaires appelle le vrai LLM).

## Conventions

- Identifiants en anglais ; docstrings, commentaires et textes de l'interface en **français**.
- Annotations de type partout ; `ruff` pour le style ; pytest avec `filterwarnings = error`.
- Chaque module du cœur est livré avec ses tests et un petit point d'entrée CLI pour le tester à la main.
- Ne jamais écrire de clé API dans le code, les tests ou les fixtures.
- Avant d'ajouter une dépendance non listée ici, demander à Florian.
- Les paquets `storage/`, `analysis/`, `ui/` ne réexportent rien dans leur `__init__.py` (sinon `python -m paquet.module` affiche un RuntimeWarning).

## Ordre de développement

1. `models.py` + `sources/` + `storage/` (testables en CLI, sans interface) — **fait**
2. `analysis/` (script qui affiche le rapport d'une partie dans le terminal) — **fait**
3. UI minimale : liste des parties + échiquier + navigation + mise à jour depuis les sites — **fait**
4. Deux écrans (accueil / partie) + analyse dans l'UI : arrière-plan, flèches, barre d'évaluation, graphique ECharts, compteurs, prises/occasions manquées, explication — **fait**
5. `coach/` puis `speech/` (lecture à voix haute du commentaire) — **fait**
6. Paramètres restants (chaîne de modèles, pool, compte Chess.com en User-Agent), installation de Stockfish depuis l'UI, finitions

## État actuel

- **Étapes 1 à 5 terminées**, plus l'échiquier d'analyse (libre ou depuis une partie) (5a coach LLM, 5b lecture à voix haute ; ≈ 505 tests, `pytest -m "not engine and not piper"` sans Stockfish ni voix). Testé en réel avec **Pionnier** sur Lichess et Chess.com.
- `sources/` : Lichess (berserk, filtre `perfType`, `since - 1 ms`) et Chess.com (httpx) avec CLI ; `InMemorySource` pour les tests.
- `storage/` : `GameDatabase` (schéma v3 : `games`, `sync_state`, `reports`, `players` ; `get_report_summaries`, `unanalysed_games`, `save_player`) avec CLI `stats|list|export` ; `Synchronizer` avec CLI.
- `analysis/` : installateur Stockfish 19, `StockfishEngine` + pool, `classify` (catégories + prises/occasions manquées), `arrows`, `GameAnalyzer` (profondeur 14, MultiPV 2, parallèle, `analyse_*_detailed` → `GameAnalysis`) avec CLI.
- `config/` : `settings.py` (TOML : `[coach]`, `[speech]`) et `secrets.py` (keyring). `coach/` : prompt + `Coach` (Gemini → Groq) avec CLI. `speech/` : voix Piper épinglées, `speakable`, `Speaker` (Piper / edge-tts avec repli) avec CLI.
- `ui/` : accueil (liste avec précision et fautes, analyse d'arrière-plan avec pause, ⚙ Paramètres) et écran de partie (graphique cliquable, barre, flèches, coups annotés, explication, 💬 Commentaire lu à voix haute). Vérifié en pilotant la vraie fenêtre (captures) avec un faux coach et le vrai Piper (lecture auto, Stop, Réécouter, téléchargement de la voix tom).
- **À faire avec Florian** : il saisit lui-même ses clés (Gemini, Groq) dans ⚙ Paramètres, puis test réel du commentaire, du repli et de la lecture ; il écoute le rendu des voix.
- Pas encore : installation de Stockfish depuis l'UI, paramètres restants.
- Prochaine étape : **6.** paramètres restants (chaîne de modèles, pool, compte Chess.com en User-Agent), installation de Stockfish depuis l'UI, finitions.
