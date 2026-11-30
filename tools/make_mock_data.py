"""Génère `ui/web/js/mock-data.js` : données factices pour développer l'interface.

Les parties viennent des fixtures de tests (parties publiques réelles) ; elles sont
analysées par le vrai Stockfish, à faible profondeur, puis converties exactement comme
l'application le fait (`game_view`, `analysis_view`, `summary_to_dict`).

    python tools/make_mock_data.py
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import chess

from chess_analyzer.analysis.engine import open_engines
from chess_analyzer.analysis.game_analyzer import GameAnalyzer, read_pgn
from chess_analyzer.models import ReportSummary
from chess_analyzer.sources.chesscom import game_from_json as from_chesscom
from chess_analyzer.sources.lichess import game_from_json as from_lichess
from chess_analyzer.ui.game_view import analysis_view, board_state, game_view, play_line
from chess_analyzer.ui.serialize import meta_to_dict, summary_to_dict

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
OUT = ROOT / "src" / "chess_analyzer" / "ui" / "web" / "js" / "mock-data.js"
DEPTH = 10


def load_games() -> list:
    games = []
    for month in ("11", "10", "09"):
        data = json.loads((FIXTURES / "chesscom" / f"games_2026_{month}.json").read_text())
        games += [from_chesscom(g) for g in data["games"]]
    lines = (FIXTURES / "lichess" / "games.ndjson").read_text().splitlines()
    games += [from_lichess(json.loads(line)) for line in lines]
    games = [g for g in games if g is not None]
    return sorted(games, key=lambda g: g.meta.date, reverse=True)


def main() -> None:
    games = load_games()
    views, analyses, rows, lines = {}, {}, [], {}
    with open_engines(4) as engines:
        analyzer = GameAnalyzer(engines)
        for game in games:
            key = f"{game.meta.site}|{game.meta.game_id}"
            analysis = analyzer.analyse_game_detailed(game, DEPTH)
            chess960 = read_pgn(game.pgn).board().chess960
            views[key] = game_view(game)
            analyses[key] = {"site": str(game.meta.site), "game_id": game.meta.game_id}
            analyses[key] |= analysis_view(analysis, chess960, game.meta)
            # Branches « Expliquer » / « Meilleur » : meilleure suite de chaque position, jouée
            # par Python (sans les cases atteignables : pas de coup à la main hors application).
            for raw, position in zip(analysis.positions, analyses[key]["positions"], strict=True):
                if position["best_pv"]:
                    plies = play_line(raw.fen, position["best_pv"], chess960)
                    lines[f"{raw.fen}|{' '.join(position['best_pv'])}"] = [
                        {k: v for k, v in p.items() if k not in ("dests", "promotions")}
                        for p in plies
                    ]
            report = analysis.report
            summary = ReportSummary(
                report.engine_name, report.depth, report.white, report.black, datetime.now(UTC)
            )
            rows.append(meta_to_dict(game.meta) | {"summary": summary_to_dict(summary, game.meta)})
            print(f"{key} : {len(report.moves)} demi-coups")
    accounts = [
        {"site": "chesscom", "username": "pionnier", "game_count": 6},
        {"site": "lichess", "username": "joueur_h", "game_count": 3},
    ]
    OUT.write_text(
        "// Données FACTICES pour développer l'interface dans un navigateur, hors de l'application.\n"
        "// Générées par tools/make_mock_data.py (vraies analyses Stockfish des fixtures).\n"
        "// Ne pas modifier à la main.\n"
        f"export const ACCOUNTS = {json.dumps(accounts, ensure_ascii=False)};\n"
        f"export const GAMES = {json.dumps(rows, ensure_ascii=False)};\n"
        f"export const VIEWS = {json.dumps(views, ensure_ascii=False)};\n"
        f"export const ANALYSES = {json.dumps(analyses, ensure_ascii=False)};\n"
        f"export const LINES = {json.dumps(lines, ensure_ascii=False)};\n"
        f"export const START = {json.dumps(board_state(chess.Board()))};\n",
        encoding="utf-8",
    )
    print(f"{OUT.relative_to(ROOT)} : {OUT.stat().st_size // 1024} Ko")


if __name__ == "__main__":
    main()
