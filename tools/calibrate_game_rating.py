"""Ajuste les constantes du classement de la partie (`analysis/game_rating.py`).

Chess.com ne publie pas sa formule du « Classement de la partie ». Florian relève, pour une
dizaine de ses parties Chess.com, le classement affiché dans le bilan (blancs à gauche, noirs
à droite) dans un CSV ; `id` est le numéro à la fin de l'adresse de la partie
(`https://www.chess.com/game/live/100000000007`) :

    id,blancs,noirs
    100000000007,1350,1150

L'outil analyse ces parties (pool de moteurs, profondeur 14, comme l'application), puis
ajuste `SCALE` et `REFERENCE_ACPL` de

    classement = SCALE × ln(REFERENCE_ACPL / ACPL), au plus Elo + CAP_ABOVE_ELO

en minimisant l'écart quadratique ; un classement de 100 est le plancher de Chess.com (on
ne compte une erreur que si l'on prédit plus). Il affiche l'écart avant / après et une
validation croisée (chaque camp prédit par un ajustement fait sans lui). Les parties doivent
être dans la base (synchronisées) de l'ordinateur où l'outil tourne.

Usage :

    python tools/calibrate_game_rating.py TEMP/classements-chesscom.csv [--cap 750]
"""

import argparse
import csv
import math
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
    """Un camp d'une partie : ACPL, Elo et classement de Chess.com."""

    acpl: float
    elo: int
    rating: int


def predict(o: Observation, constants: dict[str, float], cap: float | None) -> float:
    """Classement (plancher et plafond compris, non arrondi) avec les constantes données."""
    raw = constants["SCALE"] * math.log(constants["REFERENCE_ACPL"] / max(o.acpl, gr.MIN_ACPL))
    if cap is not None:
        raw = min(raw, o.elo + cap)
    return max(gr.MIN_RATING, raw)


def error(o: Observation, predicted: float) -> float:
    """Écart à Chess.com ; à son plancher (100), seulement si l'on prédit nettement plus."""
    if o.rating <= gr.MIN_RATING:
        return max(0.0, predicted - (gr.MIN_RATING + gr.ROUNDING / 2))
    return predicted - o.rating


def _sse(observations: Sequence[Observation], a: float, b: float, cap: float | None) -> float:
    constants = {"SCALE": b, "REFERENCE_ACPL": math.exp(a / b)}
    return sum(error(o, predict(o, constants, cap)) ** 2 for o in observations)


def fit_constants(
    observations: Sequence[Observation], cap: float | None = gr.CAP_ABOVE_ELO
) -> dict[str, float]:
    """`SCALE` et `REFERENCE_ACPL` qui minimisent l'écart quadratique.

    Recherche sur une grille de `SCALE × ln(REFERENCE_ACPL)` (a) et `SCALE` (b), resserrée
    autour du meilleur point : le plancher et le plafond empêchent une régression directe.
    """
    if len(observations) < 3:
        raise ValueError("Pas assez de parties pour ajuster les constantes")
    a_step, b_step = 250.0, 50.0
    candidates = [(a_step * i, b_step * j) for i in range(61) for j in range(2, 61)]
    a, b = min(candidates, key=lambda c: _sse(observations, c[0], c[1], cap))
    for _ in range(6):
        a_step, b_step = a_step / 4, b_step / 4
        grid = [(a + a_step * i, b + b_step * j) for i in range(-6, 7) for j in range(-6, 7)]
        a, b = min((c for c in grid if c[1] > 0), key=lambda c: _sse(observations, *c, cap))
    return {"SCALE": b, "REFERENCE_ACPL": math.exp(a / b)}


def summary(
    observations: Sequence[Observation], constants: dict[str, float], cap: float | None
) -> str:
    """Écart quadratique, écart moyen et part des camps à ±250 Elo de Chess.com."""
    errors = [error(o, predict(o, constants, cap)) for o in observations]
    return _describe(errors)


def cross_validation(observations: Sequence[Observation], cap: float | None) -> str:
    """Comme `summary`, chaque camp étant prédit par un ajustement fait sans lui."""
    errors = []
    for i, o in enumerate(observations):
        constants = fit_constants([*observations[:i], *observations[i + 1 :]], cap)
        errors.append(error(o, predict(o, constants, cap)))
    return _describe(errors)


def _describe(errors: Sequence[float]) -> str:
    rms = math.sqrt(sum(e * e for e in errors) / len(errors))
    mean = sum(abs(e) for e in errors) / len(errors)
    close = sum(abs(e) <= 250 for e in errors)
    return f"écart quadratique {rms:.0f}, moyen {mean:.0f}, à ±250 : {close}/{len(errors)}"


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
    """Analyse les parties du CSV (Stockfish) : ACPL de chaque camp."""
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
                if side.acpl is None or elo is None:
                    continue
                observations.append(Observation(side.acpl, elo, rating))
                print(
                    f"{game_id} : ACPL {side.acpl}, Elo {elo}, Chess.com {rating}, "
                    f"nous {gr.game_rating(side.acpl, elo)}",
                    file=sys.stderr,
                )
    return observations


def main(argv: list[str] | None = None) -> int:
    from chess_analyzer.storage.database import default_db_path

    parser = argparse.ArgumentParser(description="Ajuste le classement de la partie.")
    parser.add_argument("csv", type=Path, help="fichier id,blancs,noirs")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="base des parties")
    parser.add_argument(
        "--cap", type=float, default=gr.CAP_ABOVE_ELO, help="plafond au-dessus de l'Elo (0 : aucun)"
    )
    args = parser.parse_args(argv)
    cap = args.cap or None

    observations = observe(read_csv(args.csv), args.db)
    current = {"SCALE": gr.SCALE, "REFERENCE_ACPL": gr.REFERENCE_ACPL}
    try:
        fitted = fit_constants(observations, cap)
    except ValueError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(f"{len(observations)} camps.")
    print(f"Constantes actuelles : {summary(observations, current, cap)}")
    print(f"Constantes ajustées : {summary(observations, fitted, cap)}")
    print(f"Validation croisée : {cross_validation(observations, cap)}")
    print("À recopier dans analysis/game_rating.py :")
    for name, value in fitted.items():
        print(f"{name} = {value:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
