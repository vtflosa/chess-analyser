"""Traduction en français des textes anglais venus des sites : ouvertures, fins de partie.

Les noms d'ouvertures arrivent sous deux formes :

- Lichess (et le livre d'ouvertures) : « French Defense: Exchange Variation » ;
- Chess.com (tiré de l'adresse de la page d'ouverture) : « French Defense Exchange
  Variation 3...exd5 », sans ponctuation ni apostrophes, parfois suivi de coups.

Il n'existe pas de liste de noms français réutilisable : la traduction combine un
dictionnaire (familles d'ouvertures et expressions courantes, `PHRASES`) et des règles
(« X Variation » → « variante X », « X Attack » → « attaque X »…). Les noms propres
(Winawer, Morphy…) restent tels quels. La base garde les noms d'origine : on traduit à
l'affichage (`ui/serialize.py`, `ui/game_view.py`) et dans les commentaires standards.

    python -m chess_analyzer.translate "French Defense Exchange Variation 3...exd5"
"""

import re
import sys

# --- Fins de partie -----------------------------------------------------------------------

# Balise PGN `Termination` de Lichess ; « Normal » n'apporte rien (le résultat suffit).
LICHESS_TERMINATIONS: dict[str, str | None] = {
    "Normal": None,
    "Time forfeit": "Au temps",
    "Abandoned": "Abandon",
    "Rules infraction": "Infraction aux règles",
    "Unterminated": "Non terminée",
}

# Chess.com : « <pseudo> won by checkmate », « Game drawn by agreement »…
_CHESSCOM_WIN = {
    "by checkmate": "par échec et mat",
    "by resignation": "par abandon",
    "on time": "au temps",
    "- game abandoned": "(l'adversaire a quitté la partie)",
    "by abandonment": "(l'adversaire a quitté la partie)",
}
_CHESSCOM_DRAW = {
    "by agreement": "par accord mutuel",
    "by repetition": "par répétition",
    "by insufficient material": "par manque de matériel",
    "by stalemate": "par pat",
    "by 50-move rule": "par la règle des 50 coups",
    "by timeout vs insufficient material": "au temps, mais sans matériel suffisant pour mater",
}


def termination_fr(value: str | None) -> str | None:
    """Fin de partie en français (balise PGN `Termination` de Lichess ou de Chess.com).

    `None` si elle n'apporte rien ; un texte inconnu est rendu tel quel.
    """
    if value is None:
        return None
    if value in LICHESS_TERMINATIONS:
        return LICHESS_TERMINATIONS[value]
    if won := re.fullmatch(r"(?P<who>.+?) won (?P<how>.+)", value):
        how = _CHESSCOM_WIN.get(won["how"])
        return f"{won['who']} gagne {how}" if how else value
    if drawn := re.fullmatch(r"Game drawn (?P<how>.+)", value):
        how = _CHESSCOM_DRAW.get(drawn["how"])
        return f"Nulle {how}" if how else value
    return value


# --- Ouvertures ---------------------------------------------------------------------------

# Mot qui termine un segment de nom (« … Variation »), son nom français et son genre.
_HEADS: dict[str, tuple[str, str]] = {
    "defense": ("défense", "f"),
    "defence": ("défense", "f"),
    "game": ("partie", "f"),
    "opening": ("ouverture", "f"),
    "gambit": ("gambit", "m"),
    "countergambit": ("contre-gambit", "m"),
    "attack": ("attaque", "f"),
    "counterattack": ("contre-attaque", "f"),
    "system": ("système", "m"),
    "variation": ("variante", "f"),
    "line": ("ligne", "f"),
    "formation": ("formation", "f"),
    "setup": ("dispositif", "m"),
    "trap": ("piège", "m"),
}
# Mots qui s'accrochent au segment précédent (« Queen's Gambit Accepted »).
_SUFFIXES = {"accepted", "declined", "deferred", "refused"}

# Adjectifs (masculin, féminin), placés après le nom.
_ADJECTIVES: dict[str, tuple[str, str]] = {
    "normal": ("normal", "normale"),
    "classical": ("classique", "classique"),
    "classic": ("classique", "classique"),
    "modern": ("moderne", "moderne"),
    "main": ("principal", "principale"),
    "accelerated": ("accéléré", "accélérée"),
    "closed": ("fermé", "fermée"),
    "open": ("ouvert", "ouverte"),
    "symmetrical": ("symétrique", "symétrique"),
    "central": ("central", "centrale"),
    "reversed": ("inversé", "inversée"),
    "old": ("ancien", "ancienne"),
    "accepted": ("accepté", "acceptée"),
    "declined": ("refusé", "refusée"),
    "refused": ("refusé", "refusée"),
    "deferred": ("différé", "différée"),
    "improved": ("amélioré", "améliorée"),
    "delayed": ("retardé", "retardée"),
    "quiet": ("tranquille", "tranquille"),
    "french": ("français", "française"),
    "english": ("anglais", "anglaise"),
    "italian": ("italien", "italienne"),
    "spanish": ("espagnol", "espagnole"),
    "scotch": ("écossais", "écossaise"),
    "dutch": ("hollandais", "hollandaise"),
    "russian": ("russe", "russe"),
    "polish": ("polonais", "polonaise"),
    "hungarian": ("hongrois", "hongroise"),
    "danish": ("danois", "danoise"),
    "swedish": ("suédois", "suédoise"),
    "norwegian": ("norvégien", "norvégienne"),
    "sicilian": ("sicilien", "sicilienne"),
    "scandinavian": ("scandinave", "scandinave"),
    "slav": ("slave", "slave"),
    "indian": ("indien", "indienne"),
    "american": ("américain", "américaine"),
    "german": ("allemand", "allemande"),
    "austrian": ("autrichien", "autrichienne"),
    "czech": ("tchèque", "tchèque"),
    "swiss": ("suisse", "suisse"),
    "irish": ("irlandais", "irlandaise"),
    "portuguese": ("portugais", "portugaise"),
    "romanian": ("roumain", "roumaine"),
    "latvian": ("letton", "lettone"),
    "lithuanian": ("lituanien", "lituanienne"),
    "australian": ("australien", "australienne"),
    "venezuelan": ("vénézuélien", "vénézuélienne"),
    "standard": ("standard", "standard"),
    "defensive": ("défensif", "défensive"),
    "original": ("original", "originale"),
    "ukrainian": ("ukrainien", "ukrainienne"),
    "baltic": ("balte", "balte"),
    "positional": ("positionnel", "positionnelle"),
    "traditional": ("traditionnel", "traditionnelle"),
    "hybrid": ("hybride", "hybride"),
    "double": ("double", "double"),
    "orthodox": ("orthodoxe", "orthodoxe"),
    "eastern": ("oriental", "orientale"),
    "western": ("occidental", "occidentale"),
    "flexible": ("flexible", "flexible"),
    "hyperaccelerated": ("hyper-accéléré", "hyper-accélérée"),
    "yugoslav": ("yougoslave", "yougoslave"),
    "catalan": ("catalan", "catalane"),
    "berlin": ("berlinois", "berlinoise"),
    "vienna": ("viennois", "viennoise"),
    "mexican": ("mexicain", "mexicaine"),
    "chinese": ("chinois", "chinoise"),
    "japanese": ("japonais", "japonaise"),
    "mongolian": ("mongol", "mongole"),
    "belgian": ("belge", "belge"),
    "croatian": ("croate", "croate"),
    "greek": ("grec", "grecque"),
    "turkish": ("turc", "turque"),
    "finnish": ("finlandais", "finlandaise"),
    "icelandic": ("islandais", "islandaise"),
}
# Adjectifs en deux mots (« East Indian » → « est-indienne »).
_ADJECTIVE_PAIRS: dict[tuple[str, str], tuple[str, str]] = {
    ("east", "indian"): ("est-indien", "est-indienne"),
    ("west", "indian"): ("ouest-indien", "ouest-indienne"),
    ("anglo", "indian"): ("anglo-indien", "anglo-indienne"),
    ("old", "indian"): ("vieil-indien", "vieille-indienne"),
}
# Adjectifs de nationalité ou de lieu : placés juste après le nom (« défense sicilienne
# fermée », pas « défense fermée sicilienne »).
_NATIONAL = {
    "french", "english", "italian", "spanish", "scotch", "dutch", "russian", "polish",
    "hungarian", "danish", "swedish", "norwegian", "sicilian", "scandinavian", "slav",
    "indian", "american", "german", "austrian", "czech", "swiss", "irish", "portuguese",
    "romanian", "latvian", "lithuanian", "australian", "venezuelan", "yugoslav", "catalan",
    "berlin", "vienna", "mexican", "chinese", "japanese", "mongolian", "belgian", "croatian",
    "greek", "turkish", "finnish", "icelandic",
}  # fmt: skip
# Préfixes liés au mot suivant (« Semi Classical » → « semi-classique »).
_PREFIXES = {
    "semi": "semi-",
    "neo": "néo-",
    "anti": "anti-",
    "pseudo": "pseudo-",
    "ultra": "ultra-",
    "hyper": "hyper-",
    "quasi": "quasi-",
}
# Compléments (« Exchange Variation » → « variante d'échange »).
_COMPLEMENTS = {
    "exchange": "d'échange",
    "advance": "d'avance",
    "knight": "du cavalier",
    "knights": "des cavaliers",
    "bishop": "du fou",
    "queen": "de la dame",
    "king": "du roi",
    "center": "du centre",
    "centre": "du centre",
    "london": "de Londres",
    "fianchetto": "fianchetto",
    "hedgehog": "hérisson",
    "fantasy": "fantaisie",
    "wing": "de l'aile",
    "kingside": "côté roi",
    "snake": "du serpent",
    "dragon": "du dragon",
    "blockade": "du blocus",
    "pin": "du clouage",
    "retreat": "de la retraite",
    "push": "de la poussée",
    "pawn": "du pion",
    "pawns": "des pions",
    "development": "du développement",
    "queenside": "côté dame",
}
# Petits mots des noms propres composés (« Polish Opening, with d5 »).
_SMALL_WORDS = {"with": "avec", "and": "et", "the": "", "of": "de", "vs": "contre"}
_NUMBERS = {"two": "deux", "three": "trois", "four": "quatre"}

# Segments entiers (en minuscules, apostrophes droites) → français.
PHRASES: dict[str, str] = {
    # Familles
    "sicilian defense": "défense sicilienne",
    "alapin sicilian defense": "défense sicilienne, variante Alapin",
    "old sicilian": "ancienne sicilienne",
    "open sicilian": "sicilienne ouverte",
    "closed sicilian": "sicilienne fermée",
    "french defense": "défense française",
    "caro-kann defense": "défense Caro-Kann",
    "italian game": "partie italienne",
    "giuoco piano game": "Giuoco Piano",
    "giuoco piano": "Giuoco Piano",
    "giuoco pianissimo": "Giuoco Pianissimo",
    "ruy lopez": "partie espagnole",
    "ruy lopez opening": "partie espagnole",
    "spanish game": "partie espagnole",
    "scotch game": "partie écossaise",
    "vienna game": "partie viennoise",
    "center game": "partie du centre",
    "russian game": "partie russe",
    "four knights game": "partie des quatre cavaliers",
    "three knights opening": "partie des trois cavaliers",
    "three knights game": "partie des trois cavaliers",
    "two knights defense": "défense des deux cavaliers",
    "king's pawn game": "ouverture du pion roi",
    "king's pawn opening": "ouverture du pion roi",
    "queen's pawn game": "ouverture du pion dame",
    "queen's pawn opening": "ouverture du pion dame",
    "king's knight opening": "ouverture du cavalier roi",
    "king's knight variation": "variante du cavalier roi",
    "queen's knight attack": "attaque du cavalier dame",
    "bishop's opening": "ouverture du fou",
    "modern bishop's opening": "ouverture du fou moderne",
    "king's gambit": "gambit du roi",
    "queen's gambit": "gambit dame",
    "king's indian defense": "défense est-indienne",
    "king's indian attack": "attaque est-indienne",
    "queen's indian defense": "défense ouest-indienne",
    "queen's indian accelerated": "ouest-indienne accélérée",
    "nimzo-indian defense": "défense nimzo-indienne",
    "bogo-indian defense": "défense bogo-indienne",
    "old indian defense": "défense vieille-indienne",
    "indian game": "défense indienne",
    "indian defense": "défense indienne",
    "east indian london system": "système de Londres est-indien",
    "east indian defense": "défense est-indienne",
    "english opening": "ouverture anglaise",
    "english defense": "défense anglaise",
    "dutch defense": "défense hollandaise",
    "slav defense": "défense slave",
    "semi-slav defense": "défense semi-slave",
    "scandinavian defense": "défense scandinave",
    "alekhine defense": "défense Alekhine",
    "petrov's defense": "défense Petrov",
    "petrov defense": "défense Petrov",
    "philidor defense": "défense Philidor",
    "pirc defense": "défense Pirc",
    "modern defense": "défense moderne",
    "robatsch defense": "défense Robatsch",
    "grünfeld defense": "défense Grünfeld",
    "gruenfeld defense": "défense Grünfeld",
    "benoni defense": "défense Benoni",
    "modern benoni": "Benoni moderne",
    "old benoni defense": "défense Benoni ancienne",
    "catalan opening": "ouverture catalane",
    "polish opening": "ouverture polonaise",
    "hungarian opening": "ouverture hongroise",
    "english opening agincourt defense": "ouverture anglaise, défense Agincourt",
    "nimzowitsch defense": "défense Nimzowitsch",
    "owen defense": "défense Owen",
    "st. george defense": "défense Saint-Georges",
    "horwitz defense": "défense Horwitz",
    "rat defense": "défense du rat",
    "elephant gambit": "gambit de l'éléphant",
    "danish gambit": "gambit danois",
    "latvian gambit": "gambit letton",
    "englund gambit": "gambit Englund",
    "evans gambit": "gambit Evans",
    "benko gambit": "gambit Benko",
    "budapest defense": "défense de Budapest",
    "blackmar-diemer gambit": "gambit Blackmar-Diemer",
    "fried liver attack": "attaque du foie frit",
    "london system": "système de Londres",
    "accelerated london system": "système de Londres accéléré",
    "colle system": "système Colle",
    "stonewall attack": "attaque Stonewall",
    "rapport-jobava system": "système Rapport-Jobava",
    "trompowsky attack": "attaque Trompowsky",
    "torre attack": "attaque Torre",
    "nimzowitsch-larsen attack": "attaque Nimzowitsch-Larsen",
    "nimzo-larsen attack": "attaque Nimzowitsch-Larsen",
    "zukertort opening": "ouverture Zukertort",
    "réti opening": "ouverture Réti",
    "reti opening": "ouverture Réti",
    "bird opening": "ouverture Bird",
    "van't kruijs opening": "ouverture Van't Kruijs",
    "ponziani opening": "ouverture Ponziani",
    # Variantes et expressions courantes
    "main line": "ligne principale",
    "great snake variation": "variante du grand serpent",
    "sicilian invitation": "invitation sicilienne",
    "pawn storm variation": "variante de l'assaut de pions",
    "move order": "ordre de coups",
    "full symmetry line": "ligne de symétrie complète",
    "kingside fianchetto": "fianchetto côté roi",
    "queenside fianchetto": "fianchetto côté dame",
    "exchange variation": "variante d'échange",
    "modern exchange variation": "variante d'échange moderne",
    "advance variation": "variante d'avance",
    "knight attack": "attaque du cavalier",
    "knight variation": "variante du cavalier",
    "berlin defense": "défense berlinoise",
    "berlin wall": "mur de Berlin",
    "two knights variation": "variante des deux cavaliers",
    "four knights variation": "variante des quatre cavaliers",
    "three knights variation": "variante des trois cavaliers",
    "queen's gambit declined": "gambit dame refusé",
    "queen's gambit accepted": "gambit dame accepté",
    "king's gambit accepted": "gambit du roi accepté",
    "king's gambit declined": "gambit du roi refusé",
    "normal": "variante normale",
    "dragon variation": "variante du dragon",
    "accelerated dragon": "dragon accéléré",
    "najdorf variation": "variante Najdorf",
    "poisoned pawn variation": "variante du pion empoisonné",
}

_NORMALIZE = [
    (re.compile(r"[’`]"), "'"),
    (re.compile(r"\bKings\b"), "King's"),
    (re.compile(r"\bQueens\b"), "Queen's"),
    (re.compile(r"\bBishops\b"), "Bishop's"),
    (re.compile(r"\bPetrovs\b"), "Petrov's"),
    (re.compile(r"\bAlekhines\b"), "Alekhine"),
    (re.compile(r"\bVan t\b"), "Van't"),
    (re.compile(r"\bCaro Kann\b"), "Caro-Kann"),
    (re.compile(r"\bNimzowitsch Larsen\b"), "Nimzowitsch-Larsen"),
    (re.compile(r"\bSemi Slav\b"), "Semi-Slav"),
    (re.compile(r"\bBlackmar Diemer\b"), "Blackmar-Diemer"),
    (re.compile(r"\bRapport Jobava\b"), "Rapport-Jobava"),
    (re.compile(r"\bNimzo Larsen\b"), "Nimzo-Larsen"),
    (re.compile(r"\bNimzo Indian\b"), "Nimzo-Indian"),
    (re.compile(r"\bBogo Indian\b"), "Bogo-Indian"),
    (re.compile(r"\bGrunfeld\b"), "Grünfeld"),
    (re.compile(r"\blHermet\b"), "l'Hermet"),
    (re.compile(r"\bNeo-(?=[A-Z])"), "Néo-"),
    (re.compile(r"\bOKelly\b"), "O'Kelly"),
    (re.compile(r"\bSt George\b"), "St. George"),
    (re.compile(r"\bBirds\b"), "Bird"),
    (re.compile(r"\bSamisch\b"), "Sämisch"),
    (re.compile(r"\bReti\b"), "Réti"),
    (re.compile(r"\bKingside Fianchetto\b"), "Fianchetto Kingside"),
    (re.compile(r"\bQueenside Fianchetto\b"), "Fianchetto Queenside"),
    # Chess.com colle « Open » / « Closed » à la sicilienne : variante à part.
    (re.compile(r"\bSicilian Defense Open\b"), "Sicilian Defense: Open,"),
    (re.compile(r"^Closed Sicilian Defense\b"), "Sicilian Defense: Closed,"),
    (re.compile(r"^Open Sicilian Defense\b"), "Sicilian Defense: Open,"),
]


def _split_moves(name: str) -> tuple[str, str]:
    """Sépare le nom et les coups ajoutés par Chess.com (« … 3...exd5 4.Nf3 »)."""
    name = re.sub(r"\.\.\.(?=\d)", " ...", name)
    tokens = name.split()
    for i, token in enumerate(tokens):
        if re.match(r"(?:\.\.\.)?\d+\.", token):  # « 3.d4 », « 2...e6 » (pas « 150 »)
            moves = " ".join(tokens[i:]).removeprefix("...")
            moves = re.sub(r"\bO O O\b", "O-O-O", moves)
            moves = re.sub(r"\bO O\b", "O-O", moves)
            return " ".join(tokens[:i]), moves
    return name, ""


def _segments(name: str) -> list[list[str]]:
    """Découpe le nom en segments terminés par un mot-clé (`_HEADS`)."""
    segments: list[list[str]] = []
    for part in re.split(r"[:,]", name):
        current: list[str] = []
        for word in part.split():
            lower = word.lower()
            if lower in _SUFFIXES and not current and segments:
                segments[-1].append(word)
                continue
            current.append(word)
            if lower in _HEADS:
                segments.append(current)
                current = []
        if current:
            segments.append(current)
    return segments


def _translate_segment(words: list[str]) -> str:
    text = " ".join(words)
    if (known := PHRASES.get(text.lower())) is not None:
        return known
    lower = [w.lower() for w in words]
    # « … Accepted » : base traduite + adjectif accordé au genre de sa tête.
    if len(words) > 1 and lower[-1] in _SUFFIXES:
        head = _HEADS.get(lower[-2], ("", "f"))  # sans mot-clé : « variante » sous-entendue
        gender = 1 if head[1] == "f" else 0
        return f"{_translate_segment(words[:-1])} {_ADJECTIVES[lower[-1]][gender]}"
    # Une expression connue à la fin d'un segment plus long (« Anglo Indian King's Indian
    # Defense ») : on la détache.
    for k in range(1, len(words) - 1):
        if (lower[k - 1], lower[k]) in _ADJECTIVE_PAIRS:  # ne pas couper « East Indian »
            continue
        if (known := PHRASES.get(" ".join(lower[k:]))) is not None:
            return f"{_translate_segment(words[:k])}, {known}"
    if lower[-1] in _HEADS:
        noun, g = _HEADS[lower[-1]]
        return " ".join([noun, *_modifiers(words[:-1], g == "f")])
    # Sans mot-clé (« Closed », « Kingside Fianchetto ») : une variante, si un mot est connu.
    if any(w in _ADJECTIVES or w in _COMPLEMENTS or w in _PREFIXES for w in lower):
        return " ".join(["variante", *_modifiers(words, True)])
    return " ".join(m for m in _modifiers(words, True) if m)


def _modifiers(words: list[str], feminine: bool) -> list[str]:
    """Mots qui précèdent le nom anglais, traduits et accordés (noms propres gardés).

    Les adjectifs de nationalité passent en tête (« défense sicilienne fermée »).
    """
    g = 1 if feminine else 0
    national: list[str] = []
    others: list[str] = []
    i = 0
    while i < len(words):
        low = words[i].lower()
        nxt = words[i + 1].lower() if i + 1 < len(words) else ""
        if low in _NUMBERS and nxt == "knights":
            others.append(f"des {_NUMBERS[low]} cavaliers")
            i += 2
        elif (low, nxt) in _ADJECTIVE_PAIRS:
            national.append(_ADJECTIVE_PAIRS[(low, nxt)][g])
            i += 2
        elif low in _PREFIXES and nxt:
            following = _modifiers([words[i + 1]], feminine)
            others.append(_PREFIXES[low] + (following[0] if following else words[i + 1]))
            i += 2
        else:
            if low in _ADJECTIVES:
                (national if low in _NATIONAL else others).append(_ADJECTIVES[low][g])
            elif low in _COMPLEMENTS:
                others.append(_COMPLEMENTS[low])
            elif low in _SMALL_WORDS:
                if _SMALL_WORDS[low]:
                    others.append(_SMALL_WORDS[low])
            else:
                others.append(words[i])  # nom propre
            i += 1
    return national + others


def opening_fr(name: str | None) -> str | None:
    """Nom d'ouverture en français (« Défense française : variante d'échange »).

    `None` pour un nom vide ou « Undefined » (Chess.com, ouverture inconnue).
    """
    if not name or not name.strip() or name.strip() == "Undefined":
        return None
    text = name.strip()
    for pattern, replacement in _NORMALIZE:
        text = pattern.sub(replacement, text)
    text, moves = _split_moves(text)
    parts = [_translate_segment(words) for words in _segments(text)]
    if not parts:
        return moves or None
    first = parts[0][:1].upper() + parts[0][1:]
    result = first if len(parts) == 1 else f"{first} : {', '.join(parts[1:])}"
    return f"{result} {moves}" if moves else result


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        print(opening_fr(arg))
