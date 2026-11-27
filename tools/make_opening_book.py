"""Génère `analysis/openings/book.tsv` (livre pré-calculé) depuis les TSV de Lichess.

À relancer après avoir remplacé `a.tsv` … `e.tsv` (et `SOURCE_COMMIT` dans `book.py`).

    python tools/make_opening_book.py
"""

import time

from chess_analyzer.analysis.book import BOOK_FILE, build_entries, read_book, write_book


def main() -> None:
    started = time.perf_counter()
    entries = build_entries()
    write_book(entries)
    named = sum(1 for opening in entries.values() if opening)
    print(
        f"{BOOK_FILE.name} : {len(entries)} positions dont {named} nommées, "
        f"{BOOK_FILE.stat().st_size // 1024} Ko, {time.perf_counter() - started:.1f} s"
    )
    started = time.perf_counter()
    read_book()
    print(f"relecture : {(time.perf_counter() - started) * 1000:.0f} ms")


if __name__ == "__main__":
    main()
