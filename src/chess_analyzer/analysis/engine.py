"""Pilotage de Stockfish via `chess.engine` (python-chess).

Recherche du moteur, dans l'ordre :

1. chemin indiqué dans les paramètres (`configured`) ;
2. variable d'environnement `STOCKFISH_PATH` ;
3. version épinglée installée par l'application (`stockfish_install`) ;
4. `stockfish` dans le `PATH` (paquet système, ex. `apt install stockfish`) ;
5. `/usr/games/stockfish` (emplacement du paquet Debian/Ubuntu).

Une instance de `StockfishEngine` ne doit être utilisée que par un seul thread :
l'UI en ouvrira une par worker.

Test manuel :

    python -m chess_analyzer.analysis.engine [FEN] [--depth 18] [--multipv 3]
"""

import argparse
import os
import shutil
import sys
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Self

import chess
import chess.engine

from chess_analyzer.analysis.stockfish_install import installed_stockfish
from chess_analyzer.models import EngineLine, PositionAnalysis, Score

DEBIAN_STOCKFISH = Path("/usr/games/stockfish")

DEFAULT_MULTIPV = 2  # deux flèches : meilleur coup et suivant
DEFAULT_DEPTH = 18
DEFAULT_HASH_MB = 256


# Stockfish tourne en priorité basse (`nice`, comme une tâche de fond). Il occupe tous les
# cœurs sauf un : à priorité égale, l'interface (Python, WebKit) attendait le processeur.
# Mesuré le 06/12/2026 (12 cœurs, analyse en direct sur 11) : un appel du JavaScript à Python
# prenait jusqu'à 4,6 s au lieu de quelques millisecondes, et la voix d'un coup prêt partait
# en 1,0 s (médiane, jusqu'à 5,4 s) ; en priorité basse, 0,6 s (au plus 1,0 s), délai de
# 300 ms compris. Stockfish ne perd que le temps que l'interface et les autres programmes
# utilisent vraiment.
ENGINE_NICENESS = 10


def engine_command(path: Path | str) -> list[str]:
    """Commande qui lance Stockfish en priorité basse (`nice`), ou telle quelle sans `nice`.

    Tous les threads du moteur héritent de la priorité, même ceux créés plus tard (`Threads`
    changé par l'analyse en direct).
    """
    nice = shutil.which("nice")
    return [nice, "-n", str(ENGINE_NICENESS), str(path)] if nice else [str(path)]


def default_threads() -> int:
    """Nombre de threads par défaut : tous les cœurs sauf un, pour garder l'UI fluide.

    Utile pour analyser une position limitée en temps. À profondeur fixe, plus de
    threads ralentit au contraire (voir `game_analyzer.QUICK_THREADS`).
    """
    return max(1, (os.cpu_count() or 2) - 1)


class EngineError(Exception):
    """Le moteur a planté, refusé une commande ou n'a pas pu démarrer."""


class EngineNotFoundError(EngineError):
    """Aucun exécutable Stockfish n'a été trouvé."""

    def __init__(self) -> None:
        super().__init__(
            "Stockfish introuvable. L'installer avec : "
            "python -m chess_analyzer.analysis.stockfish_install "
            "(ou indiquer son chemin dans les paramètres ou dans STOCKFISH_PATH)."
        )


def find_stockfish(configured: Path | str | None = None) -> Path | None:
    """Renvoie le premier exécutable Stockfish trouvé (voir l'ordre en tête du module)."""
    candidates: list[Path | None] = [
        Path(configured).expanduser() if configured else None,
        Path(os.environ["STOCKFISH_PATH"]).expanduser()
        if os.environ.get("STOCKFISH_PATH")
        else None,
        installed_stockfish(),
    ]
    on_path = shutil.which("stockfish")
    candidates += [Path(on_path) if on_path else None, DEBIAN_STOCKFISH]
    for path in candidates:
        if path is not None and path.is_file() and os.access(path, os.X_OK):
            return path
    return None


class StockfishEngine:
    """Processus Stockfish, analysé position par position."""

    def __init__(
        self,
        path: Path | str,
        threads: int | None = None,
        hash_mb: int = DEFAULT_HASH_MB,
    ) -> None:
        """Démarre Stockfish et le configure (`Threads`, `Hash` en Mo)."""
        try:
            self._engine = chess.engine.SimpleEngine.popen_uci(engine_command(path))
        except (OSError, chess.engine.EngineError) as exc:
            raise EngineError(f"Impossible de démarrer Stockfish ({path}) : {exc}") from exc
        try:
            self._engine.configure({"Threads": threads or default_threads(), "Hash": hash_mb})
        except (chess.engine.EngineError, TimeoutError) as exc:
            self.close()
            raise EngineError(f"Configuration de Stockfish refusée : {exc}") from exc
        self.path = Path(path)

    @property
    def name(self) -> str:
        """Nom annoncé par le moteur, ex. « Stockfish 19 »."""
        return str(self._engine.id.get("name", "moteur inconnu"))

    def close(self) -> None:
        """Arrête le processus du moteur."""
        try:
            self._engine.quit()
        except (chess.engine.EngineError, TimeoutError):
            self._engine.close()  # déjà arrêté, ou ne répond plus : processus fermé

    def configure(self, options: Mapping[str, Any]) -> None:
        """Change des options UCI (`Threads`, `Hash`…) entre deux recherches."""
        try:
            self._engine.configure(dict(options))
        except (chess.engine.EngineError, TimeoutError) as exc:
            raise EngineError(f"Configuration de Stockfish refusée : {exc}") from exc

    def analysis(
        self, board: chess.Board, limit: chess.engine.Limit, multipv: int = DEFAULT_MULTIPV
    ) -> chess.engine.SimpleAnalysisResult:
        """Recherche en flux (analyse en direct) : itérer donne les infos au fil des
        profondeurs, `stop()` (depuis n'importe quel thread) l'arrête."""
        try:
            return self._engine.analysis(board, limit, multipv=multipv)
        except (chess.engine.EngineError, TimeoutError) as exc:
            raise EngineError(f"Erreur de Stockfish : {exc}") from exc

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def analyse(
        self,
        fen: str,
        depth: int | None = None,
        time_s: float | None = None,
        multipv: int = DEFAULT_MULTIPV,
        chess960: bool = False,
    ) -> PositionAnalysis:
        """Analyse la position `fen` et renvoie les `multipv` meilleures lignes.

        Limite : `depth` et/ou `time_s` ; sans l'un ni l'autre, profondeur
        `DEFAULT_DEPTH`. Un FEN invalide lève `ValueError`. Si la partie est finie
        dans cette position, `lines` est vide et le moteur n'est pas sollicité.
        `chess960` : roques du Chess960 (sans lui, leurs positions de départ sont refusées et
        les roques sont donnés dans la notation des échecs classiques).
        """
        try:
            board = chess.Board(fen, chess960=chess960)
        except ValueError as exc:
            raise ValueError(f"FEN invalide : {fen} ({exc})") from exc
        if not board.is_valid():
            raise ValueError(f"Position illégale : {fen}")
        if board.is_game_over(claim_draw=False):
            return PositionAnalysis(fen=fen, depth=0, engine_name=self.name, lines=())

        if depth is None and time_s is None:
            depth = DEFAULT_DEPTH
        limit = chess.engine.Limit(depth=depth, time=time_s)
        multipv = max(1, min(multipv, board.legal_moves.count()))
        try:
            infos = self._engine.analyse(board, limit, multipv=multipv)
        except chess.engine.EngineTerminatedError as exc:
            raise EngineError(f"Stockfish s'est arrêté pendant l'analyse : {exc}") from exc
        except (chess.engine.EngineError, TimeoutError) as exc:
            raise EngineError(f"Erreur de Stockfish sur {fen} : {exc}") from exc

        lines = tuple(line for rank, info in enumerate(infos, 1) if (line := to_line(rank, info)))
        reached = max((line.depth for line in lines), default=0)
        return PositionAnalysis(fen=fen, depth=reached, engine_name=self.name, lines=lines)


def to_line(rank: int, info: Mapping[str, Any]) -> EngineLine | None:
    """Convertit une ligne `InfoDict` de python-chess ; `None` si elle est incomplète.

    Sert aussi à l'analyse en direct (`analysis/live.py`), ligne par ligne.
    """
    pov = info.get("score")
    pv = info.get("pv")
    if pov is None or not pv:
        return None
    white = pov.white()
    mate = white.mate()
    if mate == 0:
        return None  # « mat déjà donné » : impossible ici, la partie finie n'est pas analysée
    score = Score(mate=mate) if mate is not None else Score(cp=white.score())
    return EngineLine(
        rank=info.get("multipv", rank),
        score=score,
        pv=tuple(move.uci() for move in pv),
        depth=int(info.get("depth", 0)),
    )


def open_engine(configured: Path | str | None = None, **options: Any) -> StockfishEngine:
    """Trouve Stockfish (voir `find_stockfish`) et le démarre."""
    path = find_stockfish(configured)
    if path is None:
        raise EngineNotFoundError
    return StockfishEngine(path, **options)


# Taille de la table de hachage de chaque moteur d'un pool (Mo). Mesuré : 16 Mo est
# plus rapide que 64 Mo à profondeur 14, et chaque processus occupe ≈ 170 Mo (NNUE compris).
POOL_HASH_MB = 16
# Nombre maximal de moteurs d'un pool par défaut (voir `default_pool_size`).
MAX_POOL_SIZE = 6


def default_pool_size() -> int:
    """Nombre de moteurs à 1 thread pour analyser une partie : un par cœur, moins un.

    Plafonné à `MAX_POOL_SIZE` pour limiter la mémoire (chaque processus charge son
    propre réseau NNUE, ≈ 170 Mo). Mesuré sur i7-6700 (4 cœurs, 8 threads), partie de
    72 demi-coups à profondeur 14 : 1 moteur 11,4 s, 4 moteurs 3,9 s, 6 moteurs 3,2 s
    (≈ 1 Go). Les moteurs démarrent en parallèle ; l'UI ferme le pool quand il ne sert plus.
    """
    return max(1, min(MAX_POOL_SIZE, (os.cpu_count() or 2) - 1))


class EnginePool:
    """Plusieurs moteurs Stockfish à 1 thread, pour analyser des positions en parallèle.

    S'utilise avec `with` : le bloc reçoit la liste des moteurs, tous arrêtés à la sortie.
    """

    def __init__(self, engines: list[StockfishEngine]) -> None:
        self.engines = engines

    def close(self) -> None:
        """Arrête tous les moteurs."""
        for engine in self.engines:
            engine.close()

    def __enter__(self) -> list[StockfishEngine]:
        return self.engines

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def open_engines(
    count: int | None = None,
    configured: Path | str | None = None,
    threads: int = 1,
    hash_mb: int = POOL_HASH_MB,
) -> EnginePool:
    """Démarre `count` moteurs (par défaut `default_pool_size()`).

    Si l'un ne démarre pas, ceux déjà lancés sont arrêtés et l'erreur est propagée.
    """
    path = find_stockfish(configured)
    if path is None:
        raise EngineNotFoundError
    size = count or default_pool_size()
    # En parallèle : chaque démarrage attend surtout son propre processus (≈ 0,35 s chacun).
    with ThreadPoolExecutor(max_workers=size, thread_name_prefix="stockfish") as executor:
        futures = [
            executor.submit(StockfishEngine, path, threads=threads, hash_mb=hash_mb)
            for _ in range(size)
        ]
    engines: list[StockfishEngine] = []
    error: BaseException | None = None
    for future in futures:
        if (exc := future.exception()) is None:
            engines.append(future.result())
        else:
            error = error or exc
    if error is not None:
        for engine in engines:
            engine.close()
        raise error
    return EnginePool(engines)


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : affiche les meilleures lignes d'une position."""
    parser = argparse.ArgumentParser(description="Analyse une position avec Stockfish.")
    parser.add_argument("fen", nargs="?", default=chess.STARTING_FEN, help="position (FEN)")
    parser.add_argument("--depth", type=int, default=DEFAULT_DEPTH, help="profondeur (18)")
    parser.add_argument("--multipv", type=int, default=DEFAULT_MULTIPV, help="lignes (2)")
    parser.add_argument("--engine", help="chemin de Stockfish")
    args = parser.parse_args(argv)

    try:
        with open_engine(args.engine) as engine:
            analysis = engine.analyse(args.fen, depth=args.depth, multipv=args.multipv)
            print(f"{engine.name} ({engine.path}), profondeur {analysis.depth}")
    except (EngineError, ValueError) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1

    board = chess.Board(args.fen)
    if not analysis.lines:
        print(f"Partie terminée : {board.result(claim_draw=False)}")
    for line in analysis.lines:
        moves = [chess.Move.from_uci(uci) for uci in line.pv[:8]]
        print(f"{line.rank}. {line.score.to_text():>7}  {board.variation_san(moves)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
