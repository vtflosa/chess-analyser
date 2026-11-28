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
    """Catégorie d'un coup, de la meilleure à la pire.

    Les catégories négatives suivent Lichess ; `BRILLIANT`, `GREAT`, `BEST`,
    `EXCELLENT`, `GOOD` et `FORCED` reprennent les notions de Chess.com
    (heuristiques maison, voir `analysis/classify.py`). `BOOK` : coup de la théorie
    d'ouverture (livre de Lichess, voir `analysis/book.py`).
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
    BLUNDER = "blunder"

    @property
    def label(self) -> str:
        """Libellé français pour l'interface."""
        return _CATEGORY_LABELS[self]

    @property
    def symbol(self) -> str:
        """Annotation courte façon PGN (`!!`, `!`, `?!`…), vide si aucune."""
        return _CATEGORY_SYMBOLS.get(self, "")


_CATEGORY_LABELS = {
    MoveCategory.BRILLIANT: "Brillant",
    MoveCategory.GREAT: "Très bon coup",
    MoveCategory.BEST: "Meilleur coup",
    MoveCategory.EXCELLENT: "Excellent",
    MoveCategory.GOOD: "Bon",
    MoveCategory.BOOK: "Coup théorique",
    MoveCategory.FORCED: "Forcé",
    MoveCategory.INACCURACY: "Imprécision",
    MoveCategory.MISTAKE: "Erreur",
    MoveCategory.BLUNDER: "Gaffe",
}

_CATEGORY_SYMBOLS = {
    MoveCategory.BRILLIANT: "!!",
    MoveCategory.GREAT: "!",
    MoveCategory.INACCURACY: "?!",
    MoveCategory.MISTAKE: "?",
    MoveCategory.BLUNDER: "??",
}


class MissKind(StrEnum):
    """Occasion manquée, marquée **en plus** de la catégorie du coup.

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

    `ply` commence à 1 (premier coup des blancs). Les évaluations sont du point de vue
    des blancs (`Score`) ; `eval_after` vaut `None` si la partie est finie après le coup.
    `win_before` / `win_after` (0 à 100) et `accuracy` sont du point de vue du joueur
    qui joue le coup. `best_move` et `pv` (UCI) viennent de l'analyse de la position
    avant le coup.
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

    @property
    def is_white(self) -> bool:
        """`True` si le coup est joué par les blancs."""
        return self.fen_before.split()[1] == "w"

    @property
    def move_number(self) -> int:
        """Numéro du coup tel qu'affiché (1. e4 e5 → 1 pour les deux demi-coups)."""
        return (self.ply + 1) // 2

    @property
    def win_loss(self) -> float:
        """Perte de chances de gain due au coup (0 si le coup ne perd rien)."""
        return max(0.0, self.win_before - self.win_after)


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
            CoachStyle.COACH: "Coach qui tutoie, 3 à 5 phrases",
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
    # Faits tactiques calculés (`coach/tactics.py`) : pièces menacées par un coup, pièces
    # laissées en prise après le coup joué, bilan des prises d'une suite. Vides si rien.
    played_threats: str = ""
    hanging_after: str = ""
    best_threats: str = ""
    best_material: str = ""
    reply_threats: str = ""
    reply_material: str = ""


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
