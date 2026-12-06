"""Idée d'un coup : phrase et flèches orange, comparées à une revue complète de Chess.com.

La partie de référence (système de Londres, 38 coups) est celle des 78 captures de la revue de
Chess.com étudiées le 30/11/2026 ; seuls les coups sont gardés, sans les joueurs. Pour chaque
coup cité, la flèche jaune de Chess.com et la nôtre doivent montrer la même idée.
"""

from typing import Any

import chess
import pytest

from chess_analyzer.coach.ideas import (
    GENERAL,
    MoveText,
    general_texts,
    idea_arrows,
    main,
    move_ideas,
    move_text,
    said,
)
from chess_analyzer.models import CoachArrowColor, IdeaKind, MissKind, MoveCategory
from chess_analyzer.speech.text import speakable

_MOVES = (
    "d4 d5 Bf4 f5 Nf3 h6 h3 g5 Bh2 g4 hxg4 fxg4 Ne5 Nc6 Nxc6 bxc6 e3 e6 c3 Bd6 Bd3 Bxh2 Rxh2 "
    "Nf6 Nd2 e5 dxe5 Ne4 Nxe4 dxe4 Bxe4 Qxd1+ Kxd1 Rf8 Ke2 Bf5 Bxc6+ Ke7 Bxa8 Rxa8 Rxh6 Kf7 "
    "Rah1 Rd8 R1h5 Bd3+ Kd2 Bg6+ Ke2 Bxh5 Rxh5 c6 Rh7+ Kg8 Rxa7 Rb8 e6 Rxb2+ Kd3 Rxf2 e7 Kf7 "
    "e4 Rxg2 e5 Rg3+ Ke4 Ke8 e6 Rxc3 Ke5 g3 Kf6 g2 Ra8#"
)
GAME = _MOVES.split()


def position(ply: int) -> tuple[chess.Board, chess.Move, chess.Square | None]:
    """Position avant le demi-coup `ply` (1 = 1. d4), le coup, et la case d'une prise juste
    avant (pour « reprise »)."""
    board = chess.Board()
    recapture = None
    for san in GAME[: ply - 1]:
        move = board.parse_san(san)
        recapture = move.to_square if board.is_capture(move) else None
        board.push(move)
    return board, board.parse_san(GAME[ply - 1]), recapture


def arrows_of(ply: int) -> list[tuple[str, str]]:
    board, move, recapture = position(ply)
    return [(a.orig, a.dest) for a in idea_arrows(move_ideas(board, move, recapture))]


def kinds_of(ply: int) -> list[IdeaKind]:
    board, move, recapture = position(ply)
    return [i.kind for i in said(move_ideas(board, move, recapture))]


def text_of(ply: int, me: bool = True) -> str:
    board, move, recapture = position(ply)
    text = move_text(board, move, MoveCategory.BEST, recapture_square=recapture, ply=ply)
    return text.self_text if me else text.opponent_text


# demi-coup, flèches orange attendues (celles de Chess.com, ou l'idée qu'il dit en phrase)
REFERENCE = [
    (1, [("c1", "f4")]),  # 1. d4 : le fou c1 libéré (système de Londres)
    (5, [("f3", "d4"), ("f3", "e5")]),  # 3. Nf3 « avec vue sur les cases centrales »
    (8, [("g5", "f4")]),  # 4... g5 « son pion repousse votre fou »
    (13, [("d4", "e5")]),  # 7. Ne5 « bonne idée de prendre l'avant-poste »
    (17, [("f1", "d3")]),  # 9. e3 « ce coup permet à votre fou d'entrer en jeu »
    (20, [("d6", "e5")]),  # 10... Bd6 « son fou entre en jeu et attaque le centre »
    (24, [("f6", "g4")]),  # 12... Nf6 « ce coup défend son pion en prise »
    (25, [("d2", "e4")]),  # 13. Nd2 « développe le cavalier et attaque le centre »
    (31, [("e4", "a8")]),  # 16. Bxe4 « vous avez utilisé un clouage »
    (44, [("d8", "d1")]),  # 22... Rd8 « place la tour sur une colonne ouverte »
    (48, [("d8", "d2"), ("g6", "h5")]),  # 24... Bg6+ « a révélé un échec contre votre roi »
    (57, [("e6", "e8")]),  # 29. e6 « les pions passés doivent être poussés »
    (72, [("g3", "g1")]),  # 36... g3 « ce coup pousse un pion passé »
]


@pytest.mark.parametrize(("ply", "expected"), REFERENCE)
def test_arrows_match_the_chesscom_review(ply: int, expected: list[tuple[str, str]]) -> None:
    assert arrows_of(ply) == expected


@pytest.mark.parametrize(
    "ply",
    [
        16,  # 8... bxc6 « une reprise évidente »
        33,  # 17. Kxd1 « vous avez repris »
        38,  # 19... Ke7 « le roi se soustrait à l'échec » (notre ancien code : f8→b8)
        47,  # 24. Kd2 (notre ancien code : d2→d3)
        34,  # 17... Rf8 : pas de flèche rouge « pion en prise » ni ligne inutile
    ],
)
def test_no_arrow_for_recaptures_and_check_escapes(ply: int) -> None:
    assert arrows_of(ply) in ([], [("f8", "f2")])  # 17... Rf8 attaque le pion f2 non défendu


def test_reference_sentences() -> None:
    assert text_of(17) == "Ce coup permet à ton fou d'entrer en jeu."
    assert text_of(17, me=False) == "Ce coup permet à son fou d'entrer en jeu."
    assert text_of(16) == "Une reprise évidente."
    assert text_of(11) == "C'est un échange de même valeur."
    assert text_of(13).startswith("Bonne idée de prendre l'avant-poste en e5.")
    assert text_of(8) == "Ton pion attaque le fou adverse, qui doit s'écarter ou tomber."
    assert text_of(8, me=False) == "Son pion attaque ton fou, qui doit s'écarter ou tomber."
    assert text_of(57) == "Les pions passés doivent être poussés !"
    assert text_of(75) == "Échec et mat !"
    assert "Fourchette !" in text_of(37)  # 19. Bxc6+ : roi e8 et tour a8
    assert text_of(38) == "Tu écartes ton roi du fou qui le mettait en échec."
    assert text_of(38, me=False) == "Le roi adverse se soustrait à l'échec de ton fou."


def test_fork_after_capture() -> None:
    """19. Bxc6+ : pion pris, puis fourchette du roi e8 et de la tour a8."""
    assert kinds_of(37) == [IdeaKind.CAPTURE, IdeaKind.FORK]
    assert arrows_of(37) == [("c6", "e8"), ("c6", "a8")]


def test_follow_up_mate_threat() -> None:
    """37. Kf6 : le coup prépare Ra8 mat (ce que le coup permet au coup suivant)."""
    assert arrows_of(73) == [("a7", "a8")]
    assert kinds_of(73) == [IdeaKind.MATE_THREAT]


def test_follow_up_fork_is_shown() -> None:
    """Le coup suivant permis par le coup joué : une fourchette (même camp qui rejoue)."""
    # La tour quitte e5 : le cavalier d3 peut y aller en fourchette roi g6 / tour c6.
    board = chess.Board("8/8/2r3k1/4R3/8/3N4/8/K7 w - - 0 1")
    ideas = move_ideas(board, board.parse_san("Re2"))
    assert ideas[0].kind is IdeaKind.FOLLOW_UP
    assert ideas[0].text_self == "Ce coup prépare une fourchette en e5."
    assert ideas[0].text_opponent == "Ton adversaire prépare une fourchette en e5."
    assert [(a.orig, a.dest) for a in ideas[0].arrows] == [("d3", "e5")]


def test_threat_is_not_shown_when_the_piece_can_be_taken() -> None:
    """8. Nxc6 : le cavalier sera repris (b7xc6), sa « menace » sur la dame ne compte pas ;
    la reprise forcée double les pions noirs (Chess.com : « pions arriérés affaiblis »)."""
    assert kinds_of(15) == [IdeaKind.EXCHANGE, IdeaKind.WEAK_PAWNS]
    assert arrows_of(15) == [("b7", "c6")]
    assert text_of(15) == (
        "C'est un échange de même valeur. Tu forces ton adversaire à doubler ses pions."
    )


def test_exchange_arrows_show_the_recaptures() -> None:
    """Comme Chess.com : la reprise adverse (et la tienne) en jaune après une prise."""
    assert arrows_of(11) == [("f5", "g4")]  # 6. hxg4 fxg4
    assert arrows_of(29) == [("d5", "e4"), ("d3", "e4")]  # 15. Nxe4 dxe4 Bxe4
    assert arrows_of(16) == []  # 8... bxc6 : une reprise, rien de plus


def test_passed_pawn_created() -> None:
    """14. dxe5 : le pion e5 devient passé (Chess.com : « un pion passé qui pourra remonter
    l'échiquier ») ; 16. Bxe4 : le pion e3, doublé derrière e5, ne compte pas."""
    assert IdeaKind.PASSED_CREATED in [i.kind for i in move_ideas(*position(27))]
    assert IdeaKind.PASSED_CREATED not in kinds_of(31)


def test_better_square() -> None:
    """Le fou quitte un coin bouché pour une grande diagonale : « meilleure case »."""
    board = chess.Board("4k3/8/8/8/8/5P1P/6B1/4K3 w - - 0 1")  # fou g2 enfermé par f3 et h3
    ideas = move_ideas(board, board.parse_san("Bf1"))
    assert ideas[-1].kind is IdeaKind.BETTER_SQUARE
    assert ideas[-1].text_self == "Ton fou se place sur une meilleure case."


def test_engine_ideas() -> None:
    """Idées du moteur : mat empêché, tournant de la partie, gain manqué en restant gagnant,
    seul bon coup manqué."""
    from chess_analyzer.coach.ideas import EngineFacts

    board, move, recapture = position(62)  # 31... Kf7 (Chess.com : « vous a empêché de mater »)
    prevented = EngineFacts(mate_against_before=True, mate_against_after=False)
    text = move_text(board, move, MoveCategory.BEST, None, None, None, recapture, 62, prevented)
    assert text.opponent_text.startswith("Ton adversaire t'a empêché de mater.")
    assert text.self_text.startswith("Tu évites le mat que ton adversaire préparait.")

    board, move, recapture = position(27)  # 14. dxe5 (Chess.com : « a changé le cours… »)
    # Chances mesurées (profondeur 14) : 61,2 % avant 13... e5 (faute), 80,4 → 79,7 % pour dxe5.
    turning = EngineFacts(win_before=80.4, win_after=79.7, win_before_previous=61.2)
    text = move_text(board, move, MoveCategory.GREAT, None, None, None, recapture, 27, turning)
    assert text.self_text.startswith("Le seul bon coup, et il change le cours de la partie !")
    assert text.opponent_text.startswith(
        "Ton adversaire trouve le seul bon coup, et il change le cours de la partie."
    )
    text = move_text(board, move, MoveCategory.BEST, None, None, None, recapture, 27, turning)
    assert text.self_text.startswith("Ce coup change le cours de la partie !")
    assert text.opponent_text.startswith(
        "Ton adversaire change le cours de la partie avec ce coup."
    )
    # Un mat n'est pas un « tournant » : « Échec et mat ! » suffit.
    mate = chess.Board("6k1/5ppp/8/8/8/8/8/K3R3 w - - 0 1")
    text = move_text(mate, chess.Move.from_uci("e1e8"), MoveCategory.BEST, facts=turning)
    assert "cours de la partie" not in text.self_text and "mat" in text.self_text
    for kept in (
        EngineFacts(win_before=63.0, win_after=90.0),  # même coup : impossible (ancien critère)
        EngineFacts(win_before=80.4, win_after=79.7, win_before_previous=70.0),  # déjà bien
        EngineFacts(win_before=80.4, win_after=74.0, win_before_previous=61.2),  # pas assez
    ):
        text = move_text(board, move, MoveCategory.GREAT, None, None, None, recapture, 27, kept)
        assert "cours de la partie" not in text.self_text

    board, move, recapture = position(43)  # 22. Rah1 alors que Rf6+ gagnait le fou f5
    still = EngineFacts(win_before=95.0, win_after=94.0)
    text = move_text(board, move, MoveCategory.EXCELLENT, "h6f6", None, None, recapture, 43, still)
    assert text.self_text.startswith("Tu avais un fou à gagner, mais tu restes gagnant.")

    board, move, recapture = position(65)  # 33. e5 : seul coup Ke3 (Chess.com)
    only = EngineFacts(only_move=True)
    text = move_text(board, move, MoveCategory.MISTAKE, "d3e3", None, None, recapture, 65, only)
    assert text.self_text.startswith("Tu as manqué le seul coup qui tenait : Ke3.")
    assert text.opponent_text.startswith(
        "Ton adversaire n'avait qu'un seul bon coup et il lui a échappé."
    )


def test_king_only_attacks_undefended_pieces() -> None:
    """24. Kd2 : le fou d3 est défendu par la tour d8, le roi ne le menace pas."""
    assert IdeaKind.THREAT not in kinds_of(47)


def test_pin_only_when_it_wins_something() -> None:
    """2. Bf4 : le pion c7 devant le cavalier b8 défendu, pas un clouage utile."""
    assert IdeaKind.PIN not in kinds_of(3)
    assert kinds_of(3) == [IdeaKind.DEVELOPMENT]


def test_tactics_and_position_are_not_mixed() -> None:
    """4... g5 : la menace sur le fou, sans y ajouter le fou f8 libéré."""
    assert kinds_of(8) == [IdeaKind.THREAT]


def test_castling_ready() -> None:
    board = chess.Board("rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 0 3")
    move = board.parse_san("Bc4")
    ideas = move_ideas(board, move)
    assert IdeaKind.CASTLING_READY in [i.kind for i in ideas]
    castle = next(i for i in ideas if i.kind is IdeaKind.CASTLING_READY)
    assert [(a.orig, a.dest) for a in castle.arrows] == [("e1", "g1")]


def test_freed_bishop_avoids_blocking_the_central_pawn() -> None:
    """1. e4 : le fou f1 vers c4 (contrôle d5), pas vers d3 devant le pion d2."""
    board = chess.Board()
    ideas = move_ideas(board, board.parse_san("e4"))
    freed = next(i for i in ideas if i.kind is IdeaKind.FREED_PIECE)
    assert [(a.orig, a.dest) for a in freed.arrows] == [("f1", "c4")]


def test_open_file_arrow_stops_before_own_piece() -> None:
    """22. Rah1 : la flèche de la colonne h s'arrête avant la tour h6."""
    assert arrows_of(43) == [("h1", "h5")]


def test_fault_text_and_arrows() -> None:
    """3... h6 (imprécision, Chess.com) : vert e7-e6, réponse Ne5 ; phrases des deux voix."""
    board, move, recapture = position(6)
    text = move_text(board, move, MoveCategory.INACCURACY, "e7e6", "f3e5", None, recapture)
    assert [(a.color, a.orig, a.dest) for a in text.arrows] == [
        (CoachArrowColor.GREEN, "e7", "e6"),
        (CoachArrowColor.REPLY, "f3", "e5"),
    ]
    assert text.opponent_text == (
        "Son meilleur coup était de préparer le développement d'un fou. "
        "Tu as une chance de prendre un avant-poste avec un cavalier."
    )
    assert text.self_text == (
        "Ton meilleur coup était de préparer le développement d'un fou. "
        "Tu as permis à ton adversaire de prendre un avant-poste avec un cavalier."
    )


def test_blunder_that_hangs_a_piece() -> None:
    """34. Ke4 (gaffe) : la tour prend le pion c3 : « Aïe ! Tu as laissé ton pion en prise »."""
    board, move, recapture = position(67)
    text = move_text(board, move, MoveCategory.BLUNDER, "d3e3", "g3c3", None, recapture)
    assert text.self_text.endswith("Aïe ! Tu as laissé ton pion en prise.")
    assert text.opponent_text.endswith("Tu as une chance de capturer un pion gratuit.")


def test_missed_capture() -> None:
    """10. c3 (manqué) : Qxg4 prenait un pion gratuit."""
    board, move, recapture = position(19)
    text = move_text(board, move, MoveCategory.MISS, "d1g4", None, MissKind.CAPTURE, recapture)
    assert text.self_text == "Tu as laissé passer une occasion de capturer un pion gratuit."
    assert text.opponent_text == "Ton adversaire a manqué une occasion de capturer un pion gratuit."


def test_general_phrase_when_no_idea() -> None:
    """3... h6 sans faute : aucune idée reconnue, phrase générale fixe (sans hasard)."""
    board, move, recapture = position(6)
    first = move_text(board, move, MoveCategory.BEST, recapture_square=recapture, ply=6)
    again = move_text(board, move, MoveCategory.BEST, recapture_square=recapture, ply=6)
    assert first == again
    assert first.self_text in GENERAL[MoveCategory.BEST][0]
    assert first.opponent_text in GENERAL[MoveCategory.BEST][1]
    assert first.arrows == ()


def test_great_and_brilliant_prefix() -> None:
    board, move, recapture = position(37)
    great = move_text(board, move, MoveCategory.GREAT, recapture_square=recapture)
    assert great.self_text.startswith("Le seul bon coup ! ")
    brilliant = move_text(board, move, MoveCategory.BRILLIANT, recapture_square=recapture)
    assert brilliant.opponent_text.startswith("Coup brillant de ton adversaire ! ")


def test_all_sentences_of_the_game_are_speakable_and_well_formed() -> None:
    """Chaque phrase de la partie : non vide, lue telle quelle, sans « tu » pour l'adversaire."""
    import re

    for ply in range(1, len(GAME) + 1):
        board, move, recapture = position(ply)
        for category in (MoveCategory.BEST, MoveCategory.GOOD, MoveCategory.MISTAKE):
            text = move_text(board, move, category, None, None, None, recapture, ply)
            for sentence in (text.self_text, text.opponent_text):
                assert sentence.strip(), (ply, category)
                assert speakable(sentence) == sentence, sentence
            assert not re.search(r"\b[Tt]u (prends|gagnes|écartes|mets)\b", text.opponent_text)


def test_general_texts_unique_and_speakable() -> None:
    texts = general_texts()
    assert len(texts) == len(set(texts))
    assert all(speakable(t) == t for t in texts)
    assert not any("stockfish" in t.lower() or "moteur" in t.lower() for t in texts)


def test_elision_and_same_idea_as_the_move_played() -> None:
    """« d'échanger », et une reprise qui aurait dû se faire autrement : on nomme le coup."""
    from chess_analyzer.coach.ideas import de

    assert (de("échanger les pièces"), de("préparer le roque")) == (
        "d'échanger les pièces",
        "de préparer le roque",
    )
    # Le cavalier blanc vient de prendre en c6 : bxc6 joué, le meilleur dxc6 est aussi une reprise.
    board = chess.Board("r1bqkbnr/pp1p1ppp/2N5/4p3/8/8/PPPPPPPP/R1BQKBNR b KQkq - 0 1")
    move = board.parse_san("bxc6")
    text = move_text(board, move, MoveCategory.MISTAKE, "d7c6", None, None, chess.C6)
    assert text.self_text.startswith("Il y avait mieux : dxc6.")


def test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["1. d4 d5 2. Bf4"]) == 0
    out = capsys.readouterr().out
    assert "c1→f4" in out and "Ce coup permet à ton fou d'entrer en jeu." in out
    assert main(["1. d4 zz"]) == 1


# --- Phrases sans répétitions (06/12/2026) -------------------------------------------------
# Relevé sur les 7 831 coups des parties de Florian : 17 textes disaient « Ton adversaire »
# trois fois de suite, 290 deux fois, et des phrases se faisaient écho (« Son meilleur coup
# était d'échanger les pièces. Tu as une chance d'échanger les pièces. »). Positions fabriquées.


def phrase(
    fen: str, uci: str, category: MoveCategory = MoveCategory.BEST, **kwargs: Any
) -> MoveText:
    board = chess.Board(fen)
    return move_text(board, chess.Move.from_uci(uci), category, **kwargs)


def test_subject_is_not_repeated() -> None:
    """« Ton adversaire » une fois, puis « Il »."""
    text = phrase("4k3/8/8/8/4p3/8/8/K3R3 w - - 0 1", "e1e4", MoveCategory.GREAT)
    assert text.opponent_text == (
        "Ton adversaire trouve le seul bon coup. Il prend ton pion, laissé en prise. "
        "Il te met en échec."
    )
    assert (
        text.self_text
        == "Le seul bon coup ! Tu prends le pion adverse, gratuit ! Échec au roi adverse !"
    )


def test_join_keeps_a_different_piece_named() -> None:
    """Une pièce n'est reprise par « elle » que si elle était le sujet : « Ce coup défend ta
    tour » puis « Ta tour se place… » parlent de deux tours."""
    from chess_analyzer.coach.ideas import _join

    assert _join(
        ["Ta dame cloue le pion adverse sur le roi adverse.", "Ta dame attaque la tour adverse."]
    ) == ("Ta dame cloue le pion adverse sur le roi adverse. Elle attaque la tour adverse.")
    kept = [
        "Ce coup défend ta tour, qui était en prise.",
        "Ta tour se place sur une meilleure case.",
    ]
    assert _join(kept) == " ".join(kept)
    # Une phrase sans verbe entre les deux ne coupe pas la reprise.
    assert _join(
        [
            "Ton adversaire trouve le seul bon coup.",
            "Une reprise évidente.",
            "Ton adversaire pare l'échec.",
        ]
    ) == ("Ton adversaire trouve le seul bon coup. Une reprise évidente. Il pare l'échec.")


def test_fork_of_two_pieces_of_the_same_kind() -> None:
    """« Son cavalier attaque ton pion et ton pion à la fois » (24 lignes du relevé)."""
    text = phrase("7k/8/p1p5/8/8/3N4/8/K7 w - - 0 1", "d3b4")
    assert text.self_text == "Fourchette ! Ton cavalier attaque deux pions adverses à la fois."
    assert text.opponent_text == "Fourchette ! Son cavalier attaque deux de tes pions à la fois."


def test_another_piece_of_the_kind_just_taken() -> None:
    text = phrase("7k/8/8/p2p4/8/8/8/K2R4 w - - 0 1", "d1d5")
    assert (
        text.self_text
        == "Tu prends le pion adverse, gratuit ! Ta tour attaque un autre pion adverse."
    )
    assert text.opponent_text == (
        "Ton adversaire prend ton pion, laissé en prise. Sa tour attaque un autre de tes pions."
    )


def test_pinned_piece_is_not_also_threatened() -> None:
    """Le clouage dit déjà que la pièce est attaquée."""
    board, move = chess.Board("4k3/8/2n5/8/8/8/8/K4B2 w - - 0 1"), chess.Move.from_uci("f1b5")
    kinds = [i.kind for i in move_ideas(board, move)]
    assert IdeaKind.PIN in kinds and IdeaKind.THREAT not in kinds
    assert (
        phrase(board.fen(), "f1b5").self_text
        == "Ton fou cloue le cavalier adverse sur le roi adverse."
    )


@pytest.mark.parametrize(
    ("fen", "uci", "mine", "theirs"),
    [
        (
            "7k/8/8/8/8/1r6/8/1K6 w - - 0 1",
            "b1c2",
            "Tu écartes ton roi de la tour qui le mettait en échec, et il l'attaque à son tour.",
            "Le roi adverse se soustrait à l'échec de ta tour et l'attaque à son tour.",
        ),
        (
            "4q2k/8/8/8/8/8/4K3/4R3 w - - 0 1",
            "e2d2",
            "Tu écartes ton roi de la dame qui le mettait en échec, et ta tour l'attaque maintenant.",
            "Le roi adverse se soustrait à l'échec de ta dame, et sa tour l'attaque maintenant.",
        ),
    ],
)
def test_king_escapes_and_attacks_the_checker(fen: str, uci: str, mine: str, theirs: str) -> None:
    """Une phrase au lieu de deux qui nommaient deux fois le roi et la pièce qui fait échec."""
    text = phrase(fen, uci)
    assert (text.self_text, text.opponent_text) == (mine, theirs)
    assert len(text.arrows) == 1  # la flèche de l'attaque est gardée


def test_only_move_without_idea_is_not_called_a_good_move() -> None:
    """« Le seul bon coup ! Bon coup, tu ne perds presque rien. » se contredisait."""
    text = phrase("7k/8/8/8/8/8/8/K7 w - - 0 1", "a1a2", MoveCategory.GREAT)
    assert (text.self_text, text.opponent_text) == (
        "Le seul bon coup !",
        "Ton adversaire trouve le seul bon coup.",
    )


def test_reply_on_the_same_piece_says_it() -> None:
    """Le pion qu'il fallait défendre est celui que la réponse prend : « le capturer »."""
    text = phrase(
        "rnbqkb1r/pppppppp/5n2/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 1 2",
        "h2h3",
        MoveCategory.MISTAKE,
        best_uci="d2d3",
        reply_uci="f6e4",
    )
    assert text.opponent_text == (
        "Son meilleur coup était de défendre un pion attaqué. Tu as une chance de le capturer."
    )


def test_fault_text_without_echo() -> None:
    """Même idée pour le meilleur coup et la réponse : « le faire » ; l'adversaire déjà nommé :
    « Tu lui as permis »."""
    from chess_analyzer.coach.ideas import _fault_text, _idea

    exchange = _idea(
        IdeaKind.EXCHANGE, lambda v: "C'est un échange de même valeur.", "échanger les pièces"
    )
    develop = _idea(IdeaKind.DEVELOPMENT, lambda v: "…", "développer un fou")
    pin = _idea(IdeaKind.PIN, lambda v: "…", "clouer un cavalier")
    args = (MoveCategory.MISTAKE, None, [exchange], "Bxc6", [exchange], None)
    assert _fault_text(True, *args) == (
        "Ton meilleur coup était d'échanger les pièces. Tu as laissé ton adversaire le faire à ta place."
    )
    assert _fault_text(False, *args) == (
        "Son meilleur coup était d'échanger les pièces. C'est maintenant toi qui peux le faire."
    )
    # Meilleur coup non décrit (seul coup qui tenait) : rien à reprendre par « le faire ».
    only = (MoveCategory.MISTAKE, None, [exchange], "Bxc6", [exchange], None, None, True)
    assert _fault_text(False, *only) == (
        "Ton adversaire n'avait qu'un seul bon coup et il lui a échappé. "
        "Tu as une chance d'échanger les pièces."
    )
    missed = (MoveCategory.MISS, MissKind.OPPORTUNITY, [develop], "Bc4", [pin], None)
    assert _fault_text(True, *missed) == (
        "Tu n'as pas puni la faute de ton adversaire. Ton meilleur coup était de développer un fou. "
        "Tu lui as permis de clouer un cavalier."
    )


@pytest.mark.parametrize(
    ("infinitive", "named_in", "expected"),
    [
        ("capturer un pion gratuit", "défendre un pion attaqué", "le capturer"),
        ("mettre une dame à l'abri", "attaquer une dame", "la mettre à l'abri"),
        ("attaquer un fou", "mettre un fou à l'abri", "l'attaquer"),
        ("défendre une tour attaquée", "gagner une tour", "la défendre"),
        ("repousser un fou", "attaquer un cavalier", None),  # autre pièce : rien à reprendre
        ("faire une fourchette avec un cavalier", "gagner un cavalier", None),
    ],
)
def test_pronoun_keeps_the_rest_of_the_idea(
    infinitive: str, named_in: str, expected: str | None
) -> None:
    """« la mettre à l'abri », pas « la mettre » (vu sur les données factices)."""
    from chess_analyzer.coach.ideas import _with_pronoun

    assert _with_pronoun(infinitive, named_in) == expected


def test_engine_facts_read_the_chances_before_the_opponent_move() -> None:
    """Tournant : chances du joueur avant le coup adverse précédent (100 − celles de l'adversaire
    avant son coup)."""
    from types import SimpleNamespace

    from chess_analyzer.coach.ideas import engine_facts

    moves = [
        SimpleNamespace(is_white=True, win_before=50.0, win_after=48.0),
        SimpleNamespace(is_white=False, win_before=52.0, win_after=20.0),  # faute des noirs
        SimpleNamespace(is_white=True, win_before=80.0, win_after=79.0),  # punie
    ]
    positions = [SimpleNamespace(lines=[], score=None) for _ in range(4)]
    analysis = SimpleNamespace(report=SimpleNamespace(moves=moves), positions=positions)
    assert engine_facts(analysis, 0).win_before_previous is None  # type: ignore[arg-type]
    facts = engine_facts(analysis, 2)  # type: ignore[arg-type]
    assert (facts.win_before_previous, facts.win_after) == (48.0, 79.0)
