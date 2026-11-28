// Écran de partie : échiquier, barre d'évaluation, graphique, coups, explication et lecture.
// L'échiquier est toujours interactif (cases et coups validés par Python) : jouer un coup crée
// une variante depuis la position affichée ; échiquier libre depuis le départ (accueil).

import * as api from "./api.js";
import { createBoard } from "./board.js";
import { createChart } from "./chart.js";
import { createEvalBar } from "./evalbar.js";
import { renderExplanation } from "./explain.js";
import { accuracyClass, escapeHtml, longDate, percent, siteLabel, timeControl } from "./format.js";
import { accountColor } from "./home.js";
import { createMoveList } from "./moves.js";
import { playMove as playMoveSound } from "./sound.js";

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
  const board = createBoard($("board"), (uci) => playMove(uci));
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
    free: false, // échiquier libre (sans partie), depuis la position de départ
    freeAnalysis: null, // analyse de la position de départ de l'échiquier libre
    // Analyse en direct (Stockfish, temps limité) de la position affichée : dernier résultat
    // publié par Python (`state.live`) et FEN demandée.
    live: null,
    liveFen: null,
    // Variante explorée : { base: demi-coup de la partie, moves: [position + analysis], index }
    // (index 0 = position de la partie, index i = après le i-ème coup de la variante).
    variation: null,
    shownFen: null, // dernière position dessinée (son du coup quand elle change)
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
    const step = event.target.closest("[data-var-index]");
    if (step && state.variation) {
      showVariation(Number(step.dataset.varIndex));
      return;
    }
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
    if (state.variation) return; // pas de lecture automatique pendant une variante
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
    // Échiquier libre : seule la position de départ (ply 0) appartient à la « partie ».
    const analysis = state.free
      ? state.freeAnalysis && { positions: [state.freeAnalysis], moves: [] }
      : state.analysis;
    renderExplanation($("explain"), {
      ply: state.ply,
      plies: state.view.plies,
      analysis,
      analysing: state.analysing,
      variation: state.variation,
      comment: state.comments.get(state.ply) ?? null,
      ready: state.ready.has(state.ply),
      speech: state.speech.get(state.ply) ?? null,
      download: state.download,
    });
  }

  function positionAt(ply) {
    const v = state.view;
    const p = ply === 0 ? v.start : v.plies[ply - 1];
    return { fen: p.fen, lastMove: p.last_move ?? null, turn: p.turn, check: p.check, dests: p.dests };
  }

  /** Position affichée : celle de la variante si on y est, sinon celle de la partie. */
  function displayed() {
    const v = state.variation;
    if (v && v.index > 0) {
      const m = v.moves[v.index - 1];
      return { fen: m.fen, lastMove: m.last_move, turn: m.turn, check: m.check, dests: m.dests, analysis: m.analysis };
    }
    const analysis = state.free ? state.freeAnalysis : state.analysis?.positions[state.ply];
    return { ...positionAt(state.ply), analysis };
  }

  /** Échiquier, pièces déplaçables, flèches et barre d'évaluation de la position affichée. */
  function refreshBoard() {
    const shown = displayed();
    // « Poc » à chaque coup affiché : lecture (← →, clics) ou coup joué à la main. Pas à
    // l'ouverture d'une partie (`shownFen` remis à zéro), ni en tournant l'échiquier.
    if (state.shownFen !== null && shown.fen !== state.shownFen) playMoveSound();
    state.shownFen = shown.fen;
    board.show(shown, state.orientation);
    // Toujours interactif : attraper une pièce suffit pour explorer une variante.
    board.setMovable(shown.turn, shown.dests);
    $("back-to-game").classList.toggle("shown", Boolean(state.variation) && !state.free);
    // Résultat en direct s'il porte sur cette position, sinon l'analyse de la partie (p. 14).
    const view = state.live?.fen === shown.fen ? state.live.view : shown.analysis;
    board.setArrows(view?.arrows ?? []);
    if (view) evalBar.update(view.win_white, view.eval, state.orientation);
    else if (state.variation?.index > 0 || state.free) evalBar.pending();
    renderExplain();
    requestLive(shown.fen);
    renderLive();
  }

  /**
   * Lance l'analyse en direct de la position affichée (Python publie dans `state.live`). Après
   * l'analyse de la partie qu'on ouvre, pour ne pas lui disputer les cœurs.
   */
  function requestLive(fen) {
    if (fen === state.liveFen || (state.analysing && !state.free)) return;
    state.liveFen = fen;
    if (state.live?.fen !== fen) state.live = null;
    api.liveAnalyse(fen, state.view.chess960).catch((error) => {
      state.live = { fen, error: error?.message ?? String(error) };
      renderLive();
    });
  }

  /** Bloc « analyse en direct » : moteur, profondeur, vitesse, temps et les lignes. */
  function renderLive() {
    const element = $("live");
    const l = state.live;
    if (l?.error) {
      element.innerHTML = `<div class="live-head error">${escapeHtml(l.error)}</div>`;
      return;
    }
    if (!l) {
      const waiting = state.analysing && !state.free ? "après l'analyse de la partie" : "…";
      element.innerHTML = `<div class="live-head muted"><span class="spin">⟳</span> Analyse en direct ${waiting}</div>`;
      return;
    }
    if (!l.view.lines.length) {
      element.innerHTML = `<div class="live-head muted">Partie terminée dans cette position.</div>`;
      return;
    }
    const nps = l.nps ? ` · ${(l.nps / 1e6).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} Mn/s` : "";
    const time = l.done ? `${l.time_s} s` : `${Math.round(l.elapsed_s)} / ${l.time_s} s`;
    const icon = l.done ? "✓" : `<span class="spin">⟳</span>`;
    const lines = l.view.lines
      .map((line) => `<div class="live-line"><b>${escapeHtml(line.eval)}</b> ${escapeHtml(line.line)}</div>`)
      .join("");
    element.innerHTML = `<div class="live-head" title="Analyse en direct (réglages dans ⚙ Paramètres)">${icon}
      ${escapeHtml(l.engine)} · profondeur ${l.depth}${nps} · ${time}</div>${lines}`;
  }

  function goTo(ply) {
    if (!state.view) return;
    state.variation = null; // retour à la partie
    state.ply = Math.max(0, Math.min(ply, state.view.plies.length));
    refreshBoard();
    chart.setCurrent(state.ply);
    moveList.highlight(state.ply);
    state.visit += 1;
    scheduleArrival();
  }

  // --- Échiquier d'analyse ------------------------------------------------------------

  /** Affiche la position `index` de la variante (0 = position de la partie). */
  function showVariation(index) {
    const v = state.variation;
    if (!v) return;
    v.index = Math.max(0, Math.min(index, v.moves.length));
    refreshBoard();
  }

  /** Coup joué à la souris : validé par Python, puis la nouvelle position est analysée. */
  async function playMove(uci) {
    if (!state.view) return;
    const from = displayed();
    const token = state.token;
    let ply;
    try {
      ply = await api.exploreMove(from.fen, uci, state.view.chess960);
    } catch (error) {
      if (token !== state.token) return;
      status(error?.message ?? String(error), true);
      refreshBoard(); // remet la pièce à sa place
      return;
    }
    if (token !== state.token) return;
    if (!state.variation) state.variation = { base: state.ply, moves: [], index: 0 };
    const v = state.variation;
    const entry = { ...ply, analysis: null };
    v.moves = [...v.moves.slice(0, v.index), entry]; // nouvelle branche après la position affichée
    v.index = v.moves.length;
    refreshBoard(); // l'analyse en direct de la nouvelle position démarre
  }

  // Pendant une variante : bouton « ↩ Retour à la partie » (repère qu'on a quitté la partie).
  $("back-to-game").addEventListener("click", () => {
    if (state.variation) goTo(state.variation.base);
  });

  /** Réinitialise l'écran avant d'ouvrir une partie ou l'échiquier libre ; renvoie le jeton. */
  function reset() {
    stopSpeech();
    const token = ++state.token;
    state.analysis = null;
    state.freeAnalysis = null;
    state.variation = null;
    state.ply = 0;
    state.shownFen = null;
    state.live = null;
    state.liveFen = null;
    board.clearAnnotations(); // flèches et cases dessinées à la main : propres à la partie
    state.comments.clear();
    state.speech.clear();
    state.prepared = new Set();
    state.ready = new Set();
    clearTimeout(state.autoTimer);
    api.stopComments().catch(() => {}); // préparation de la partie précédente
    return token;
  }

  function playerLine(color) {
    const m = state.view.meta;
    const elo = m[`${color}_elo`] ? `<span class="elo">${m[`${color}_elo`]}</span>` : "";
    return `<span><span class="color-dot ${color}"></span>${escapeHtml(m[color])}${elo}</span>`;
  }

  function renderPlayers() {
    if (state.free) {
      $("player-top").innerHTML = "";
      $("player-bottom").innerHTML = "";
      return;
    }
    const bottom = state.orientation;
    const top = bottom === "white" ? "black" : "white";
    $("player-top").innerHTML = playerLine(top);
    $("player-bottom").innerHTML = playerLine(bottom);
  }

  function renderHeader() {
    $("game").classList.toggle("free", state.free);
    if (state.free) {
      $("game-title").innerHTML =
        `Échiquier libre <span class="muted">déplace les pièces : les deux meilleurs coups s'affichent après chaque coup</span>`;
      $("opening").textContent = "";
      $("result-line").textContent = "";
      return;
    }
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
    if (state.free) {
      $("sides").innerHTML = "";
      return;
    }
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
        if (state.variation) {
          refreshBoard(); // variante commencée pendant l'analyse : gardée
          chart.setCurrent(state.ply);
          moveList.highlight(state.ply);
        } else {
          goTo(state.ply);
        }
      }
    }
  }

  return {
    async open(meta, accounts) {
      const token = reset();
      const view = await api.openGame(meta.site, meta.game_id, null);
      if (token !== state.token) return;
      state.free = false;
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
    /** Échiquier libre : position de départ, pièces déplaçables, sans partie. */
    async openFree() {
      const token = reset();
      const start = await api.startPosition();
      if (token !== state.token) return;
      state.free = true;
      state.view = { meta: null, start, plies: [], orientation: "white", chess960: false, termination: null };
      state.myColor = null;
      state.orientation = "white";
      state.analysing = true;
      renderHeader();
      renderPlayers();
      renderSides();
      moveList.render([]);
      chart.clear();
      evalBar.pending();
      goTo(0); // l'analyse en direct de la position de départ démarre
    },
    /** Analyse en direct publiée par Python (à chaque profondeur, puis le résultat final). */
    onLive(value) {
      if (!state.view || !value) return;
      if (value.error) {
        state.live = { fen: state.liveFen, error: value.error };
        renderLive();
        return;
      }
      const shown = displayed();
      if (value.fen !== shown.fen) return; // position quittée entre-temps
      state.live = value;
      const v = state.variation;
      if (v && v.index > 0) v.moves[v.index - 1].analysis = value.view; // gardé dans la variante
      else if (state.free) {
        state.freeAnalysis = value.view;
        state.analysing = false;
      }
      board.setArrows(value.view.arrows);
      evalBar.update(value.view.win_white, value.view.eval, state.orientation);
      renderExplain();
      renderLive();
    },
    /** Échap : sort de la variante (retour à la partie) ; `false` s'il n'y en avait pas. */
    escape() {
      if (!state.variation) return false;
      goTo(state.variation.base);
      return true;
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
      api.liveStop().catch(() => {}); // Stockfish au repos sur la liste des parties
      state.liveFen = null;
      state.live = null;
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
     * à jour ; "speech" (moteur, voix) : seul l'audio est à refaire ; "live" : analyse en
     * direct relancée avec les nouveaux réglages.
     */
    settingsChanged(kind = "coach") {
      if (kind === "live") {
        // Nouveaux réglages de l'analyse en direct : la position affichée est relancée.
        state.liveFen = null;
        state.live = null;
        if (state.view) refreshBoard();
        return;
      }
      stopSpeech();
      state.speech.clear();
      if (kind === "coach") state.comments.clear();
      if (state.view) renderExplain();
    },
    actions: {
      first: () => goTo(0),
      // Dans une variante : ← / → la parcourent ; ← depuis son début revient dans la partie.
      prev: () => {
        const v = state.variation;
        if (v && v.index > 0) showVariation(v.index - 1);
        else goTo(state.ply - 1);
      },
      next: () => {
        const v = state.variation;
        if (v) showVariation(v.index + 1);
        else goTo(state.ply + 1);
      },
      last: () => goTo(state.view ? state.view.plies.length : 0),
      flip: () => {
        if (!state.view) return;
        state.orientation = state.orientation === "white" ? "black" : "white";
        renderPlayers();
        refreshBoard(); // la variante affichée est gardée
      },
    },
  };
}
