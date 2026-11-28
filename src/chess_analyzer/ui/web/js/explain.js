// Panneau d'explication du coup affiché : faits du moteur, commentaire du coach et sa lecture.

import { escapeHtml, materialName } from "./format.js";

const megabytes = (n) => Math.round(n / 1e6);

/**
 * Commandes de lecture à voix haute.
 * `speech` : { status: "loading" | "playing" | "ready" | "error", note, error } ou null ;
 * `download` : { voice, received, total } pendant le téléchargement d'une voix, sinon null.
 */
function speechBlock(speech, download) {
  const listen = (label) =>
    `<button type="button" data-action="speak" title="Lire le commentaire à voix haute">🔊 ${label}</button>`;
  const note = speech?.note ? `<div class="speech-note">${escapeHtml(speech.note)}</div>` : "";
  if (!speech) return `<div class="speech">${listen("Écouter")}</div>`;
  if (speech.status === "loading") {
    const text = download?.total
      ? `Téléchargement de la voix : ${megabytes(download.received)} / ${megabytes(download.total)} Mo…`
      : "Préparation de la voix…";
    return `<div class="speech"><span class="muted">${text}</span></div>`;
  }
  if (speech.status === "playing") {
    return `<div class="speech"><button type="button" data-action="stop-speech" title="Arrêter la lecture">⏹ Stop</button>
      <span class="muted small">lecture…</span></div>${note}`;
  }
  if (speech.status === "error") {
    return `<div class="speech">${listen("Réessayer")}<span class="speech-error">${escapeHtml(speech.error)}</span></div>`;
  }
  return `<div class="speech">${listen("Réécouter")}</div>${note}`;
}

/**
 * `comment` : { status: "loading" | "done" | "error", text, provider_label, duration_s,
 * failures } ou null ; `failures` = fournisseurs essayés avant, en échec, et pourquoi.
 */
function coachBlock(comment, speech, download, ready = false) {
  const label = ready ? "💬 Commentaire (prêt)" : "💬 Commentaire";
  const button = `<button type="button" data-action="comment" title="Explication du coup par le coach (LLM)">${label}</button>`;
  if (!comment) return button;
  if (comment.status === "loading") return `<div class="coach loading">Le coach réfléchit…</div>`;
  if (comment.status === "error") {
    return `<div class="coach error">${escapeHtml(comment.text)}</div>${button}`;
  }
  const seconds = comment.duration_s.toLocaleString("fr-FR", { maximumFractionDigits: 1 });
  // Commentaire standard (sans LLM) : pas de durée à afficher.
  const source =
    comment.provider === "standard"
      ? escapeHtml(comment.provider_label)
      : `${escapeHtml(comment.provider_label)} · ${seconds} s`;
  return `<div class="coach">${escapeHtml(comment.text)}
    <div class="source">${source}</div>
    ${comment.failures?.length ? `<div class="source failures">Sauté${comment.failures.length > 1 ? "s" : ""} : ${escapeHtml(comment.failures.join(" · "))}</div>` : ""}
    ${speechBlock(speech, download)}</div>`;
}

/** « 12. Nf3 », « 12... Nc6 » d'un demi-coup (de la partie ou de la variante). */
const moveLabel = (p) => `${p.move_number}${p.is_white ? "." : "..."} ${p.san}`;

/**
 * Variante explorée sur l'échiquier d'analyse : coups cliquables (`data-var-index`), le
 * coup affiché en surbrillance. `baseLabel` : position de la partie d'où elle part.
 */
function variationBlock(variation, baseLabel) {
  const steps = variation.moves.map((m, i) => {
    const number = m.is_white ? `${m.move_number}. ` : i === 0 ? `${m.move_number}... ` : "";
    const current = i + 1 === variation.index ? " current" : "";
    return `<span class="var-move${current}" data-var-index="${i + 1}">${number}${escapeHtml(m.san)}</span>`;
  });
  const base = variation.index === 0 ? " current" : "";
  return `<div class="variation">
    <div class="var-head">Variante depuis <span class="var-move var-base${base}" data-var-index="0"
      title="Revenir à la position de la partie">${escapeHtml(baseLabel)}</span>
      <span class="muted small">(← → pour la parcourir, Échap pour revenir à la partie)</span></div>
    <div class="var-moves">${steps.join(" ")}</div>
  </div>`;
}

/** Position de la variante affichée : évaluation et meilleure suite (Stockfish). */
function exploredBlock(entry) {
  const parts = [`<div class="title">${escapeHtml(moveLabel(entry))} <span class="muted small">(variante)</span></div>`];
  const a = entry.analysis;
  if (!a) parts.push(`<div class="line">Analyse de la position…</div>`);
  else {
    parts.push(`<div class="line">Évaluation : ${escapeHtml(a.eval)} · chances de gain des blancs : ${Math.round(a.win_white)} %</div>`);
    if (a.best_line) parts.push(`<div class="line">Meilleure suite : ${escapeHtml(a.best_line)}</div>`);
  }
  return parts.join("");
}

export function renderExplanation(
  element,
  {
    ply,
    plies,
    analysis,
    analysing,
    comment = null,
    speech = null,
    download = null,
    ready = false,
    variation = null,
  },
) {
  if (variation?.moves.length) {
    const baseLabel = variation.base === 0 ? "la position de départ" : moveLabel(plies[variation.base - 1]);
    const head = variationBlock(variation, baseLabel);
    if (variation.index > 0) {
      // Le commentaire du coup de la partie reste lisible pour rejouer la suite qu'il explique.
      const kept =
        comment?.status === "done"
          ? `<div class="coach"><div class="source">Commentaire de ${escapeHtml(baseLabel)}</div>${escapeHtml(comment.text)}</div>`
          : "";
      element.innerHTML = head + exploredBlock(variation.moves[variation.index - 1]) + kept;
      return;
    }
    element.innerHTML = head;
    const rest = document.createElement("div");
    renderExplanation(rest, { ply, plies, analysis, analysing, comment, speech, download, ready });
    element.append(...rest.childNodes);
    return;
  }
  if (!analysis) {
    element.innerHTML = `<div class="line">${analysing ? "Analyse en cours…" : "Analyse indisponible."}</div>`;
    return;
  }
  const position = analysis.positions[ply];
  if (ply === 0) {
    element.innerHTML = `
      <div class="title">Position de départ</div>
      <div class="line">Évaluation : ${escapeHtml(position.eval)}</div>
      <div class="line">Meilleure suite : ${escapeHtml(position.best_line)}</div>`;
    return;
  }
  const p = plies[ply - 1];
  const m = analysis.moves[ply - 1];
  const number = `${p.move_number}${p.is_white ? "." : "..."}`;
  const sym = m.symbol ? `<span class="sym ${m.category}">${escapeHtml(m.symbol)}</span>` : "";
  const delta = m.win_after - m.win_before;
  const sign = delta >= 0 ? "+" : "−";
  const parts = [
    `<div class="title">${number} ${escapeHtml(p.san)}${sym} — ${escapeHtml(m.category_label)}</div>`,
    `<div class="line">Chances de gain : ${Math.round(m.win_before)} % → ${Math.round(m.win_after)} % (${sign}${Math.abs(Math.round(delta))})</div>`,
    `<div class="line">Précision du coup : ${Math.round(m.accuracy)} % · Évaluation : ${escapeHtml(position.eval)}</div>`,
  ];
  if (m.best_move_san !== p.san) {
    const before = analysis.positions[ply - 1];
    parts.push(`<div class="line">Meilleur coup : <b>${escapeHtml(m.best_move_san)}</b> (${escapeHtml(before.best_line)})</div>`);
  }
  if (m.missed === "missed_capture") {
    parts.push(
      `<div class="note missed_capture">◆ Prise manquée : ${escapeHtml(m.best_move_san)} gagnait ${materialName(m.best_gain)}.</div>`,
    );
  } else if (m.missed === "missed_opportunity") {
    const previous = analysis.moves[ply - 2];
    const fault = previous?.category === "blunder" ? "une gaffe" : "une erreur";
    parts.push(
      `<div class="note missed_opportunity">■ Occasion manquée : l'adversaire venait de faire ${fault}, ce coup ne l'a pas punie.</div>`,
    );
  }
  parts.push(coachBlock(comment, speech, download, ready));
  element.innerHTML = parts.join("");
}
