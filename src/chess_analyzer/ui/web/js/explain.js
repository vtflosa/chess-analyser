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

export function renderExplanation(
  element,
  { ply, plies, analysis, analysing, comment = null, speech = null, download = null, ready = false },
) {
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
