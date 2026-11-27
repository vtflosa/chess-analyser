// Écran de partie : échiquier, barre d'évaluation, graphique, coups, explication et lecture.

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
    speech: new Map(), // demi-coup → { status, audio, note, error }
    playing: null, // demi-coup en cours de lecture
    download: null, // { voice, received, total } pendant le téléchargement d'une voix
    myColor: null, // couleur du compte dans cette partie (ses fautes sont préparées)
    prepared: new Set(), // demi-coups dont le commentaire est préparé en tâche de fond
    ready: new Set(), // … et déjà prêts (commentaire + voix)
    autoTimer: null,
    visit: 0, // +1 à chaque arrivée sur un coup (goTo)
    handledVisit: -1, // arrivée déjà traitée (commentaire affiché / lu une seule fois)
  };

  // En arrivant sur une de ses fautes : commentaire affiché et lu, après un court arrêt sur
  // le coup (pas de rafale d'appels en défilant avec ← →).
  const AUTO_DELAY_MS = 300;

  // Un seul lecteur : une nouvelle lecture coupe la précédente.
  const player = new Audio();
  player.addEventListener("ended", () => setPlaying(null));
  player.addEventListener("error", () => {
    if (state.playing === null) return;
    state.speech.set(state.playing, { status: "error", error: "Lecture audio impossible" });
    setPlaying(null);
  });

  // Boutons du panneau d'explication (délégation : le panneau est redessiné).
  $("explain").addEventListener("click", (event) => {
    const action = event.target.closest("[data-action]")?.dataset.action;
    if (action === "comment") requestComment(state.ply);
    else if (action === "speak") speak(state.ply);
    else if (action === "stop-speech") stopSpeech();
  });

  function setPlaying(ply) {
    const previous = state.playing;
    if (previous !== null && state.speech.get(previous)?.status === "playing") {
      state.speech.set(previous, { ...state.speech.get(previous), status: "ready" });
    }
    state.playing = ply;
    if (ply !== null) state.speech.set(ply, { ...state.speech.get(ply), status: "playing" });
    if (state.view && (previous === state.ply || ply === state.ply)) renderExplain();
  }

  function stopSpeech() {
    player.pause();
    setPlaying(null);
  }

  /** Lit le commentaire du demi-coup (audio demandé à Python une fois, puis gardé). */
  async function speak(ply) {
    const meta = state.view?.meta;
    if (!meta || state.comments.get(ply)?.status !== "done") return;
    stopSpeech();
    const token = state.token;
    let entry = state.speech.get(ply);
    if (!entry?.audio) {
      state.speech.set(ply, { status: "loading" });
      if (state.ply === ply) renderExplain();
      try {
        const result = await api.speak(meta.site, meta.game_id, ply, viewerColor());
        if (token !== state.token) return;
        entry = { status: "ready", audio: result.audio, note: result.note };
      } catch (error) {
        if (token !== state.token) return;
        state.speech.set(ply, { status: "error", error: error?.message ?? String(error) });
        if (state.ply === ply) renderExplain();
        return;
      }
      state.speech.set(ply, entry);
    }
    player.src = entry.audio;
    setPlaying(ply);
    try {
      await player.play();
    } catch (error) {
      if (token !== state.token || state.playing !== ply) return;
      state.speech.set(ply, { ...entry, status: "error", error: `Lecture audio impossible : ${error?.message ?? error}` });
      setPlaying(null);
    }
  }

  async function autoplayEnabled() {
    try {
      return (await api.getSettings()).speech?.autoplay ?? false;
    } catch {
      return false;
    }
  }

  /** Couleur du joueur à qui le coach parle : celle du compte, sinon celle d'en bas. */
  const viewerColor = () => state.myColor ?? state.orientation;

  /** Après l'analyse : préparation (Python, tâche de fond) des fautes du joueur. */
  async function prepareComments(meta, token) {
    try {
      const { plies } = await api.prepareComments(meta.site, meta.game_id, viewerColor());
      if (token !== state.token) return;
      state.prepared = new Set(plies);
      renderExplain();
      scheduleArrival();
    } catch {
      // préparation impossible (pas de coach) : le bouton 💬 reste disponible
    }
  }

  function scheduleArrival() {
    clearTimeout(state.autoTimer);
    const { ply, visit } = state;
    if (!state.prepared.has(ply) || state.handledVisit === visit) return;
    state.autoTimer = setTimeout(() => arrive(ply, visit), AUTO_DELAY_MS);
  }

  /**
   * Sur une faute préparée, une fois par arrivée : affiche le commentaire (prioritaire
   * s'il n'est pas prêt) et le lit.
   */
  async function arrive(ply, visit) {
    if (state.visit !== visit || state.handledVisit === visit) return;
    state.handledVisit = visit;
    const shown = state.comments.get(ply);
    if (shown?.status === "loading") return;
    if (shown?.status === "done") {
      if (state.playing !== ply && (await autoplayEnabled()) && state.visit === visit) speak(ply);
      return;
    }
    requestComment(ply); // instantané si prêt ; sinon passe avant la tâche de fond
  }

  async function requestComment(ply) {
    const meta = state.view?.meta;
    if (!meta || !state.analysis || ply === 0) return;
    const token = state.token;
    stopSpeech();
    state.comments.set(ply, { status: "loading" });
    state.speech.delete(ply);
    renderExplain();
    try {
      const result = await api.comment(meta.site, meta.game_id, ply, viewerColor());
      if (token !== state.token) return;
      state.comments.set(ply, { status: "done", ...result });
    } catch (error) {
      if (token !== state.token) return;
      state.comments.set(ply, { status: "error", text: error?.message ?? String(error) });
    }
    if (state.ply === ply) renderExplain();
    if (state.comments.get(ply).status === "done" && (await autoplayEnabled()) && token === state.token) {
      speak(ply);
    }
  }

  function renderExplain() {
    renderExplanation($("explain"), {
      ply: state.ply,
      plies: state.view.plies,
      analysis: state.analysis,
      analysing: state.analysing,
      comment: state.comments.get(state.ply) ?? null,
      ready: state.ready.has(state.ply),
      speech: state.speech.get(state.ply) ?? null,
      download: state.download,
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
    state.visit += 1;
    scheduleArrival();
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
      prepareComments(meta, token);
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
      stopSpeech();
      const token = ++state.token;
      state.analysis = null;
      state.comments.clear();
      state.speech.clear();
      state.prepared = new Set();
      state.ready = new Set();
      clearTimeout(state.autoTimer);
      api.stopComments().catch(() => {}); // préparation de la partie précédente
      const view = await api.openGame(meta.site, meta.game_id, null);
      if (token !== state.token) return;
      state.view = view;
      const mine = accountColor(view.meta, accounts);
      state.myColor = mine?.color ?? null;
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
      status(`Analyse : ${value.done}/${value.total} positions…`, false, value.total ? value.done / value.total : 0);
    },
    /** À appeler quand l'écran devient visible (tailles recalculées). */
    shown() {
      chart.resize();
      board.redraw();
    },
    close() {
      stopSpeech();
      clearTimeout(state.autoTimer);
      api.stopComments().catch(() => {}); // plus d'appels au LLM pour une partie quittée
      state.token += 1; // ignore l'analyse en cours
    },
    /** Progression de la préparation des commentaires (publiée par Python). */
    onComments(value) {
      const m = state.view?.meta;
      if (!m || value.site !== m.site || value.game_id !== m.game_id) return;
      state.ready = new Set(value.ready);
      if (value.error) status(`Préparation des commentaires arrêtée : ${value.error}`, true);
      renderExplain();
      scheduleArrival(); // sans effet si l'arrivée sur ce coup a déjà été traitée
    },
    /** Téléchargement d'une voix (publié par Python pendant `speak`). */
    onSpeech(value) {
      state.download = value?.status === "downloading" ? value : null;
      const shown = state.speech.get(state.ply);
      if (state.view && shown?.status === "loading") renderExplain();
    },
    /**
     * Paramètres modifiés. `kind` = "coach" (style, clés) : les commentaires ne sont plus
     * à jour ; "speech" (moteur, voix) : seul l'audio est à refaire.
     */
    settingsChanged(kind = "coach") {
      stopSpeech();
      state.speech.clear();
      if (kind === "coach") state.comments.clear();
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
