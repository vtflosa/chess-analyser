"""Dataclasses partagées entre les modules.

Les modules (sources, stockage, analyse, coach, voix, UI) n'échangent que ces objets,
jamais de dict ad hoc. Ce fichier ne dépend d'aucune bibliothèque externe.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


def _require_tz(value: datetime, name: str) -> None:
    """Refuse une date sans fuseau horaire, pour comparer les dates sans ambiguïté."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} doit porter un fuseau horaire (ex. datetime.UTC)")


class Site(StrEnum):
    """Site d'origine d'une partie."""

    LICHESS = "lichess"
    CHESSCOM = "chesscom"

    @property
    def label(self) -> str:
        """Nom affiché : « Lichess », « Chess.com »."""
        return "Lichess" if self is Site.LICHESS else "Chess.com"


class Result(StrEnum):
    """Résultat d'une partie, au format de la balise PGN `Result`."""

    WHITE_WIN = "1-0"
    BLACK_WIN = "0-1"
    DRAW = "1/2-1/2"
    UNKNOWN = "*"


@dataclass(frozen=True, slots=True)
class GameMeta:
    """Métadonnées d'une partie, sans les coups.

    `game_id` est l'identifiant propre au site : il n'est unique qu'associé à `site`
    (voir `key`). `date` est le début de la partie et doit porter un fuseau horaire,
    afin de pouvoir comparer sans ambiguïté avec les dates de synchronisation.
    `time_control` suit le format PGN `TimeControl` (ex. `"600+5"` : 600 s + 5 s par coup).
    """

    game_id: str
    site: Site
    date: datetime
    white: str
    black: str
    white_elo: int | None
    black_elo: int | None
    time_control: str
    result: Result
    eco: str | None = None
    opening: str | None = None

    def __post_init__(self) -> None:
        if not self.game_id:
            raise ValueError("game_id ne doit pas être vide")
        _require_tz(self.date, "date")

    @property
    def key(self) -> tuple[Site, str]:
        """Clé unique de la partie, tous sites confondus."""
        return (self.site, self.game_id)

    def color_of(self, username: str) -> str | None:
        """Renvoie `"white"`, `"black"` ou `None` selon le camp joué par `username`.

        La comparaison ignore la casse, comme les pseudos Lichess et Chess.com.
        """
        name = username.casefold()
        if self.white.casefold() == name:
            return "white"
        if self.black.casefold() == name:
            return "black"
        return None


@dataclass(frozen=True, slots=True)
class Game:
    """Une partie complète : métadonnées + PGN brut tel que fourni par le site."""

    meta: GameMeta
    pgn: str

    def __post_init__(self) -> None:
        if not self.pgn.strip():
            raise ValueError("pgn ne doit pas être vide")


@dataclass(frozen=True, slots=True)
class SyncState:
    """État de synchronisation d'un compte sur un site.

    `last_game_date` est la date de début de la partie la plus récente stockée
    (`None` si aucune) ; `synced_at` est la date de la dernière synchronisation réussie.
    """

    site: Site
    username: str
    last_game_date: datetime | None
    synced_at: datetime

    def __post_init__(self) -> None:
        if not self.username:
            raise ValueError("username ne doit pas être vide")
        if self.last_game_date is not None:
            _require_tz(self.last_game_date, "last_game_date")
        _require_tz(self.synced_at, "synced_at")


@dataclass(frozen=True, slots=True)
class Player:
    """Un joueur (une personne) et ses comptes : Lichess, Chess.com, ou les deux.

    Les deux pseudos peuvent être différents. `player_id` est attribué par la base.
    """

    player_id: int
    lichess: str | None = None
    chesscom: str | None = None

    def __post_init__(self) -> None:
        if not self.lichess and not self.chesscom:
            raise ValueError("un joueur doit avoir au moins un pseudo (Lichess ou Chess.com)")

    def username(self, site: Site) -> str | None:
        """Pseudo du joueur sur `site`, ou `None` s'il n'y a pas de compte."""
        return self.lichess if site is Site.LICHESS else self.chesscom

    @property
    def accounts(self) -> list[tuple[Site, str]]:
        """Comptes du joueur, `(site, pseudo)`, Lichess d'abord."""
        return [(site, name) for site in Site if (name := self.username(site))]


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Bilan (ou progression) de la synchronisation d'un compte.

    `fetched` : parties reçues du site ; `added` : parties nouvelles dans la base.
    `completed` vaut `True` une fois la synchronisation terminée avec succès ;
    `error` contient le message d'erreur si elle a échoué.
    """

    site: Site
    username: str
    fetched: int = 0
    added: int = 0
    completed: bool = False
    error: str | None = None


@dataclass(frozen=True, slots=True)
class Score:
    """Évaluation du moteur, toujours du **point de vue des blancs**.

    Un seul champ est renseigné : `cp` (centipions, positif = avantage blanc) ou
    `mate` (nombre de coups avant le mat, positif = les blancs matent). `mate` n'est
    jamais nul : une position déjà matée n'a pas de score (voir `PositionAnalysis`).
    """

    cp: int | None = None
    mate: int | None = None

    def __post_init__(self) -> None:
        if (self.cp is None) == (self.mate is None):
            raise ValueError("Score : renseigner soit cp, soit mate")
        if self.mate == 0:
            raise ValueError("Score : mate ne peut pas valoir 0")

    def to_text(self) -> str:
        """Texte court : `+0.35`, `-1.20`, `#3` (les blancs matent), `#-2` (les noirs matent)."""
        if self.mate is not None:
            return f"#{self.mate}"
        assert self.cp is not None
        return f"{self.cp / 100:+.2f}"


@dataclass(frozen=True, slots=True)
class EngineLine:
    """Une ligne proposée par le moteur (MultiPV).

    `rank` vaut 1 pour la meilleure ligne ; `pv` est la variante en notation UCI.
    """

    rank: int
    score: Score
    pv: tuple[str, ...]
    depth: int

    def __post_init__(self) -> None:
        if not self.pv:
            raise ValueError("EngineLine : la variante pv ne doit pas être vide")


@dataclass(frozen=True, slots=True)
class PositionAnalysis:
    """Analyse d'une position par le moteur.

    `lines` va de la meilleure à la moins bonne ligne. Elle est vide si la partie
    est terminée dans cette position (mat, pat…) : il n'y a alors rien à analyser.
    `engine_name` (ex. « Stockfish 19 ») permet d'invalider un cache si le moteur change.
    """

    fen: str
    depth: int
    engine_name: str
    lines: tuple[EngineLine, ...]

    @property
    def best_move(self) -> str | None:
        """Meilleur coup en UCI, ou `None` si la partie est terminée."""
        return self.lines[0].pv[0] if self.lines else None

    @property
    def score(self) -> Score | None:
        """Score de la meilleure ligne, ou `None` si la partie est terminée."""
        return self.lines[0].score if self.lines else None


class MoveCategory(StrEnum):
    """Catégorie d'un coup, dans l'ordre du bilan de Chess.com (de la meilleure à la pire).

    Noms de Chess.com (choix de Florian) : `GREAT` = « Excellent » (!), `EXCELLENT` =
    « Très bien » (pouce). Les seuils des fautes sont ceux de Chess.com, les catégories
    positives des heuristiques maison (voir `analysis/classify.py`). `BOOK` : coup de la
    théorie d'ouverture (livre de Lichess, voir `analysis/book.py`). `MISS` (« Manqué ») :
    une faute qui laisse passer une prise ou la punition d'une faute adverse ; sa gravité
    (imprécision, erreur ou gaffe) est gardée dans `MoveEval.fault`.
    """

    BRILLIANT = "brilliant"
    GREAT = "great"
    BEST = "best"
    EXCELLENT = "excellent"
    GOOD = "good"
    BOOK = "book"
    FORCED = "forced"
    INACCURACY = "inaccuracy"
    MISTAKE = "mistake"
    MISS = "miss"
    BLUNDER = "blunder"

    @property
    def label(self) -> str:
        """Libellé français pour l'interface (noms de Chess.com)."""
        return _CATEGORY_LABELS[self]

    @property
    def symbol(self) -> str:
        """Annotation courte façon PGN (`!!`, `!`, `?!`…, `✗` pour « Manqué »), vide si aucune."""
        return _CATEGORY_SYMBOLS.get(self, "")

    @property
    def phrase(self) -> str:
        """Fin de phrase du titre façon Chess.com : « e5 » + « est une gaffe »."""
        return _CATEGORY_PHRASES[self]


_CATEGORY_LABELS = {
    MoveCategory.BRILLIANT: "Brillant",
    MoveCategory.GREAT: "Excellent",
    MoveCategory.BEST: "Meilleur",
    MoveCategory.EXCELLENT: "Très bien",
    MoveCategory.GOOD: "Bon",
    MoveCategory.BOOK: "Théorique",
    MoveCategory.FORCED: "Forcé",
    MoveCategory.INACCURACY: "Imprécision",
    MoveCategory.MISTAKE: "Erreur",
    MoveCategory.MISS: "Manqué",
    MoveCategory.BLUNDER: "Gaffe",
}

_CATEGORY_SYMBOLS = {
    MoveCategory.BRILLIANT: "!!",
    MoveCategory.GREAT: "!",
    MoveCategory.INACCURACY: "?!",
    MoveCategory.MISTAKE: "?",
    MoveCategory.MISS: "✗",  # pas de signe PGN : celui de l'icône de Chess.com
    MoveCategory.BLUNDER: "??",
}

_CATEGORY_PHRASES = {
    MoveCategory.BRILLIANT: "est un coup brillant",
    MoveCategory.GREAT: "est un excellent coup",
    MoveCategory.BEST: "est le mieux",
    MoveCategory.EXCELLENT: "est très bien",
    MoveCategory.GOOD: "est bon",
    MoveCategory.BOOK: "est un coup théorique",
    MoveCategory.FORCED: "est le seul coup",
    MoveCategory.INACCURACY: "est une imprécision",
    MoveCategory.MISTAKE: "est une erreur",
    MoveCategory.MISS: "est un coup manqué",
    MoveCategory.BLUNDER: "est une gaffe",
}

# Fautes : ce que « Manqué » peut remplacer (sa gravité, `MoveEval.fault`).
FAULT_CATEGORIES = frozenset({MoveCategory.INACCURACY, MoveCategory.MISTAKE, MoveCategory.BLUNDER})


class GamePhase(StrEnum):
    """Phase de jeu d'une position (voir `analysis/phases.py`)."""

    OPENING = "opening"
    MIDDLEGAME = "middlegame"
    ENDGAME = "endgame"

    @property
    def label(self) -> str:
        """Libellé français : « Ouverture », « Milieu de partie », « Finale »."""
        return {
            GamePhase.OPENING: "Ouverture",
            GamePhase.MIDDLEGAME: "Milieu de partie",
            GamePhase.ENDGAME: "Finale",
        }[self]


class CoachArrowColor(StrEnum):
    """Couleur d'une flèche de l'entraîneur (sens des couleurs de Chess.com).

    `REPLY` (réponse adverse après une faute) est dessinée en rouge si la faute est celle du
    joueur qui regarde (la menace qui le punit), en bleu si c'est celle de son adversaire (sa
    chance) : le choix revient à l'affichage, qui connaît le joueur.
    """

    ORANGE = "orange"  # l'idée du coup : les coups suivants qu'il permet au même camp
    GREEN = "green"  # après une faute : le coup qu'il fallait jouer
    REPLY = "reply"  # après une faute : la meilleure réponse de l'adversaire
    RED = "red"  # réponse à une faute du joueur (affichage)
    BLUE = "blue"  # réponse à une faute de l'adversaire (affichage)


@dataclass(frozen=True, slots=True)
class CoachArrow:
    """Flèche de l'entraîneur à dessiner sur la position après le coup (cases `a1`…`h8`)."""

    orig: str
    dest: str
    color: CoachArrowColor


class IdeaKind(StrEnum):
    """Idée reconnue dans un coup (`coach/ideas.py`), par ordre de priorité d'affichage."""

    MATE = "mate"
    PREVENTED_MATE = "prevented_mate"  # d'après le moteur
    TURNING_POINT = "turning_point"  # d'après le moteur
    MISSED_WIN = "missed_win"  # d'après le moteur
    RECAPTURE = "recapture"
    CAPTURE = "capture"
    EXCHANGE = "exchange"
    WEAK_PAWNS = "weak_pawns"
    PASSED_CREATED = "passed_created"
    PROMOTION = "promotion"
    CHECK_ESCAPE = "check_escape"
    FORK = "fork"
    MATE_THREAT = "mate_threat"
    DISCOVERED = "discovered"
    PIN = "pin"
    THREAT = "threat"
    FOLLOW_UP = "follow_up"
    DEFENCE = "defence"
    SAFETY = "safety"
    PASSED_PAWN = "passed_pawn"
    OUTPOST = "outpost"
    OPEN_FILE = "open_file"
    CASTLE = "castle"
    FREED_PIECE = "freed_piece"
    CASTLING_READY = "castling_ready"
    DEVELOPMENT = "development"
    CENTER_PAWN = "center_pawn"
    BETTER_SQUARE = "better_square"
    CHECK = "check"


@dataclass(frozen=True, slots=True)
class MoveIdea:
    """Ce qu'un coup permet ou fait, dit en français et montré par des flèches orange.

    `text_self` : la phrase quand le coup est celui du joueur à qui l'on parle (« Ce coup
    permet à ton fou d'entrer en jeu. ») ; `text_opponent` : quand c'est celui de son adversaire
    (« … à son fou … ») ; `infinitive` : la même idée à l'infinitif, sans possessif, pour
    composer « Ton meilleur coup était de préparer le développement d'un fou. » ; `arrows` :
    flèches orange, toujours depuis une pièce du camp qui a joué.
    """

    kind: IdeaKind
    text_self: str
    text_opponent: str
    infinitive: str
    arrows: tuple[CoachArrow, ...] = ()


class MissKind(StrEnum):
    """Pourquoi un coup est « Manqué » (`MoveCategory.MISS`) : le détail affiché.

    - `CAPTURE` : le meilleur coup prenait du matériel (au moins une pièce de plus que
      ce qu'on perd) et le joueur ne l'a pas fait ;
    - `OPPORTUNITY` : après une erreur ou une gaffe de l'adversaire, le joueur ne l'a pas
      punie (façon « Miss » de Chess.com).
    """

    CAPTURE = "missed_capture"
    OPPORTUNITY = "missed_opportunity"

    @property
    def label(self) -> str:
        """Libellé français pour l'interface."""
        return "Prise manquée" if self is MissKind.CAPTURE else "Occasion manquée"


@dataclass(frozen=True, slots=True)
class MoveEval:
    """Évaluation d'un demi-coup joué.

    `ply` est le rang du coup dans la partie, à partir de 1 (premier coup joué, même si la
    partie part d'une position donnée par une FEN). Les évaluations sont du point de vue
    des blancs (`Score`) ; `eval_after` vaut `None` si la partie est finie après le coup.
    `win_before` / `win_after` (0 à 100, formule de Lichess) et `accuracy` sont du point
    de vue du joueur qui joue le coup. `best_move` et `pv` (UCI) viennent de l'analyse de
    la position avant le coup.

    `ep_before` / `ep_after` : chances de gain **selon l'Elo** du joueur (0 à 100), qui
    décident de la catégorie ; `None` si elles n'ont pas été calculées (mêmes que les win %).
    `fault` : gravité d'un coup « Manqué » (imprécision, erreur ou gaffe), `None` sinon ;
    `missed` : pourquoi il est manqué (prise ou occasion).
    """

    ply: int
    san: str
    uci: str
    fen_before: str
    eval_before: Score
    eval_after: Score | None
    best_move: str
    pv: tuple[str, ...]
    win_before: float
    win_after: float
    accuracy: float
    category: MoveCategory
    missed: MissKind | None = None
    fault: MoveCategory | None = None
    ep_before: float | None = None
    ep_after: float | None = None

    @property
    def severity(self) -> MoveCategory:
        """Gravité du coup : la faute sous un « Manqué », sinon la catégorie."""
        return self.fault if self.category is MoveCategory.MISS and self.fault else self.category

    @property
    def is_white(self) -> bool:
        """`True` si le coup est joué par les blancs."""
        return self.fen_before.split()[1] == "w"

    @property
    def move_number(self) -> int:
        """Numéro du coup tel qu'affiché (1. e4 e5 → 1 pour les deux demi-coups), lu dans la
        FEN : juste aussi pour une partie qui part d'une position donnée."""
        return int(self.fen_before.split()[5])

    @property
    def win_loss(self) -> float:
        """Perte de chances de gain due au coup (0 si le coup ne perd rien)."""
        return max(0.0, self.win_before - self.win_after)

    @property
    def expected_before(self) -> float:
        """Chances de gain selon l'Elo avant le coup (win % de Lichess à défaut)."""
        return self.win_before if self.ep_before is None else self.ep_before

    @property
    def expected_after(self) -> float:
        """Chances de gain selon l'Elo après le coup (win % de Lichess à défaut)."""
        return self.win_after if self.ep_after is None else self.ep_after


@dataclass(frozen=True, slots=True)
class SideReport:
    """Bilan d'un camp : précision de la partie, perte moyenne en centipions, compteurs.

    `accuracy` et `acpl` valent `None` si le camp n'a joué aucun coup.
    """

    accuracy: float | None
    acpl: int | None
    counts: Mapping[MoveCategory, int] = field(default_factory=dict)
    missed: Mapping[MissKind, int] = field(default_factory=dict)

    def count(self, category: MoveCategory) -> int:
        """Nombre de coups de la catégorie (0 si aucun)."""
        return self.counts.get(category, 0)

    def count_missed(self, kind: MissKind) -> int:
        """Nombre d'occasions manquées de ce type (0 si aucune)."""
        return self.missed.get(kind, 0)


@dataclass(frozen=True, slots=True)
class GameReport:
    """Rapport d'analyse d'une partie : tous les coups et le bilan de chaque camp."""

    moves: tuple[MoveEval, ...]
    white: SideReport
    black: SideReport
    engine_name: str
    depth: int


@dataclass(frozen=True, slots=True)
class MoveArrow:
    """Flèche à dessiner sur l'échiquier pour un coup proposé par le moteur.

    `rank` vaut 1 pour le meilleur coup. `width` et `opacity` vont de 0 à 1 : l'UI les
    convertit en épaisseur réelle et en transparence.
    """

    uci: str
    rank: int
    width: float
    opacity: float

    def __post_init__(self) -> None:
        if not (0 < self.width <= 1 and 0 < self.opacity <= 1):
            raise ValueError("MoveArrow : width et opacity doivent être dans ]0, 1]")


@dataclass(frozen=True, slots=True)
class GameAnalysis:
    """Analyse complète d'une partie : le rapport et l'analyse de chaque position.

    `positions[i]` est la position avant le demi-coup i + 1 (`positions[0]` = départ,
    `positions[-1]` = position finale) : de quoi dessiner les flèches à chaque coup.
    """

    report: GameReport
    positions: tuple[PositionAnalysis, ...]


@dataclass(frozen=True, slots=True)
class ReportSummary:
    """Résumé d'une analyse, gardé en base : bilan de chaque camp, sans les coups.

    Les coups ne sont pas stockés : la partie est réanalysée à l'ouverture.
    """

    engine_name: str
    depth: int
    white: SideReport
    black: SideReport
    analysed_at: datetime

    def __post_init__(self) -> None:
        _require_tz(self.analysed_at, "analysed_at")


class CoachStyle(StrEnum):
    """Style du commentaire du coach (paramètre de configuration)."""

    COACH = "coach"
    SHORT = "short"
    DETAILED = "detailed"

    @property
    def label(self) -> str:
        """Libellé français pour l'interface."""
        return {
            CoachStyle.COACH: "Coach qui tutoie, 3 à 4 phrases",
            CoachStyle.SHORT: "Neutre et très court, 1 à 2 phrases",
            CoachStyle.DETAILED: "Détaillé et pédagogique, 6 à 8 phrases",
        }[self]


@dataclass(frozen=True, slots=True)
class CoachModel:
    """Un maillon de la chaîne de modèles : fournisseur (clé API) et nom litellm."""

    provider: str
    model: str


@dataclass(frozen=True, slots=True)
class CoachRequest:
    """Faits du moteur envoyés au LLM pour commenter un coup.

    Aucun pseudo n'y figure : seuls les Elo sont transmis au fournisseur.
    """

    move_number: int
    is_white: bool
    san: str
    category: str
    missed: str | None
    best_move: str
    best_line: str
    reply_line: str
    eval_before: str
    eval_after: str
    win_before: float
    win_after: float
    player_elo: int | None
    opponent_elo: int | None
    phase: str
    fen: str
    style: CoachStyle = CoachStyle.COACH
    # Coup joué par l'adversaire du joueur à qui le coach parle (« ton adversaire… »).
    by_opponent: bool = False
    # Les coups en clair (pièce, cases, pièce prise), pour que le LLM ne devine pas quelle
    # pièce est sur une case : « le fou noir va de c8 en e6 et prend la tour blanche ».
    played_text: str = ""
    best_text: str = ""
    reply_text: str = ""
    # Les premiers coups de la meilleure suite et de la meilleure réponse, en clair : c'est là
    # que se voit le « pourquoi » (« puis le cavalier noir va de f6 en d5 » : il s'échappe).
    best_line_text: str = ""
    reply_line_text: str = ""
    # Faits tactiques calculés (`coach/tactics.py`) : pièces menacées par un coup, pièces
    # laissées en prise après le coup joué, bilan des prises d'une suite. Vides si rien.
    played_threats: str = ""
    hanging_after: str = ""
    best_threats: str = ""
    best_material: str = ""
    reply_threats: str = ""
    reply_material: str = ""
    # Matériel sur l'échiquier avant le coup (« les blancs ont 2 points de plus », « égal ») et
    # remarque d'occasion manquée en clair, calculée d'après la meilleure suite.
    material_before: str = ""
    missed_note: str = ""
    # Phrase du coup affichée au joueur (`coach/ideas.py`) : l'idée reconnue par le programme.
    idea: str = ""


@dataclass(frozen=True, slots=True)
class CoachResponse:
    """Commentaire renvoyé par le LLM, avec le modèle qui l'a produit.

    `failures` : fournisseurs essayés avant, en échec, et pourquoi
    (« Gemini (Google) : service indisponible »).
    """

    text: str
    provider: str
    model: str
    duration_s: float
    failures: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelCheck:
    """Test d'un modèle de la chaîne du coach (petit appel « Réponds juste : OK »).

    `kind` : `None` si le modèle répond, sinon la cause (`auth`, `rate_limit`, `billing`,
    `unavailable`, `timeout`…, ou `no_key`) ; `reason` la dit en français ; `detail` est le
    message du fournisseur (tronqué, sans la clé).
    """

    provider: str
    model: str
    ok: bool
    kind: str | None
    reason: str
    detail: str = ""
    duration_s: float = 0.0


class SpeechEngine(StrEnum):
    """Moteur de synthèse vocale."""

    PIPER = "piper"
    EDGE = "edge"

    @property
    def label(self) -> str:
        """Libellé français pour l'interface."""
        return {
            SpeechEngine.PIPER: "Piper (local, hors ligne)",
            SpeechEngine.EDGE: "edge-tts (en ligne, Microsoft)",
        }[self]


@dataclass(frozen=True, slots=True)
class SpeechAudio:
    """Audio synthétisé, en mémoire (WAV pour Piper, MP3 pour edge-tts).

    `note` explique un repli éventuel (« Voix en ligne indisponible (…) : voix locale utilisée »).
    """

    data: bytes = field(repr=False)
    mime_type: str
    engine: SpeechEngine
    voice: str
    note: str | None = None
