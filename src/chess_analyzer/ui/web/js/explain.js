// Panneau d'explication du coup affiché (les faits du moteur ; le commentaire LLM viendra plus tard).

import { escapeHtml, materialName } from "./format.js";

/** `comment` : { status: "loading" | "done" | "error", text, provider_label, duration_s } ou null. */
function coachBlock(comment) {
  const button = `<button type="button" data-action="comment" title="Explication du coup par le coach (LLM)">💬 Commentaire</button>`;
  if (!comment) return button;
  if (comment.status === "loading") return `<div class="coach loading">Le coach réfléchit…</div>`;
  if (comment.status === "error") {
    return `<div class="coach error">${escapeHtml(comment.text)}</div>${button}`;
  }
  const seconds = comment.duration_s.toLocaleString("fr-FR", { maximumFractionDigits: 1 });
  return `<div class="coach">${escapeHtml(comment.text)}
    <div class="source">${escapeHtml(comment.provider_label)} · ${seconds} s</div></div>`;
}

export function renderExplanation(element, { ply, plies, analysis, analysing, comment = null }) {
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
  parts.push(coachBlock(comment));
  element.innerHTML = parts.join("");
}
