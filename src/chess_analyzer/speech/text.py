"""Texte → texte prononçable : garde-fou si le LLM laisse passer de la notation.

Le prompt demande déjà de dire les coups « comme à l'oral », mais un `Qc3` ou un `5...Bb4`
peut rester dans la réponse. La synthèse vocale les lirait lettre par lettre ; on les
remplace donc par du français : `Qc3??` → « dame c3, une gaffe », `Nxf3+` → « cavalier
prend f3, échec », `O-O` → « petit roque », `exd5` → « e prend d5 ».

Pièces en notation anglaise (K Q R B N, celle envoyée au LLM) et française (C D T F ;
`R` reste la tour, comme en anglais). Les points d'interrogation d'une phrase ne sont
touchés que s'ils sont collés à un coup.
"""

import re

PIECES = {
    "K": "roi",
    "Q": "dame",
    "R": "tour",
    "B": "fou",
    "N": "cavalier",
    "D": "dame",
    "T": "tour",
    "F": "fou",
    "C": "cavalier",
}
ANNOTATIONS = {
    "!!": "un coup brillant",
    "!": "un bon coup",
    "!?": "un coup intéressant",
    "?!": "une imprécision",
    "?": "une erreur",
    "??": "une gaffe",
}

_SAN = re.compile(
    r"(?<![\w-])"
    r"(?:(?P<number>\d+)(?P<dots>\.\.\.|…|\.)\s*)?"
    r"(?:"
    r"(?P<castle>O-O-O|O-O|0-0-0|0-0)"
    r"|(?P<piece>[KQRBNDTFC])(?P<origin>[a-h]?[1-8]?)(?P<capture>x)?(?P<dest>[a-h][1-8])"
    r"|(?P<file>[a-h])(?:(?P<pawn_capture>x)(?P<pawn_dest>[a-h][1-8])|(?P<rank>[1-8]))"
    r"(?:=?(?P<promotion>[QRBNDTFC]))?"
    r")"
    r"(?P<check>[+#])?"
    r"(?P<annotation>!!|\?\?|!\?|\?!|!|\?)?"
    r"(?![\w])"
)


def _move_text(m: re.Match[str]) -> str:
    if castle := m["castle"]:
        return "grand roque" if castle.count("-") == 2 else "petit roque"
    if m["piece"]:
        words = [PIECES[m["piece"]]]
        if m["origin"]:
            words.append(m["origin"])
        if m["capture"]:
            words.append("prend")
        words.append(m["dest"])
        return " ".join(words)
    if m["pawn_capture"]:
        words = [m["file"], "prend", m["pawn_dest"]]
    else:
        words = [m["file"] + m["rank"]]
    if m["promotion"]:
        words += ["promotion", PIECES[m["promotion"]]]
    return " ".join(words)


def _replace(m: re.Match[str]) -> str:
    # Une case seule (« e4 ») se lit déjà bien. « e4? » / « e4! » en fin de phrase est
    # bien plus souvent une question ou une exclamation qu'une annotation.
    is_pawn_push = bool(m["rank"]) and not (m["promotion"] or m["check"] or m["number"])
    if is_pawn_push and m["annotation"] in (None, "?", "!"):
        return m[0]
    parts = []
    if m["number"]:
        side = "des noirs" if m["dots"] in ("...", "…") else "des blancs"
        parts.append(f"coup {m['number']} {side}")
    parts.append(_move_text(m))
    if m["check"]:
        parts.append("échec et mat" if m["check"] == "#" else "échec")
    if m["annotation"]:
        parts.append(ANNOTATIONS[m["annotation"]])
    return ", ".join(parts)


def speakable(text: str) -> str:
    """Remplace la notation échiquéenne restante par du français à dire à voix haute."""
    return _SAN.sub(_replace, text)
