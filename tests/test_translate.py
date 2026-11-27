"""Tests de la traduction en français (ouvertures, fins de partie)."""

import pytest

from chess_analyzer.translate import opening_fr, termination_fr


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("pionnier won by checkmate", "pionnier gagne par échec et mat"),
        ("joueur_k won by resignation", "joueur_k gagne par abandon"),
        ("x won on time", "x gagne au temps"),
        ("x won - game abandoned", "x gagne (l'adversaire a quitté la partie)"),
        ("Game drawn by agreement", "Nulle par accord mutuel"),
        ("Game drawn by repetition", "Nulle par répétition"),
        ("Game drawn by insufficient material", "Nulle par manque de matériel"),
        ("Game drawn by stalemate", "Nulle par pat"),
        ("Time forfeit", "Au temps"),  # Lichess
        ("Normal", None),  # Lichess : le résultat suffit
        (None, None),
        ("x won by telepathy", "x won by telepathy"),  # inconnu : tel quel
    ],
)
def test_termination_fr(value: str | None, expected: str | None) -> None:
    assert termination_fr(value) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # Lichess (et livre d'ouvertures)
        ("French Defense: Exchange Variation", "Défense française : variante d'échange"),
        (
            "Italian Game: Two Knights Defense, Knight Attack, Normal Variation",
            "Partie italienne : défense des deux cavaliers, attaque du cavalier, variante normale",
        ),
        ("Ruy Lopez: Berlin Defense", "Partie espagnole : défense berlinoise"),
        ("Italian Game: Evans Gambit Accepted", "Partie italienne : gambit Evans accepté"),
        ("English Opening: Closed, Taimanov Variation",
         "Ouverture anglaise : variante fermée, variante Taimanov"),
        ("Polish Opening, with d5", "Ouverture polonaise : avec d5"),
        ("Pirc Defense: 150 Attack", "Défense Pirc : attaque 150"),
        # Chess.com : sans ponctuation ni apostrophes, coups à la fin
        ("French Defense Normal Variation", "Défense française : variante normale"),
        ("French Defense Exchange Variation 3...exd5", "Défense française : variante d'échange 3...exd5"),
        ("Queens Gambit Accepted Central Variation",
         "Gambit dame accepté : variante centrale"),
        ("Kings Indian Attack...3.Bg2 e5", "Attaque est-indienne 3.Bg2 e5"),
        ("Giuoco Piano Game Four Knights Game 5.O O",
         "Giuoco Piano : partie des quatre cavaliers 5.O-O"),
        ("Caro Kann Defense", "Défense Caro-Kann"),
        ("Van t Kruijs Opening", "Ouverture Van't Kruijs"),
        ("Indian Game London System", "Défense indienne : système de Londres"),
        # Vu sur les parties d'Hikaru (Chess.com) : ordre des adjectifs, préfixes, composés
        ("Closed Sicilian Defense Grand Prix Attack",
         "Défense sicilienne : variante fermée, attaque Grand Prix"),
        ("Kings Indian Defense Semi Classical Variation",
         "Défense est-indienne : variante semi-classique"),
        ("Colle System Anti Colle Variation", "Système Colle : variante anti-Colle"),
        ("Indian Game Knights Variation East Indian Defense",
         "Défense indienne : variante des cavaliers, défense est-indienne"),
        ("Reti Opening Kingside Fianchetto Variation", "Ouverture Réti : variante fianchetto côté roi"),
        ("Queens Gambit Declined Exchange Positional Line",
         "Gambit dame refusé : ligne d'échange positionnelle"),
        ("Vienna Game Falkbeer Stanley Reversed Spanish Variation",
         "Partie viennoise : variante espagnole Falkbeer Stanley inversée"),
        ("English Opening Anglo Indian Kings Indian Defense",
         "Ouverture anglaise : variante anglo-indienne, défense est-indienne"),
        ("Nimzo-Indian Defense: Normal Variation, Sämisch Deferred",
         "Défense nimzo-indienne : variante normale, Sämisch différée"),
        # Noms propres gardés
        ("Scandinavian Defense: Mieses-Kotroc Variation", "Défense scandinave : variante Mieses-Kotroc"),
        ("Undefined", None),
        (None, None),
    ],
)  # fmt: skip
def test_opening_fr(name: str | None, expected: str | None) -> None:
    assert opening_fr(name) == expected
