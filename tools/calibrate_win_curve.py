"""Pente de la courbe des chances de gain selon l'Elo, d'après les résultats des parties.

Chess.com classe les coups d'après les « points attendus » du joueur, selon son Elo : un
débutant rend souvent l'avantage, donc une même évaluation lui rapporte moins. Sa courbe
n'est pas publiée ; cet outil mesure celle des résultats réels, sur les parties de la base
locale :

1. chaque position des parties (Elo et résultat connus) est analysée à profondeur 12 par le
   pool de moteurs (≈ 5 min pour 230 parties) ;
2. on garde l'Elo du joueur au trait, l'évaluation de son point de vue (bornée à ±1000 cp,
   un mat compte ±1000, comme `classify.score_to_cp`) et son résultat final (1, ½ ou 0) ;
3. par tranche de 200 Elo (au moins `MIN_GAMES` parties), on ajuste la pente `k` de
   `100 / (1 + exp(-k × cp))` au maximum de vraisemblance (résultats ½ compris) ;
4. la table est affichée, ancrée à 2300 sur la pente de Lichess.

Ce n'est plus la table de `classify.WIN_SLOPES` : celle-ci est calée sur les bilans de
Chess.com (06/12/2026), dont les catégories demandent une pente ≈ 1,5 fois plus raide que
celle des résultats (300 → 0,002008 ici, 0,003012 dans `classify.py`). Elle sert de
référence : si elle change beaucoup, recaler aussi `WIN_SLOPES`.

Limite : les données de Florian couvrent surtout 400–600 (Chess.com) et 1000–1200 (Lichess),
et chaque site a sa propre échelle d'Elo ; entre les deux et au-delà, la table interpole.
La base est celle de l'ordinateur où l'outil tourne (hors du dossier partagé par MEGA).

Usage :

    python tools/calibrate_win_curve.py [--db FICHIER] [--depth 12] [--save positions.csv]
    python tools/calibrate_win_curve.py --load positions.csv   # recalcule sans Stockfish
"""

import argparse
import csv
import math
import queue
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import chess

from chess_analyzer.analysis.classify import (
    LICHESS_SLOPE,
    LICHESS_SLOPE_ELO,
    score_to_cp,
)
from chess_analyzer.analysis.game_analyzer import read_pgn
from chess_analyzer.models import Result

BIN_WIDTH = 200
MIN_GAMES = 30
DEPTH = 12
# Plage de recherche de la pente (Lichess : 0,00368).
MIN_SLOPE = 1e-5
MAX_SLOPE = 0.02


@dataclass(frozen=True, slots=True)
class Sample:
    """Une position : Elo du joueur au trait, son évaluation (cp bornés) et son résultat."""

    game: str
    site: str
    elo: int
    cp: int
    result: float


def fit_slope(samples: Sequence[tuple[int, float]]) -> float:
    """Pente `k` qui maximise la vraisemblance de `100 / (1 + exp(-k × cp))`.

    `samples` : (cp du point de vue du joueur, résultat 0 / 0,5 / 1). La log-vraisemblance
    est concave en `k` : méthode de Newton, bornée à [`MIN_SLOPE`, `MAX_SLOPE`].
    """
    k = LICHESS_SLOPE
    for _ in range(50):
        gradient = hessian = 0.0
        for cp, result in samples:
            p = 1 / (1 + math.exp(-k * cp))
            gradient += (result - p) * cp
            hessian -= p * (1 - p) * cp * cp
        if hessian == 0:
            break
        step = gradient / hessian
        k = min(MAX_SLOPE, max(MIN_SLOPE, k - step))
        if abs(step) < 1e-9:
            break
    return k


def log_loss(samples: Sequence[tuple[int, float]], k: float) -> float:
    """Perte logarithmique moyenne (plus petite = meilleure) de la pente `k`."""
    total = 0.0
    for cp, result in samples:
        p = min(1 - 1e-12, max(1e-12, 1 / (1 + math.exp(-k * cp))))
        total -= result * math.log(p) + (1 - result) * math.log(1 - p)
    return total / max(1, len(samples))


@dataclass(frozen=True, slots=True)
class BinFit:
    """Résultat d'une tranche d'Elo."""

    low: int
    games: int
    positions: int
    slope: float
    loss: float
    lichess_loss: float

    @property
    def center(self) -> int:
        return self.low + BIN_WIDTH // 2


def fit_bins(samples: Iterable[Sample], min_games: int = MIN_GAMES) -> list[BinFit]:
    """Une pente par tranche de `BIN_WIDTH` Elo ayant au moins `min_games` parties."""
    by_bin: dict[int, list[Sample]] = defaultdict(list)
    for sample in samples:
        by_bin[sample.elo // BIN_WIDTH * BIN_WIDTH].append(sample)
    fits = []
    for low in sorted(by_bin):
        items = by_bin[low]
        games = len({(s.game, s.elo) for s in items})
        if games < min_games:
            continue
        pairs = [(s.cp, s.result) for s in items]
        slope = fit_slope(pairs)
        fits.append(
            BinFit(
                low,
                games,
                len(pairs),
                slope,
                log_loss(pairs, slope),
                log_loss(pairs, LICHESS_SLOPE),
            )
        )
    return fits


def slopes_table(fits: Sequence[BinFit]) -> list[tuple[int, float]]:
    """Table `WIN_SLOPES` : centre de chaque tranche, puis l'ancre de Lichess à 2300.

    Les pentes sont rendues croissantes avec l'Elo (moyenne des voisins qui se croisent) et
    plafonnées à celle de Lichess : un joueur plus fort convertit mieux son avantage.
    """
    points = [(f.center, f.slope, f.positions) for f in fits if f.center < LICHESS_SLOPE_ELO]
    # Régression isotone (pool adjacent violators), pondérée par le nombre de positions.
    blocks: list[list[float]] = []  # [somme k × n, n, premier indice, dernier indice]
    for i, (_, slope, n) in enumerate(points):
        blocks.append([slope * n, n, i, i])
        while len(blocks) >= 2 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            total, weight, first, _ = blocks.pop(-2)
            blocks[-1] = [blocks[-1][0] + total, blocks[-1][1] + weight, first, blocks[-1][3]]
    table: list[tuple[int, float]] = []
    for total, weight, first, last in blocks:
        for i in range(int(first), int(last) + 1):
            table.append((points[i][0], min(LICHESS_SLOPE, total / weight)))
    table.append((LICHESS_SLOPE_ELO, LICHESS_SLOPE))
    return table


# --- Collecte des positions (Stockfish) ------------------------------------------------


def _game_result(result: Result, color: chess.Color) -> float | None:
    if result is Result.DRAW:
        return 0.5
    if result is Result.UNKNOWN:
        return None
    return 1.0 if (result is Result.WHITE_WIN) == (color == chess.WHITE) else 0.0


def collect(db_path: Path, depth: int, engines: int | None) -> list[Sample]:
    """Analyse les positions des parties de la base (Elo et résultat connus)."""
    from chess_analyzer.analysis.engine import open_engines
    from chess_analyzer.storage.database import GameDatabase

    jobs: list[tuple[str, str, int, chess.Color, float, str]] = []
    with GameDatabase(db_path) as db:
        for meta in db.list_games():
            if meta.white_elo is None or meta.black_elo is None:
                continue
            game = db.get_game(meta.site, meta.game_id)
            if game is None:
                continue
            try:
                parsed = read_pgn(game.pgn)
            except ValueError:
                continue
            board = parsed.board()
            positions = [board.copy(stack=False)]
            for move in parsed.mainline_moves():
                board.push(move)
                positions.append(board.copy(stack=False))
            for position in positions:
                if position.is_game_over(claim_draw=False):
                    continue
                color = position.turn
                result = _game_result(meta.result, color)
                if result is None:
                    continue
                elo = meta.white_elo if color == chess.WHITE else meta.black_elo
                key = f"{meta.site}/{meta.game_id}"
                jobs.append((key, str(meta.site), elo, color, result, position.fen()))

    print(f"{len(jobs)} positions à analyser (profondeur {depth})…", file=sys.stderr)
    start = time.monotonic()
    samples: list[Sample] = []
    lock = threading.Lock()
    with open_engines(engines) as pool:
        free: queue.Queue = queue.Queue()
        for engine in pool:
            free.put(engine)

        def task(job: tuple[str, str, int, chess.Color, float, str]) -> None:
            key, site, elo, color, result, fen = job
            engine = free.get()
            try:
                analysis = engine.analyse(fen, depth=depth, multipv=1)
            finally:
                free.put(engine)
            if analysis.score is None:
                return
            sample = Sample(key, site, elo, score_to_cp(analysis.score, color), result)
            with lock:
                samples.append(sample)
                done = len(samples)
            if done % 500 == 0:
                print(f"\r  {done}/{len(jobs)}", end="", file=sys.stderr, flush=True)

        with ThreadPoolExecutor(max_workers=len(pool)) as executor:
            list(executor.map(task, jobs))
    print(f"\r  {len(samples)} positions en {time.monotonic() - start:.0f} s", file=sys.stderr)
    return samples


def save(samples: Iterable[Sample], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["game", "site", "elo", "cp", "result"])
        for s in samples:
            writer.writerow([s.game, s.site, s.elo, s.cp, s.result])


def load(path: Path) -> list[Sample]:
    with path.open(encoding="utf-8") as f:
        return [
            Sample(row["game"], row["site"], int(row["elo"]), int(row["cp"]), float(row["result"]))
            for row in csv.DictReader(f)
        ]


def report(samples: Sequence[Sample], min_games: int) -> str:
    lines = []
    for site in sorted({s.site for s in samples}):
        own = [s for s in samples if s.site == site]
        elos = sorted({s.elo for s in own})
        lines.append(f"{site} : {len(own)} positions, Elo {elos[0]} à {elos[-1]}")
    lines.append("")
    lines.append("Tranche   parties  positions  pente k    perte (k)  perte (Lichess)")
    fits = fit_bins(samples, min_games)
    for f in fits:
        lines.append(
            f"{f.low:>4}-{f.low + BIN_WIDTH - 1:<4} {f.games:>7} {f.positions:>10}  "
            f"{f.slope:.6f}  {f.loss:.4f}     {f.lichess_loss:.4f}"
        )
    lines.append("")
    lines.append("Pentes d'après les résultats (classify.WIN_SLOPES : ≈ 1,5 fois plus raide) :")
    lines.append("WIN_SLOPES: tuple[tuple[int, float], ...] = (")
    for elo, slope in slopes_table(fits):
        anchor = "  # Lichess" if elo == LICHESS_SLOPE_ELO else ""
        lines.append(f"    ({elo}, {slope:.6f}),{anchor}")
    lines.append(")")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from chess_analyzer.storage.database import default_db_path

    parser = argparse.ArgumentParser(description="Cale la pente des chances de gain selon l'Elo.")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="base des parties")
    parser.add_argument("--depth", type=int, default=DEPTH, help=f"profondeur ({DEPTH})")
    parser.add_argument("--engines", type=int, help="moteurs en parallèle")
    parser.add_argument("--min-games", type=int, default=MIN_GAMES, help="parties par tranche")
    parser.add_argument("--save", type=Path, help="enregistre les positions analysées (CSV)")
    parser.add_argument("--load", type=Path, help="relit les positions d'un CSV (sans Stockfish)")
    args = parser.parse_args(argv)

    samples = load(args.load) if args.load else collect(args.db, args.depth, args.engines)
    if args.save:
        save(samples, args.save)
    if not samples:
        print("Aucune position : synchronise des parties avec Elo d'abord.", file=sys.stderr)
        return 1
    print(report(samples, args.min_games))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
