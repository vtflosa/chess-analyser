"""Construction du prompt : les faits du moteur, et des consignes pour un texte lu à voix haute.

Le LLM **explique** ; il n'analyse pas lui-même et ne doit pas inventer de variantes. On
lui fournit donc tout ce que Stockfish sait : coup joué, catégorie, évaluations, chances de
gain, meilleur coup et sa suite, phase de jeu, niveau (Elo). Aucun pseudo n'est envoyé.
"""

import chess

from chess_analyzer.analysis.phases import move_phases
from chess_analyzer.coach.ideas import text_for
from chess_analyzer.coach.tactics import (
    hanging_text,
    material_balance_text,
    material_text,
    missed_capture_text,
    threats_text,
)
from chess_analyzer.models import (
    CoachRequest,
    CoachStyle,
    GameAnalysis,
    GameMeta,
    MissKind,
    MoveCategory,
    MoveEval,
)

BEST_LINE_PLIES = 6

# À augmenter quand les consignes ou les faits envoyés changent vraiment : les commentaires
# gardés en base sont alors redemandés à l'IA (quota) quand on rouvre leur partie.
PROMPT_VERSION = 1
# Demi-coups des suites décrits en clair (les petits LLM n'y lisent pas la notation : sans ça,
# aucun ne voyait que 6...Be7 7. e5 Nd5 sauvait le cavalier, comparaison v4 du 28/11/2026).
CLEAR_LINE_PLIES = 4

STYLE_RULES = {
    # Une phrase par idée et un plafond de mots (banc du 06/12/2026, 10 positions, Sonnet low) :
    # « Fais 3 à 4 phrases » en donnait 6,1 en moyenne (134 mots), celle-ci 4 sur 10 (77 mots).
    CoachStyle.COACH: (
        "Tutoie le joueur. Réponds en 3 ou 4 phrases au total, jamais plus, 70 mots au plus : "
        "une phrase pour dire si le coup est bon ou mauvais et pourquoi, une pour ce que le "
        "meilleur coup apportait, et une dernière pour un conseil concret pour les prochaines "
        "parties."
    ),
    CoachStyle.SHORT: (
        "Reste neutre et impersonnel, sans tutoyer ni vouvoyer. Une ou deux phrases "
        "seulement : l'essentiel sur le coup joué et sur le meilleur coup."
    ),
    CoachStyle.DETAILED: (
        "Tutoie le joueur. Fais 6 à 8 phrases pédagogiques : l'idée du coup joué, sa "
        "qualité ou son défaut, l'idée du meilleur coup et de sa suite, puis un principe "
        "à retenir pour les prochaines parties."
    ),
}

# Coup de l'adversaire : le commentaire en parle de son point de vue, jamais « ton coup ».
_OPPONENT_VOICE = (
    "Ce coup est celui de l'adversaire du joueur : parle de « ton adversaire » "
    "(par exemple « ton adversaire fait une erreur, ça lui coûte… », « il aurait dû… ») "
    "et jamais de « ton coup »"
)
OPPONENT_RULE = {
    CoachStyle.COACH: (
        f"{_OPPONENT_VOICE} ; ajoute une phrase pour dire comment le joueur peut en profiter, "
        "toujours 4 phrases au plus en tout."
    ),
    CoachStyle.SHORT: (
        "Ce coup est celui de l'adversaire du joueur : parle de « l'adversaire », jamais "
        "du « coup du joueur »."
    ),
    CoachStyle.DETAILED: f"{_OPPONENT_VOICE} ; dis aussi comment le joueur peut en profiter.",
}

SYSTEM_PROMPT = """Tu es un entraîneur d'échecs. Tu commentes un coup pour un joueur, et ton texte sera lu à voix haute par une synthèse vocale.

Règles :
- Réponds en français, en phrases simples et naturelles. Pas de markdown, pas de liste, pas de titre, pas d'emoji.
- Appuie-toi uniquement sur les faits fournis par le moteur Stockfish. N'invente aucun coup, aucune variante, aucune évaluation, et ne contredis pas le moteur. Si tu cites un coup, prends-le dans les faits fournis.
- Les faits tactiques (pièces menacées, pièces en prise, bilan des prises d'une suite) sont calculés automatiquement et sont sûrs : sers-t'en pour expliquer concrètement pourquoi le coup est bon ou mauvais, par exemple une attaque double ou une pièce qui se fait prendre.
- Pour expliquer pourquoi le meilleur coup était meilleur, sers-toi de la meilleure suite fournie : une pièce qui peut alors s'échapper, un échange qui rend le matériel, une menace qui disparaît. Ne dis pas qu'un coup gagne du matériel si le bilan des prises dit que le matériel reste égal.
- Dis les coups comme à l'oral (« la dame va en c3 », « le cavalier prend en e5 ») plutôt qu'en notation brute.
- Adapte le vocabulaire au niveau du joueur indiqué par son Elo : simple et concret pour un débutant.
- {style}"""


# Nom et genre des pièces, pour décrire un coup en clair.
_PIECES = {
    chess.PAWN: ("pion", "m"),
    chess.KNIGHT: ("cavalier", "m"),
    chess.BISHOP: ("fou", "m"),
    chess.ROOK: ("tour", "f"),
    chess.QUEEN: ("dame", "f"),
    chess.KING: ("roi", "m"),
}


def _piece(piece_type: chess.PieceType, color: chess.Color) -> str:
    """« la tour blanche », « le fou noir »."""
    name, gender = _PIECES[piece_type]
    if gender == "f":
        return f"la {name} {'blanche' if color == chess.WHITE else 'noire'}"
    return f"le {name} {'blanc' if color == chess.WHITE else 'noir'}"


def describe_move(board: chess.Board, move: chess.Move) -> str:
    """Le coup en clair : pièce jouée, cases, pièce prise, roque, promotion, échec.

    Ex. « le fou noir va de c8 en e6 et prend la tour blanche ». `board` : position avant.
    """
    piece = board.piece_at(move.from_square)
    if piece is None:
        return board.san(move)
    color = piece.color
    if board.is_castling(move):
        side = "petit roque" if board.is_kingside_castling(move) else "grand roque"
        text = f"{'les blancs' if color == chess.WHITE else 'les noirs'} font le {side}"
    else:
        origin = chess.square_name(move.from_square)
        of = "d'" if origin[0] in "ae" else "de "  # « d'e5 », « de c8 »
        text = (
            f"{_piece(piece.piece_type, color)} va {of}{origin} "
            f"en {chess.square_name(move.to_square)}"
        )
        if board.is_en_passant(move):
            text += f" et prend {_piece(chess.PAWN, not color)} en passant"
        elif (captured := board.piece_at(move.to_square)) is not None:
            text += f" et prend {_piece(captured.piece_type, captured.color)}"
        if move.promotion:
            name, gender = _PIECES[move.promotion]
            text += f", et devient {'une' if gender == 'f' else 'un'} {name}"
    if board.gives_check(move):
        text += " (échec)"
    return text


def describe_line(board: chess.Board, moves: list[chess.Move]) -> str:
    """Une suite de coups en clair : « le fou noir va de d6 en e7, puis le pion blanc va d'e4
    en e5, puis le cavalier noir va de f6 en d5 ». `board` : position avant le 1er coup."""
    current = board.copy(stack=False)
    parts = []
    for move in moves:
        parts.append(describe_move(current, move))
        current.push(move)
    return ", puis ".join(parts)


def category_text(move: MoveEval) -> str:
    """Catégorie du coup pour le coach : « Gaffe », « Manqué (erreur) » (avec sa gravité)."""
    if move.category is MoveCategory.MISS and move.fault is not None:
        return f"{move.category.label} ({move.fault.label.lower()})"
    return move.category.label


def _eval_text(analysis: GameAnalysis, index: int, chess960: bool) -> str:
    position = analysis.positions[index]
    if position.score is not None:
        return position.score.to_text()
    return chess.Board(position.fen, chess960=chess960).result(claim_draw=False)


def build_request(
    analysis: GameAnalysis,
    ply: int,
    meta: GameMeta,
    style: CoachStyle = CoachStyle.COACH,
    chess960: bool = False,
    viewer: str | None = None,
) -> CoachRequest:
    """Faits du moteur pour le demi-coup `ply` (1 = premier coup de la partie).

    `viewer` : couleur (« white » / « black ») du joueur à qui le coach parle ; si le coup
    est celui de l'autre camp, le commentaire parle de « ton adversaire ».
    """
    if not 1 <= ply <= len(analysis.report.moves):
        raise ValueError(f"Demi-coup hors de la partie : {ply}")
    move = analysis.report.moves[ply - 1]
    before = analysis.positions[ply - 1]
    board = chess.Board(before.fen, chess960=chess960)
    best = chess.Move.from_uci(move.best_move)
    pv = [chess.Move.from_uci(u) for u in before.lines[0].pv[:BEST_LINE_PLIES]]
    # Meilleure réponse de l'adversaire après le coup joué : c'est elle qui montre
    # pourquoi un coup est mauvais (le LLM ne doit pas l'inventer).
    after = analysis.positions[ply]
    after_board = chess.Board(after.fen, chess960=chess960)
    reply = (
        [chess.Move.from_uci(u) for u in after.lines[0].pv[:BEST_LINE_PLIES]] if after.lines else []
    )
    player, opponent = ("white", "black") if move.is_white else ("black", "white")
    by_opponent = viewer is not None and (viewer == "white") != move.is_white
    if move.missed is MissKind.CAPTURE:
        missed_note = missed_capture_text(board, best, before.lines[0].pv)
    elif move.missed is MissKind.OPPORTUNITY:
        missed_note = (
            "le joueur à qui tu parles venait de faire une faute, et ce coup de son adversaire "
            "ne l'a pas punie"
            if by_opponent
            else "l'adversaire venait de faire une faute, et ce coup ne l'a pas punie"
        )
    else:
        missed_note = ""
    played = chess.Move.from_uci(move.uci)
    played_board = board.copy(stack=False)
    played_board.push(played)
    text = text_for(analysis, ply - 1, chess960)
    return CoachRequest(
        move_number=move.move_number,
        is_white=move.is_white,
        san=move.san,
        category=category_text(move),
        missed=move.missed.label if move.missed else None,
        best_move=board.san(best),
        best_line=board.variation_san(pv),
        reply_line=after_board.variation_san(reply) if reply else "",
        played_text=describe_move(board, played),
        best_text=describe_move(board, best),
        reply_text=describe_move(after_board, reply[0]) if reply else "",
        best_line_text=describe_line(board, pv[:CLEAR_LINE_PLIES]),
        reply_line_text=describe_line(after_board, reply[:CLEAR_LINE_PLIES]),
        played_threats=threats_text(board, played),
        hanging_after=hanging_text(played_board, board.turn),
        best_threats=threats_text(board, best) if best != played else "",
        best_material=material_text(board, before.lines[0].pv),
        reply_threats=threats_text(after_board, reply[0]) if reply else "",
        reply_material=material_text(after_board, after.lines[0].pv) if after.lines else "",
        eval_before=_eval_text(analysis, ply - 1, chess960),
        eval_after=_eval_text(analysis, ply, chess960),
        win_before=move.win_before,
        win_after=move.win_after,
        player_elo=getattr(meta, f"{player}_elo"),
        opponent_elo=getattr(meta, f"{opponent}_elo"),
        # Phase de la partie à ce coup : la finale dure jusqu'au bout une fois commencée.
        phase=move_phases(analysis.report.moves[:ply], chess960)[-1].label.lower(),
        fen=before.fen,
        style=style,
        by_opponent=by_opponent,
        material_before=material_balance_text(board),
        missed_note=missed_note,
        idea=text.opponent_text if by_opponent else text.self_text,
    )


def _tactical_facts(request: CoachRequest) -> list[str]:
    """Faits tactiques calculés (`coach/tactics.py`), seulement ceux qui existent."""
    side = "blanches" if request.is_white else "noires"
    facts = [
        (
            "Idée du coup, déjà affichée au joueur (pars de là, sans la répéter mot pour mot)",
            request.idea,
        ),
        ("Ce que le coup joué menace", request.played_threats),
        (f"Pièces {side} laissées en prise après le coup joué", request.hanging_after),
        ("Ce que le meilleur coup menaçait", request.best_threats),
        ("Bilan des prises de la meilleure suite", request.best_material),
        ("Ce que la meilleure réponse menace", request.reply_threats),
        ("Bilan des prises de la meilleure réponse", request.reply_material),
    ]
    lines = [f"{label} : {text}." for label, text in facts if text]
    if not lines:
        return []
    values = "valeurs : pion 1, cavalier et fou 3, tour 5, dame 9"
    return [f"Faits tactiques calculés ({values}) :", *lines]


_MISSED_NOTES = {
    MissKind.CAPTURE.label: "le meilleur coup gagnait du matériel et le joueur ne l'a pas pris",
    MissKind.OPPORTUNITY.label: "l'adversaire venait de faire une faute que ce coup n'a pas punie",
}


def _elo(value: int | None) -> str:
    return f"Elo {value}" if value else "Elo inconnu"


def build_messages(request: CoachRequest) -> list[dict[str, str]]:
    """Messages pour le LLM : consignes (système) puis faits du moteur (utilisateur)."""
    side = "blancs" if request.is_white else "noirs"
    number = f"{request.move_number}{'.' if request.is_white else '...'}"
    if request.by_opponent:
        facts = [
            f"Coup commenté : {number} {request.san} (joué par les {side}).",
            "Ce coup a été joué par l'ADVERSAIRE du joueur à qui tu parles, pas par lui.",
            f"Phase de jeu : {request.phase}.",
            (
                f"Niveau du joueur à qui tu parles : {_elo(request.opponent_elo)} ; "
                f"son adversaire (auteur du coup) : {_elo(request.player_elo)}."
            ),
            f"Catégorie selon le moteur : {request.category}.",
        ]
    else:
        facts = [
            f"Coup commenté : {number} {request.san} (joué par les {side}).",
            f"Phase de jeu : {request.phase}.",
            (
                f"Niveau du joueur : {_elo(request.player_elo)} ; "
                f"adversaire : {_elo(request.opponent_elo)}."
            ),
            f"Catégorie selon le moteur : {request.category}.",
        ]
    if request.material_before:
        facts.append(f"Matériel sur l'échiquier avant le coup : {request.material_before}.")
    if request.missed:
        note = request.missed_note or _MISSED_NOTES.get(request.missed, "")
        facts.append(f"Remarque : {request.missed} : {note}.")
    facts.append(
        f"Évaluation avant le coup : {request.eval_before} ; après le coup : "
        f"{request.eval_after} (en pions, du point de vue des blancs ; #N = mat en N coups)."
    )
    who = "de l'adversaire (auteur du coup)" if request.by_opponent else "du joueur"
    facts.append(
        f"Chances de gain {who} : {round(request.win_before)} % avant le coup, "
        f"{round(request.win_after)} % après."
    )
    if request.played_text:
        facts.append(f"Le coup joué, en clair : {request.played_text}.")
    if request.best_move == request.san:
        facts.append("Le coup joué est aussi le meilleur coup selon le moteur.")
    else:
        best = f" ({request.best_text})" if request.best_text else ""
        facts.append(f"Meilleur coup selon le moteur : {request.best_move}{best}.")
    if request.reply_line:
        replier = "du joueur" if request.by_opponent else "de l'adversaire"
        facts.append(f"Meilleure réponse {replier} après le coup joué : {request.reply_line}.")
        if request.reply_line_text:
            facts.append(f"Cette réponse, en clair : {request.reply_line_text}.")
        elif request.reply_text:
            facts.append(f"Premier coup de cette réponse, en clair : {request.reply_text}.")
    else:
        facts.append(f"La partie est terminée après ce coup ({request.eval_after}).")
    facts.append(f"Meilleure suite depuis la position avant le coup : {request.best_line}.")
    if request.best_line_text:
        facts.append(f"Cette suite, en clair : {request.best_line_text}.")
    facts += [
        *_tactical_facts(request),
        f"Position avant le coup (FEN) : {request.fen}.",
        "Commente ce coup.",
    ]
    style = STYLE_RULES[request.style]
    if request.by_opponent:
        style += " " + OPPONENT_RULE[request.style]
    return [
        {"role": "system", "content": SYSTEM_PROMPT.format(style=style)},
        {"role": "user", "content": "\n".join(facts)},
    ]
