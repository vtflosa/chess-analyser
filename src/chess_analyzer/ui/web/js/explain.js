// Panneau d'explication du coup affiché, façon bulle de Chess.com : icône, « 7… e5 est une
// gaffe » et l'évaluation, puis les faits du moteur, les boutons 💡 Expliquer / ★ Meilleur
// (branches dans la liste des coups) et 💬 Commentaire (coach, lu à voix haute).

import { escapeHtml, materialName } from "./format.js";
import { CATEGORY_COLORS, categoryIcon } from "./icons.js";

const megabytes = (n) => Math.round(n / 1e6);

/**
 * Commandes de lecture à voix haute.
 * `speech` : { status: "loading" | "playing" | "ready" | "error", note, error } ou null ;
 * `download` : { voice, received, total } pendant le téléchargement d'une voix, sinon null ;
 * `source` : qui a écrit le commentaire, à droite du bouton (une ligne de gagnée).
 */
function speechBlock(speech, download, source) {
  const listen = (label) =>
    `<button type="button" data-action="speak" title="Lire le commentaire à voix haute">🔊 ${label}</button>`;
  const note = speech?.note ? `<div class="speech-note">${escapeHtml(speech.note)}</div>` : "";
  if (!speech) return `<div class="speech">${listen("Écouter")}${source}</div>`;
  if (speech.status === "loading") {
    const text = download?.total
      ? `Téléchargement de la voix : ${megabytes(download.received)} / ${megabytes(download.total)} Mo…`
      : "Préparation de la voix…";
    return `<div class="speech"><span class="muted">${text}</span>${source}</div>`;
  }
  if (speech.status === "playing") {
    return `<div class="speech"><button type="button" data-action="stop-speech" title="Arrêter la lecture">⏹ Stop</button>
      <span class="muted small">lecture…</span>${source}</div>${note}`;
  }
  if (speech.status === "error") {
    return `<div class="speech">${listen("Réessayer")}<span class="speech-error">${escapeHtml(speech.error)}</span>${source}</div>`;
  }
  return `<div class="speech">${listen("Réécouter")}${source}</div>${note}`;
}

/**
 * `comment` : { status: "loading" | "done" | "error", text, provider_label, duration_s,
 * failures } ou null ; `failures` = fournisseurs essayés avant, en échec, et pourquoi.
 */
function coachBlock(comment, speech, download) {
  if (!comment) return "";
  if (comment.status === "loading") return `<div class="coach loading">Le coach réfléchit…</div>`;
  if (comment.status === "error") return `<div class="coach error">${escapeHtml(comment.text)}</div>`;
  const seconds = comment.duration_s.toLocaleString("fr-FR", { maximumFractionDigits: 1 });
  // Commentaire standard (sans LLM) : pas de durée à afficher.
  const source =
    comment.provider === "standard"
      ? escapeHtml(comment.provider_label)
      : `${escapeHtml(comment.provider_label)} · ${comment.stored ? "gardé" : `${seconds} s`}`;
  // Modèle de repli (le privilégié n'a pas répondu) : avertissement en orange.
  const fallback = comment.fallback ? " fallback" : "";
  const prefix = comment.fallback ? "⚠ Modèle de repli : " : "";
  // IA indisponible : la phrase du coup la remplace (💬 la retente).
  const down = comment.fallback_error
    ? `<div class="source failures fallback" title="${escapeHtml(comment.fallback_error)}">⚠ IA indisponible (${escapeHtml(comment.fallback_error)}) : 💬 pour réessayer</div>`
    : "";
  const again = comment.stored && comment.fallback ? " (💬 pour redemander)" : "";
  const author = `<span class="source${fallback}">${prefix}${source}${again}</span>`;
  return `<div class="coach">${escapeHtml(comment.text)}${down}
    ${comment.failures?.length ? `<div class="source failures${fallback}">Sauté${comment.failures.length > 1 ? "s" : ""} : ${escapeHtml(comment.failures.join(" · "))}</div>` : ""}
    ${speechBlock(speech, download, author)}</div>`;
}

/** Boutons sous l'explication : branches (Expliquer, Meilleur) et commentaire du coach. */
function actions({ explain, best, comment, ready, loading }) {
  const buttons = [];
  if (explain) {
    buttons.push(`<button type="button" data-action="explain"
      title="Joue la meilleure suite après ce coup, en branche dans la liste des coups">💡 Expliquer</button>`);
  }
  if (best) {
    buttons.push(`<button type="button" data-action="best"
      title="Joue le coup qu'il fallait et sa suite, en branche dans la liste des coups">★ Meilleur</button>`);
  }
  if (comment && !loading) {
    const label = ready ? "💬 Commentaire (prêt)" : "💬 Commentaire";
    buttons.push(`<button type="button" data-action="comment" title="Explication du coup par le coach (IA), lue à voix haute">${label}</button>`);
  }
  return buttons.length ? `<div class="actions">${buttons.join("")}</div>` : "";
}

/** « 12. Nf3 », « 12… Nc6 » d'un demi-coup (de la partie ou de la variante). */
const moveLabel = (p) => `${p.move_number}${p.is_white ? "." : "…"} ${p.san}`;

/** Titre façon bulle de Chess.com : icône, texte, évaluation dans un cadre. */
function bubbleHead(icon, title, evalText, color = null) {
  const style = color ? ` style="--cat: ${color}"` : "";
  return `<div class="bubble-head"${style}>${icon}<span class="bubble-title">${title}</span>
    <span class="eval-box">${escapeHtml(evalText)}</span></div>`;
}

/** Position de la variante affichée : évaluation et meilleure suite (Stockfish, en direct). */
function exploredBlock(entry, free) {
  const a = entry.analysis;
  const parts = [
    bubbleHead("", `${escapeHtml(moveLabel(entry))} <span class="muted small">variante</span>`, a?.eval ?? "…"),
  ];
  if (!a) parts.push(`<div class="line">Analyse de la position…</div>`);
  else {
    // Fin de partie dans la variante (mat, pat, matériel insuffisant…), dite par Python.
    if (a.end) parts.push(`<div class="line"><b>Partie terminée : ${escapeHtml(a.end)}.</b></div>`);
    parts.push(`<div class="line">Chances de gain des blancs : ${Math.round(a.win_white)} %</div>`);
    if (a.best_line) parts.push(`<div class="line">Meilleure suite : ${escapeHtml(a.best_line)}</div>`);
  }
  const hint = free
    ? "← → parcourent les coups joués."
    : "← → parcourent la branche ; Échap ou « ↩ Retour à la partie » pour revenir.";
  parts.push(`<div class="line muted small">${hint}</div>`);
  return parts.join("");
}

/** Pourquoi le coup est « Manqué » : la prise ou la punition qui a été laissée passer. */
function missNote(m, analysis, ply) {
  if (m.missed === "missed_capture") {
    return `${escapeHtml(m.best_move_san)} gagnait ${materialName(m.best_gain)}.`;
  }
  if (m.missed === "missed_opportunity") {
    const previous = analysis.moves[ply - 2];
    const severity = previous?.fault ?? previous?.category;
    const fault = severity === "blunder" ? "une gaffe" : "une erreur";
    return `l'adversaire venait de faire ${fault}, ce coup ne l'a pas punie.`;
  }
  return "";
}

export function renderExplanation(
  element,
  {
    ply,
    commentPly = ply,
    plies,
    analysis,
    analysing,
    comment = null,
    speech = null,
    download = null,
    ready = false,
    variation = null,
    free = false,
    viewer = "white",
    opening = null,
  },
) {
  if (variation?.moves.length && variation.index > 0) {
    // Le commentaire du coup de la partie reste lisible pour rejouer la suite qu'il explique.
    const kept =
      comment?.status === "done"
        ? `<div class="coach"><div class="source">Commentaire du coup ${escapeHtml(commentPly ? moveLabel(plies[commentPly - 1]) : "")}</div>${escapeHtml(comment.text)}</div>`
        : "";
    element.innerHTML = exploredBlock(variation.moves[variation.index - 1], free) + kept;
    return;
  }
  if (!analysis) {
    element.innerHTML = `<div class="line">${analysing ? "Analyse en cours…" : "Analyse indisponible."}</div>`;
    return;
  }
  const position = analysis.positions[ply];
  if (ply === 0) {
    element.innerHTML = [
      bubbleHead("", "Position de départ", position.eval),
      position.best_line ? `<div class="line">Meilleure suite : ${escapeHtml(position.best_line)}</div>` : "",
      free ? "" : actions({ explain: position.best_pv?.length }),
    ].join("");
    return;
  }
  const p = plies[ply - 1];
  const m = analysis.moves[ply - 1];
  const color = CATEGORY_COLORS[m.category];
  const fault = m.fault_label ? ` <span class="fault">(${escapeHtml(m.fault_label.toLowerCase())})</span>` : "";
  const title = `${escapeHtml(moveLabel(p))} ${escapeHtml(m.phrase)}${fault}`;
  const parts = [bubbleHead(categoryIcon(m.category, 24, m.category_label), title, position.eval, color)];
  // Phrase du coup, façon Chess.com (Python : coach/ideas.py), dans la voix de celui qui regarde.
  const said = m.text ? (m.is_white === (viewer === "white") ? m.text.self : m.text.opponent) : "";
  if (said) parts.push(`<div class="idea">${escapeHtml(said)}</div>`);
  if (m.category === "book" && opening) {
    parts.push(`<div class="line muted small">Ouverture : ${escapeHtml(opening)}</div>`);
  }

  // Chances de gain selon l'Elo (elles décident de la catégorie), et celles de Lichess en infobulle.
  const delta = Math.round(m.ep_after - m.ep_before);
  const sign = delta >= 0 ? "+" : "−";
  const lichess = `Courbe de Lichess (joueurs à 2300) : ${Math.round(m.win_before)} % → ${Math.round(m.win_after)} %`;
  parts.push(
    `<div class="line" title="Chances de gain d'un joueur de ce niveau (Elo), qui décident de la catégorie. ${lichess}">Chances de gain à ce niveau : ${Math.round(m.ep_before)} % → ${Math.round(m.ep_after)} % (${sign}${Math.abs(delta)})</div>`,
    `<div class="line">Précision du coup : ${Math.round(m.accuracy)} %</div>`,
  );
  const isBest = m.best_move_san === p.san;
  if (!isBest) {
    const before = analysis.positions[ply - 1];
    parts.push(`<div class="line">Meilleur coup : <b>${escapeHtml(m.best_move_san)}</b> (${escapeHtml(before.best_line)})</div>`);
  }
  if (m.category === "miss" || m.missed) {
    const reason = missNote(m, analysis, ply);
    if (reason) {
      parts.push(`<div class="note miss" style="--cat: ${CATEGORY_COLORS.miss}">${categoryIcon("miss", 14)} ${escapeHtml(m.missed_label)} : ${reason}</div>`);
    }
  }
  parts.push(
    actions({
      explain: position.best_pv?.length,
      best: !isBest && analysis.positions[ply - 1].best_pv?.length,
      comment: true,
      ready,
      loading: comment?.status === "loading",
    }),
  );
  parts.push(coachBlock(comment, speech, download));
  element.innerHTML = parts.join("");
}
