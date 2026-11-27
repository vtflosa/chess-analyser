"""Coups théoriques d'ouverture (« livre »), d'après la base d'ouvertures de Lichess.

Source : `lichess-org/chess-openings` (licence CC0), copiée dans `openings/` (`a.tsv` à
`e.tsv`, commit `SOURCE_COMMIT`) : 3 865 ouvertures nommées (ECO, nom, coups en SAN).
Toutes les positions rencontrées le long de ces lignes forment le livre (≈ 8 000).

Rejouer les 3 865 lignes prend ≈ 2,5 s : le livre est donc pré-calculé dans
`openings/book.tsv` (clé Zobrist de chaque position, ECO et nom si la ligne s'y arrête),
lu en quelques millisecondes. Régénération après mise à jour des sources :

    python tools/make_opening_book.py

Un coup est théorique si **tous** les coups depuis la position de départ standard l'ont
été et si la position obtenue est dans le livre (les transpositions comptent).

Test manuel :

    python -m chess_analyzer.analysis.book "1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. c3"
"""

import argparse
import csv
import functools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.polyglot

OPENINGS_DIR = Path(__file__).parent / "openings"
SOURCE_FILES = tuple(OPENINGS_DIR / f"{letter}.tsv" for letter in "abcde")
BOOK_FILE = OPENINGS_DIR / "book.tsv"
SOURCE_REPO = "lichess-org/chess-openings"
SOURCE_COMMIT = "48a8c0e733facfdc9a3723fe882e51ec28014074"

_START_KEY = chess.polyglot.zobrist_hash(chess.Board())


@dataclass(frozen=True, slots=True)
class Opening:
    """Ouverture nommée : code ECO et nom anglais de Lichess (« Italian Game: Giuoco Piano »)."""

    eco: str
    name: str


class OpeningBook:
    """Positions théoriques (clé Zobrist) et nom de l'ouverture quand une ligne s'y arrête."""

    def __init__(self, entries: dict[int, Opening | None]) -> None:
        self._entries = entries

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, board: chess.Board) -> bool:
        return chess.polyglot.zobrist_hash(board) in self._entries

    def opening(self, board: chess.Board) -> Opening | None:
        """Ouverture nommée exactement à cette position, sinon `None`."""
        return self._entries.get(chess.polyglot.zobrist_hash(board))

    def book_plies(self, start: chess.Board, moves: Sequence[chess.Move]) -> int:
        """Nombre de premiers demi-coups théoriques de la partie (0 hors position standard)."""
        if chess.polyglot.zobrist_hash(start) != _START_KEY:
            return 0
        board = start.copy(stack=False)
        count = 0
        for move in moves:
            board.push(move)
            if board not in self:
                break
            count += 1
        return count

    def opening_at(self, boards: Sequence[chess.Board]) -> Opening | None:
        """Ouverture nommée la plus avancée parmi `boards` (positions successives)."""
        for board in reversed(boards):
            found = self.opening(board)
            if found:
                return found
        return None


def build_entries(paths: Iterable[Path] = SOURCE_FILES) -> dict[int, Opening | None]:
    """Rejoue les lignes des fichiers TSV de Lichess (colonnes `eco`, `name`, `pgn`)."""
    entries: dict[int, Opening | None] = {}
    for path in paths:
        with path.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                board = chess.Board()
                for token in row["pgn"].split():
                    if token[0].isdigit():  # numéros de coup « 1. »
                        continue
                    board.push_san(token)
                    entries.setdefault(chess.polyglot.zobrist_hash(board), None)
                key = chess.polyglot.zobrist_hash(board)
                if entries[key] is None:  # première ligne qui s'arrête ici
                    entries[key] = Opening(row["eco"], row["name"])
    return entries


def write_book(entries: dict[int, Opening | None], path: Path = BOOK_FILE) -> None:
    """Écrit le livre pré-calculé : `clé hexadécimale<TAB>ECO<TAB>nom`, trié par clé."""
    lines = [
        f"{key:016x}\t{o.eco if o else ''}\t{o.name if o else ''}"
        for key, o in sorted(entries.items())
    ]
    path.write_text(
        f"# Généré par tools/make_opening_book.py depuis {SOURCE_REPO}@{SOURCE_COMMIT} (CC0)\n"
        + "\n".join(lines)
        + "\n",
        encoding="utf-8",
    )


def read_book(path: Path = BOOK_FILE) -> OpeningBook:
    """Lit le livre pré-calculé."""
    entries: dict[int, Opening | None] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        key, eco, name = line.split("\t")
        entries[int(key, 16)] = Opening(eco, name) if name else None
    return OpeningBook(entries)


@functools.cache
def load_book() -> OpeningBook:
    """Livre d'ouvertures de l'application (lu une fois par session)."""
    return read_book()


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI : coups théoriques d'une suite de coups en SAN."""
    parser = argparse.ArgumentParser(description="Coups théoriques d'une suite de coups.")
    parser.add_argument("moves", help='coups en SAN, ex. "1. e4 e5 2. Nf3"')
    args = parser.parse_args(argv)
    book = load_book()
    board = chess.Board()
    moves: list[chess.Move] = []
    boards = []
    for token in args.moves.split():
        if token[0].isdigit():
            continue
        moves.append(board.push_san(token))
        boards.append(board.copy(stack=False))
    plies = book.book_plies(chess.Board(), moves)
    print(f"{len(book)} positions dans le livre ; {plies} / {len(moves)} coups théoriques")
    opening = book.opening_at(boards[:plies])
    if opening:
        print(f"Ouverture : {opening.eco} {opening.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
