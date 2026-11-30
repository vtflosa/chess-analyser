"""Ajuste les constantes du classement de la partie (`analysis/game_rating.py`).

Chess.com ne publie pas sa formule du « Classement de la partie ». Florian relève, pour une
dizaine de ses parties Chess.com, le classement affiché dans le bilan (blancs et noirs) dans
un CSV ; `id` est le numéro à la fin de l'adresse de la partie
(`https://www.chess.com/game/live/100000000007`) :

    id,blancs,noirs
    100000000007,1350,1150

L'outil analyse ces parties (pool de moteurs, profondeur 14, comme l'application), puis
ajuste par moindres carrés `ELO_PER_POINT` et `EXPECTED_BASE` (et `EXPECTED_PER_ELO` avec
`--per-elo`, si les Elo des parties sont assez variés) dans :

    classement = Elo + n / (n + 25) × ELO_PER_POINT × (précision − attendue)
    attendue = EXPECTED_BASE + EXPECTED_PER_ELO × Elo

La relation est linéaire en (c, c × a, c × b) : régression directe, sans recherche. Les
parties doivent être dans la base (synchronisées) de l'ordinateur où l'outil tourne.

Usage :

    python tools/calibrate_game_rating.py TEMP/classements-chesscom.csv [--per-elo]
"""

import argparse
import csv
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from chess_analyzer.analysis import game_rating as gr

if TYPE_CHECKING:
    from chess_analyzer.models import Game
    from chess_analyzer.storage.database import GameDatabase


@dataclass(frozen=True, slots=True)
class Observation:
    """Un camp d'une partie : précision, Elo, nombre de coups et classement de Chess.com."""

    accuracy: float
    elo: int
    moves: int
    rating: int


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Résout un petit système linéaire (élimination de Gauss avec pivot partiel)."""
    n = len(vector)
    rows = [row[:] + [value] for row, value in zip(matrix, vector, strict=True)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        if abs(rows[pivot][col]) < 1e-12:
            raise ValueError("Données insuffisantes : système singulier")
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(n):
            if r != col:
                factor = rows[r][col] / rows[col][col]
                rows[r] = [a - factor * b for a, b in zip(rows[r], rows[col], strict=True)]
    return [rows[i][n] / rows[i][i] for i in range(n)]


def fit_constants(observations: Sequence[Observation], per_elo: bool = False) -> dict[str, float]:
    """Constantes qui minimisent l'écart quadratique (avant arrondi à 50) au classement.

    Renvoie `ELO_PER_POINT`, `EXPECTED_BASE` et `EXPECTED_PER_ELO` (ajusté seulement avec
    `per_elo`, sinon celui du module).
    """
    if len(observations) < (3 if per_elo else 2):
        raise ValueError("Pas assez de parties pour ajuster les constantes")
    b = gr.EXPECTED_PER_ELO
    features: list[list[float]] = []
    targets: list[float] = []
    for o in observations:
        w = o.moves / (o.moves + gr.SHORT_GAME_MOVES)
        if per_elo:
            features.append([w * o.accuracy, -w, -w * o.elo])
        else:
            features.append([w * (o.accuracy - b * o.elo), -w])
        targets.append(o.rating - o.elo)
    k = len(features[0])
    normal = [[sum(f[i] * f[j] for f in features) for j in range(k)] for i in range(k)]
    rhs = [sum(f[i] * t for f, t in zip(features, targets, strict=True)) for i in range(k)]
    solution = _solve(normal, rhs)
    c = solution[0]
    if c <= 0:
        raise ValueError("Ajustement incohérent (Elo par point négatif) : données à vérifier")
    return {
        "ELO_PER_POINT": c,
        "EXPECTED_BASE": solution[1] / c,
        "EXPECTED_PER_ELO": solution[2] / c if per_elo else b,
    }


def predict(o: Observation, constants: dict[str, float]) -> float:
    """Classement (non arrondi) avec les constantes données."""
    w = o.moves / (o.moves + gr.SHORT_GAME_MOVES)
    expected = constants["EXPECTED_BASE"] + constants["EXPECTED_PER_ELO"] * o.elo
    return o.elo + w * constants["ELO_PER_POINT"] * (o.accuracy - expected)


def rms(observations: Sequence[Observation], constants: dict[str, float]) -> float:
    """Écart quadratique moyen (Elo) entre prédiction et classement de Chess.com."""
    total = sum((predict(o, constants) - o.rating) ** 2 for o in observations)
    return (total / len(observations)) ** 0.5


def read_csv(path: Path) -> list[tuple[str, int, int]]:
    """Lignes `id,blancs,noirs` (en-tête et lignes commençant par # ignorés)."""
    rows = []
    with path.open(encoding="utf-8") as f:
        for row in csv.reader(line for line in f if not line.lstrip().startswith("#")):
            if len(row) < 3 or not row[1].strip().isdigit():
                continue
            rows.append((row[0].strip(), int(row[1]), int(row[2])))
    return rows


def find_game(db: "GameDatabase", game_id: str) -> "Game | None":
    """La partie d'après son identifiant en base, ou le numéro de son adresse Chess.com
    (balise PGN `Link`, la base gardant l'identifiant `uuid` de la PubAPI)."""
    from chess_analyzer.models import Site

    for site in Site:
        if (game := db.get_game(site, game_id)) is not None:
            return game
    for meta in db.list_games(site=Site.CHESSCOM):
        game = db.get_game(meta.site, meta.game_id)
        if game is not None and f'/{game_id}"]' in game.pgn:
            return game
    return None


def observe(rows: Sequence[tuple[str, int, int]], db_path: Path) -> list[Observation]:
    """Analyse les parties du CSV (Stockfish) : précision et coups de chaque camp."""
    from chess_analyzer.analysis.engine import open_engines
    from chess_analyzer.analysis.game_analyzer import GameAnalyzer
    from chess_analyzer.storage.database import GameDatabase

    observations = []
    with GameDatabase(db_path) as db, open_engines() as engines:
        analyzer = GameAnalyzer(engines)
        for game_id, white_rating, black_rating in rows:
            game = find_game(db, game_id)
            if game is None:
                print(f"Partie absente de la base (à synchroniser) : {game_id}", file=sys.stderr)
                continue
            report = analyzer.analyse_game(game)
            for side, elo, rating in (
                (report.white, game.meta.white_elo, white_rating),
                (report.black, game.meta.black_elo, black_rating),
            ):
                moves = sum(side.counts.values())
                if side.accuracy is None or elo is None or moves == 0:
                    continue
                observations.append(Observation(side.accuracy, elo, moves, rating))
                print(
                    f"{game_id} : précision {side.accuracy:.1f}, Elo {elo}, {moves} coups, "
                    f"Chess.com {rating}, nous {gr.game_rating(side.accuracy, elo, moves)}",
                    file=sys.stderr,
                )
    return observations


def main(argv: list[str] | None = None) -> int:
    from chess_analyzer.storage.database import default_db_path

    parser = argparse.ArgumentParser(description="Ajuste le classement de la partie.")
    parser.add_argument("csv", type=Path, help="fichier id,blancs,noirs")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="base des parties")
    parser.add_argument("--per-elo", action="store_true", help="ajuste aussi EXPECTED_PER_ELO")
    args = parser.parse_args(argv)

    observations = observe(read_csv(args.csv), args.db)
    current = {
        "ELO_PER_POINT": gr.ELO_PER_POINT,
        "EXPECTED_BASE": gr.EXPECTED_BASE,
        "EXPECTED_PER_ELO": gr.EXPECTED_PER_ELO,
    }
    try:
        fitted = fit_constants(observations, args.per_elo)
    except ValueError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(f"{len(observations)} camps. Écart actuel : {rms(observations, current):.0f} Elo")
    print(f"Écart ajusté : {rms(observations, fitted):.0f} Elo")
    print("À recopier dans analysis/game_rating.py :")
    for name, value in fitted.items():
        print(f"{name} = {value:.4g}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
