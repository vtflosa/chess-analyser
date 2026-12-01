"""Tests de la source Lichess, avec l'API simulée par `responses`.

`fixtures/lichess/games.ndjson` contient une partie réelle (Partie01, récupérée par
l'export d'une partie) et des parties construites à la main pour les cas particuliers :
nulle contre l'IA avec évaluations, correspondance contre un anonyme, partie annulée,
variante crazyhouse.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import requests
import responses

from chess_analyzer.models import Result, Site
from chess_analyzer.sources import GameSource, RateLimitError, SourceError, UserNotFoundError
from chess_analyzer.sources.lichess import TIMEOUT_S, LichessSource, game_from_json, main

FIXTURE = Path(__file__).parent / "fixtures" / "lichess" / "games.ndjson"
URL = "https://lichess.org/api/games/user/joueur_h"


@pytest.fixture
def ndjson() -> str:
    """Contenu brut de la fixture NDJSON."""
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture
def games_json(ndjson: str) -> dict[str, dict[str, object]]:
    """Parties de la fixture, indexées par identifiant."""
    games = (json.loads(line) for line in ndjson.splitlines())
    return {g["id"]: g for g in games}


@pytest.fixture
def api() -> responses.RequestsMock:
    """API Lichess simulée ; toute requête non prévue fait échouer le test."""
    with responses.RequestsMock() as mock:
        yield mock


def add_export(api: responses.RequestsMock, body: str, status: int = 200) -> None:
    api.add(responses.GET, URL, body=body, status=status, content_type="application/x-ndjson")


# --- Conversion JSON -> Game ------------------------------------------------------------


def test_real_game_is_converted(games_json: dict[str, dict[str, object]]) -> None:
    """La partie réelle donne les bonnes métadonnées."""
    game = game_from_json(games_json["Partie01"])
    assert game is not None
    meta = game.meta
    assert meta.key == (Site.LICHESS, "Partie01")
    assert meta.date == datetime(2026, 11, 17, 23, 5, 31, 49000, tzinfo=UTC)
    assert (meta.white, meta.white_elo) == ("joueur_h", 3173)
    assert (meta.black, meta.black_elo) == ("joueur_d", 2932)
    assert meta.time_control == "30+0"
    assert meta.result is Result.BLACK_WIN
    assert meta.eco == "A45"
    assert meta.opening == "Indian Defense: Gibbins-Weidenhagen Gambit"
    assert game.pgn.startswith('[Event "rated bullet game"]')


def test_draw_against_ai_keeps_evals(games_json: dict[str, dict[str, object]]) -> None:
    """Nulle contre l'IA : nom de l'IA, Elo absent, évaluations conservées dans le PGN."""
    game = game_from_json(games_json["aiDraw01"])
    assert game is not None
    assert game.meta.black == "Stockfish niveau 5"
    assert game.meta.black_elo is None
    assert game.meta.result is Result.DRAW
    assert game.meta.time_control == "600+5"
    assert "[%eval 0.18]" in game.pgn


def test_correspondence_against_anonymous(games_json: dict[str, dict[str, object]]) -> None:
    """Correspondance : cadence `-`, adversaire anonyme, pas d'ouverture."""
    game = game_from_json(games_json["corr0001"])
    assert game is not None
    assert game.meta.white == "Anonyme"
    assert game.meta.time_control == "-"
    assert game.meta.result is Result.WHITE_WIN
    assert game.meta.eco is None
    assert game.meta.opening is None


@pytest.mark.parametrize("game_id", ["abort001", "zh000001"])
def test_skipped_games(games_json: dict[str, dict[str, object]], game_id: str) -> None:
    """Les parties annulées et les variantes non gérées sont ignorées."""
    assert game_from_json(games_json[game_id]) is None


def test_unknown_finish_gives_unknown_result(games_json: dict[str, dict[str, object]]) -> None:
    """Une fin de partie inconnue sans vainqueur ne compte pas comme nulle."""
    data = dict(games_json["aiDraw01"], status="unknownFinish")
    game = game_from_json(data)
    assert game is not None
    assert game.meta.result is Result.UNKNOWN


def test_created_at_already_converted_by_berserk(
    games_json: dict[str, dict[str, object]],
) -> None:
    """`createdAt` est accepté en millisecondes comme en `datetime` (conversion berserk)."""
    when = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    game = game_from_json(dict(games_json["aiDraw01"], createdAt=when))
    assert game is not None
    assert game.meta.date == when


def test_missing_pgn_raises(games_json: dict[str, dict[str, object]]) -> None:
    """Une partie sans PGN est une réponse invalide."""
    data = dict(games_json["aiDraw01"])
    del data["pgn"]
    with pytest.raises(SourceError, match="pgn"):
        game_from_json(data)


# --- LichessSource avec l'API simulée ---------------------------------------------------


def test_source_satisfies_protocol() -> None:
    """`LichessSource` respecte l'interface `GameSource`."""
    source = LichessSource()
    assert isinstance(source, GameSource)
    assert source.site is Site.LICHESS


def test_fetch_games(api: responses.RequestsMock, ndjson: str) -> None:
    """Les parties exploitables sont renvoyées, les autres ignorées."""
    add_export(api, ndjson)
    games = list(LichessSource().fetch_games("joueur_h"))
    assert [g.meta.game_id for g in games] == ["Partie01", "aiDraw01", "corr0001"]


def test_incomplete_game_is_skipped(api: responses.RequestsMock, ndjson: str) -> None:
    """Une partie incomplète est sautée : les autres arrivent quand même."""
    broken = json.dumps({"id": "cassee1", "variant": "standard", "status": "mate"})
    add_export(api, broken + "\n" + ndjson)
    games = list(LichessSource().fetch_games("joueur_h"))
    assert [g.meta.game_id for g in games] == ["Partie01", "aiDraw01", "corr0001"]


def test_request_parameters(api: responses.RequestsMock, ndjson: str) -> None:
    """La requête demande le JSON avec PGN, ouverture, évaluations et `since` en ms."""
    add_export(api, ndjson)
    since = datetime(2026, 11, 1, tzinfo=UTC)
    list(LichessSource().fetch_games("joueur_h", since=since))

    request = api.calls[0].request
    params = {k: v[0].lower() for k, v in parse_qs(urlparse(request.url).query).items()}
    # since - 1 ms : Lichess exclut la borne quand perfType est donné.
    assert params["since"] == str(int(since.timestamp() * 1000) - 1)
    # berserk envoie les booléens sous la forme « True », que Lichess accepte.
    assert params["pgnInJson"] == "true"
    assert params["opening"] == "true"
    assert params["evals"] == "true"
    # Les variantes ne sont pas demandées à Lichess ; le Chess960 l'est.
    perfs = params["perfType"].split(",")  # valeurs mises en minuscules
    assert "chess960" in perfs and "blitz" in perfs
    assert not {"antichess", "atomic", "crazyhouse"} & set(perfs)
    assert "ndjson" in request.headers["Accept"]


def test_request_is_sent_at_call_time(api: responses.RequestsMock, ndjson: str) -> None:
    """La requête part dès l'appel, avant d'itérer sur le résultat."""
    add_export(api, ndjson)
    LichessSource().fetch_games("joueur_h")
    assert len(api.calls) == 1


def test_empty_export(api: responses.RequestsMock) -> None:
    """Un joueur sans parties donne un itérateur vide."""
    add_export(api, "")
    assert list(LichessSource().fetch_games("joueur_h")) == []


def test_unknown_user(api: responses.RequestsMock) -> None:
    """HTTP 404 → `UserNotFoundError`, levée dès l'appel."""
    add_export(api, '{"error":"Not found"}', status=404)
    with pytest.raises(UserNotFoundError) as excinfo:
        LichessSource().fetch_games("joueur_h")
    assert excinfo.value.username == "joueur_h"


def test_rate_limited(api: responses.RequestsMock) -> None:
    """HTTP 429 → `RateLimitError` avec la pause conseillée par Lichess."""
    add_export(api, "", status=429)
    with pytest.raises(RateLimitError) as excinfo:
        LichessSource().fetch_games("joueur_h")
    assert excinfo.value.retry_after == 60


def test_server_error(api: responses.RequestsMock) -> None:
    """Autre erreur HTTP → `SourceError`."""
    add_export(api, "", status=503)
    with pytest.raises(SourceError, match="503"):
        LichessSource().fetch_games("joueur_h")


def test_network_error(api: responses.RequestsMock) -> None:
    """Erreur réseau → `SourceError`."""
    api.add(responses.GET, URL, body=requests.ConnectionError("pas de réseau"))
    with pytest.raises(SourceError, match="injoignable"):
        LichessSource().fetch_games("joueur_h")


def test_late_correspondence_games(api: responses.RequestsMock, ndjson: str) -> None:
    """Lichess filtre sur le début des parties : celles par correspondance commencées avant
    `since` (peut-être finies depuis) sont redemandées à part."""
    lines = {json.loads(line)["id"]: line for line in ndjson.splitlines()}
    api.add(responses.GET, URL, body=lines["Partie01"], content_type="application/x-ndjson")
    api.add(responses.GET, URL, body=lines["corr0001"], content_type="application/x-ndjson")
    since = datetime(2026, 11, 10, tzinfo=UTC)
    games = list(LichessSource().fetch_games("joueur_h", since=since))
    assert [g.meta.game_id for g in games] == ["Partie01", "corr0001"]
    params = parse_qs(urlparse(api.calls[1].request.url).query)
    assert params["perfType"] == ["correspondence"]
    assert int(params["until"][0]) == int(since.timestamp() * 1000)
    assert int(params["since"][0]) < int(since.timestamp() * 1000)


def test_late_correspondence_failure_is_not_fatal(api: responses.RequestsMock, ndjson: str) -> None:
    """Cette 2e demande refusée (429) n'empêche pas la mise à jour."""
    api.add(responses.GET, URL, body=ndjson, content_type="application/x-ndjson")
    api.add(responses.GET, URL, body="", status=429)
    games = LichessSource().fetch_games("joueur_h", since=datetime(2026, 11, 1, tzinfo=UTC))
    assert len(list(games)) == 3
    assert len(api.calls) == 2


def test_first_sync_is_a_single_request(api: responses.RequestsMock, ndjson: str) -> None:
    add_export(api, ndjson)
    list(LichessSource().fetch_games("joueur_h"))
    assert len(api.calls) == 1


def test_requests_have_a_timeout(
    api: responses.RequestsMock, ndjson: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sans délai, une connexion coupée bloquait les mises à jour jusqu'au redémarrage."""
    add_export(api, ndjson)
    list(LichessSource().fetch_games("joueur_h"))
    assert api.calls[0].request.req_kwargs["timeout"] == TIMEOUT_S


def test_truncated_json(api: responses.RequestsMock, ndjson: str) -> None:
    """Ligne JSON coupée → `SourceError` (les autres comptes sont mis à jour quand même)."""
    add_export(api, ndjson.splitlines()[0] + '\n{"id": "cou')
    games = LichessSource().fetch_games("joueur_h")
    with pytest.raises(SourceError, match="illisible"):
        list(games)


def test_naive_since_is_rejected() -> None:
    """`since` sans fuseau est refusé avant toute requête."""
    with pytest.raises(ValueError, match="fuseau"):
        LichessSource().fetch_games("joueur_h", since=datetime(2026, 11, 1))


def test_user_agent_is_identifiable(api: responses.RequestsMock) -> None:
    """Le User-Agent identifie l'outil (Lichess renvoie 404 aux User-Agent génériques)."""
    add_export(api, "")
    list(LichessSource().fetch_games("joueur_h"))
    assert api.calls[0].request.headers["User-Agent"].startswith("chess-analyzer/")


def test_custom_user_agent_with_token(api: responses.RequestsMock) -> None:
    """Le User-Agent personnalisé est aussi envoyé quand un jeton est fourni."""
    add_export(api, "")
    list(LichessSource(token="jeton-de-test", user_agent="mon-outil/1.0").fetch_games("joueur_h"))
    assert api.calls[0].request.headers["User-Agent"] == "mon-outil/1.0"


def test_token_is_sent(api: responses.RequestsMock) -> None:
    """Le jeton facultatif est envoyé dans l'en-tête `Authorization`."""
    add_export(api, "")
    list(LichessSource(token="jeton-de-test").fetch_games("joueur_h"))
    assert api.calls[0].request.headers["Authorization"] == "Bearer jeton-de-test"


# --- CLI --------------------------------------------------------------------------------


def test_cli(
    api: responses.RequestsMock,
    ndjson: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le CLI affiche une ligne par partie, dans la limite de `--max`."""
    monkeypatch.delenv("LICHESS_TOKEN", raising=False)
    add_export(api, ndjson)
    assert main(["joueur_h", "--max", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert "Partie01" in lines[0]


def test_cli_unknown_user(
    api: responses.RequestsMock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le CLI renvoie 1 et un message en français si le joueur n'existe pas."""
    monkeypatch.delenv("LICHESS_TOKEN", raising=False)
    add_export(api, '{"error":"Not found"}', status=404)
    assert main(["joueur_h"]) == 1
    assert "introuvable" in capsys.readouterr().err
