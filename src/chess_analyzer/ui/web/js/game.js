// Écran de partie : échiquier, barre d'évaluation, graphique, coups et explication.

import * as api from "./api.js";
import { createBoard } from "./board.js";
import { createChart } from "./chart.js";
import { createEvalBar } from "./evalbar.js";
import { renderExplanation } from "./explain.js";
import { accuracyClass, escapeHtml, longDate, percent, siteLabel, timeControl } from "./format.js";
import { accountColor } from "./home.js";
import { createMoveList } from "./moves.js";

const $ = (id) => document.getElementById(id);

const SIDE_CHIPS = [
  { key: "brilliant", symbol: "!!", label: "Brillants", from: "counts" },
  { key: "great", symbol: "!", label: "Très bons coups", from: "counts" },
  { key: "inaccuracy", symbol: "?!", label: "Imprécisions", from: "counts" },
  { key: "mistake", symbol: "?", label: "Erreurs", from: "counts" },
  { key: "blunder", symbol: "??", label: "Gaffes", from: "counts" },
  { key: "missed_capture", symbol: "◆", label: "Prises manquées", from: "missed" },
  { key: "missed_opportunity", symbol: "■", label: "Occasions manquées", from: "missed" },
];

export function createGameScreen({ status }) {
  const board = createBoard($("board"));
  const evalBar = createEvalBar($("evalbar"));
  const chart = createChart($("chart"), (ply) => goTo(ply));
  const moveList = createMoveList($("moves"), (ply) => goTo(ply));

  const state = {
    view: null, // positions et coups (game_view)
    analysis: null, // analyse (analysis_view), quand elle est prête
    analysing: false,
    ply: 0,
    orientation: "white",
    token: 0, // ignore les résultats d'une partie fermée entre-temps
    comments: new Map(), // demi-coup → { status, text, provider_label, duration_s }
  };

  // Bouton « Commentaire » du panneau d'explication (délégation : le panneau est redessiné).
  $("explain").addEventListener("click", (event) => {
    if (event.target.closest('[data-action="comment"]')) requestComment(state.ply);
  });

  async function requestComment(ply) {
    const meta = state.view?.meta;
    if (!meta || !state.analysis || ply === 0) return;
    const token = state.token;
    state.comments.set(ply, { status: "loading" });
    renderExplain();
    try {
      const result = await api.comment(meta.site, meta.game_id, ply);
      if (token !== state.token) return;
      state.comments.set(ply, { status: "done", ...result });
    } catch (error) {
      if (token !== state.token) return;
      state.comments.set(ply, { status: "error", text: error?.message ?? String(error) });
    }
    if (state.ply === ply) renderExplain();
  }

  function renderExplain() {
    renderExplanation($("explain"), {
      ply: state.ply,
      plies: state.view.plies,
      analysis: state.analysis,
      analysing: state.analysing,
      comment: state.comments.get(state.ply) ?? null,
    });
  }

  function positionAt(ply) {
    const v = state.view;
    if (ply === 0) return { fen: v.start.fen, lastMove: null, turn: v.start.turn, check: v.start.check };
    const p = v.plies[ply - 1];
    return { fen: p.fen, lastMove: p.last_move, turn: p.turn, check: p.check };
  }

  function goTo(ply) {
    if (!state.view) return;
    state.ply = Math.max(0, Math.min(ply, state.view.plies.length));
    board.show(positionAt(state.ply), state.orientation);
    const position = state.analysis?.positions[state.ply];
    board.setArrows(position?.arrows ?? []);
    if (position) evalBar.update(position.win_white, position.eval, state.orientation);
    chart.setCurrent(state.ply);
    moveList.highlight(state.ply);
    renderExplain();
  }

  function playerLine(color) {
    const m = state.view.meta;
    const elo = m[`${color}_elo`] ? `<span class="elo">${m[`${color}_elo`]}</span>` : "";
    return `<span><span class="color-dot ${color}"></span>${escapeHtml(m[color])}${elo}</span>`;
  }

  function renderPlayers() {
    const bottom = state.orientation;
    const top = bottom === "white" ? "black" : "white";
    $("player-top").innerHTML = playerLine(top);
    $("player-bottom").innerHTML = playerLine(bottom);
  }

  function renderHeader() {
    const m = state.view.meta;
    const elo = (c) => (m[`${c}_elo`] ? ` (${m[`${c}_elo`]})` : "");
    $("game-title").innerHTML =
      `<span class="color-dot white"></span>${escapeHtml(m.white)}${elo("white")} – ` +
      `<span class="color-dot black"></span>${escapeHtml(m.black)}${elo("black")} ` +
      `<b>${escapeHtml(m.result)}</b>` +
      `<span class="muted">${siteLabel(m.site)} · ${timeControl(m.time_control)} · ${longDate(m.date)}</span>`;
    $("opening").textContent = [m.eco, m.opening].filter(Boolean).join(" · ") || "Ouverture inconnue";
    const termination = state.view.termination ? ` — ${state.view.termination}` : "";
    $("result-line").textContent = `${m.result}${termination}`;
  }

  function renderSides() {
    const m = state.view.meta;
    const a = state.analysis;
    $("sides").innerHTML = ["white", "black"]
      .map((color) => {
        const side = a?.[color];
        const chips = side
          ? SIDE_CHIPS.map(({ key, symbol, label, from }) => {
              const n = side[from][key] ?? 0;
              return `<span class="chip ${n ? key : "zero"}" title="${label}">${n}${symbol}</span>`;
            }).join("")
          : `<span class="pending">${state.analysing ? "analyse…" : "—"}</span>`;
        const acpl = side?.acpl != null ? `perte moyenne ${side.acpl} cp` : "";
        return `<div class="side">
          <span class="name"><span class="color-dot ${color}"></span>${escapeHtml(m[color])}</span>
          <span class="big acc ${accuracyClass(side?.accuracy)}">${percent(side?.accuracy)}</span>
          <span class="details small">${chips} <span class="muted">${acpl}</span></span>
        </div>`;
      })
      .join("");
  }

  async function analyse(meta, token) {
    state.analysing = true;
    try {
      const result = await api.analyseGame(meta.site, meta.game_id);
      if (token !== state.token || !result) return; // une autre partie a été ouverte
      state.analysis = result;
      chart.render(state.view.plies, result);
      moveList.render(state.view.plies, result.moves);
      status(`Analyse terminée (${result.engine}, profondeur ${result.depth}).`);
    } catch (error) {
      if (token !== state.token) return;
      status(`Analyse impossible : ${error?.message ?? error}`, true);
    } finally {
      if (token === state.token) {
        state.analysing = false;
        renderSides();
        goTo(state.ply);
      }
    }
  }

  return {
    async open(meta, accounts) {
      const token = ++state.token;
      state.analysis = null;
      state.comments.clear();
      const view = await api.openGame(meta.site, meta.game_id, null);
      if (token !== state.token) return;
      state.view = view;
      const mine = accountColor(view.meta, accounts);
      state.orientation = mine ? mine.color : view.orientation;
      renderHeader();
      renderPlayers();
      moveList.render(view.plies);
      chart.clear();
      evalBar.pending();
      state.analysing = true;
      renderSides();
      goTo(0);
      analyse(meta, token);
    },
    /** Progression publiée par Python pendant l'analyse prioritaire. */
    onProgress(value) {
      const m = state.view?.meta;
      if (!m || value.site !== m.site || value.game_id !== m.game_id || !state.analysing) return;
      status(`Analyse : ${value.done}/${value.total} positions…`);
    },
    /** À appeler quand l'écran devient visible (tailles recalculées). */
    shown() {
      chart.resize();
      board.redraw();
    },
    close() {
      state.token += 1; // ignore l'analyse en cours
    },
    /** Paramètres modifiés (style, clés) : les commentaires affichés ne sont plus à jour. */
    settingsChanged() {
      state.comments.clear();
      if (state.view) renderExplain();
    },
    actions: {
      first: () => goTo(0),
      prev: () => goTo(state.ply - 1),
      next: () => goTo(state.ply + 1),
      last: () => goTo(state.view ? state.view.plies.length : 0),
      flip: () => {
        if (!state.view) return;
        state.orientation = state.orientation === "white" ? "black" : "white";
        renderPlayers();
        goTo(state.ply);
      },
    },
  };
}
