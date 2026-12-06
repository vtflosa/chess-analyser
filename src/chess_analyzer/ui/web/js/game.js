// Écran de partie : échiquier, barre d'évaluation, graphique, coups, explication et lecture.
// L'échiquier est toujours interactif (cases et coups validés par Python) : jouer un coup crée
// une variante depuis la position affichée, montrée en branche dans la liste des coups, comme
// « 💡 Expliquer » et « ★ Meilleur » ; échiquier libre depuis le départ (accueil). Affichage de
// la revue de Chess.com : cases et icône de la catégorie, flèches de l'entraîneur, bilan.

import * as api from "./api.js";
import { createBoard } from "./board.js";
import { createChart } from "./chart.js";
import { createEvalBar } from "./evalbar.js";
import { renderExplanation } from "./explain.js";
import { escapeHtml, longDate, siteLabel, timeControl } from "./format.js";
import { accountColor } from "./home.js";
import { CATEGORY_COLORS, CATEGORY_LABELS, categoryIcon } from "./icons.js";
import { createMoveList } from "./moves.js";
import { playMove as playMoveSound } from "./sound.js";

const $ = (id) => document.getElementById(id);

// Bilan : catégories dans l'ordre de Chess.com ; « Forcé » seulement s'il y en a.
const REVIEW_CATEGORIES = [
  "brilliant",
  "great",
  "best",
  "excellent",
  "good",
  "book",
  "inaccuracy",
  "mistake",
  "miss",
  "blunder",
];
const PHASES = ["opening", "middlegame", "endgame"];

/** Précision avec une décimale, à la française : « 92,4 ». */
const oneDecimal = (value) =>
  value == null ? "…" : value.toLocaleString("fr-FR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

export function createGameScreen({ status }) {
  // Promotion annulée : la pièce revient à sa place (position redessinée).
  const board = createBoard($("board"), (uci) => playMove(uci), () => refreshBoard());
  const evalBar = createEvalBar($("evalbar"));
  const chart = createChart($("chart"), (ply) => goTo(ply));
  const moveList = createMoveList(
    $("moves"),
    (ply) => goTo(ply),
    (index) => showVariation(index),
  );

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
    // Variante explorée : { base: demi-coup de la partie, moves: [position + analysis], index,
    // returnTo } (index 0 = position de la partie, index i = après le i-ème coup de la variante ;
    // `returnTo` : coup de la partie où revenir en la quittant).
    variation: null,
    // Flèches sur l'échiquier (⚙ Paramètres) : coach+best | best | coach | none.
    arrowsMode: "coach+best",
    // Lecture automatique (⚙ Paramètres), gardée ici : la relire à chaque coup prenait 0,1 à
    // 1,5 s avant la voix (appel à Python pendant que Stockfish occupe le processeur).
    autoplay: false,
    shownFen: null, // dernière position dessinée (son du coup quand elle change)
  };

  // En arrivant sur un coup (du joueur ou de son adversaire) : commentaire affiché et lu, après
  // un court arrêt sur le coup (pas de rafale d'appels en défilant avec ← →).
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
    if (action === "comment") requestComment(state.ply, true); // clic : retente l'IA si repli
    else if (action === "explain") explainBranch();
    else if (action === "best") bestBranch();
  });

  function setPlaying(ply) {
    const previous = state.playing;
    if (previous !== null && state.speech.get(previous)?.status === "playing") {
      state.speech.set(previous, { ...state.speech.get(previous), status: "ready" });
    }
    state.playing = ply;
    if (ply !== null) state.speech.set(ply, { ...state.speech.get(ply), status: "playing" });
    if (state.view && (previous === state.ply || ply === state.ply)) renderExplain();
    renderListen(); // la lecture d'un autre coup qui se termine repasse aussi sur « Écouter »
  }

  /**
   * Bouton sous l'échiquier, à droite des flèches (choix de Florian, 05/12/2026) : « ⏹ Stop »
   * dès qu'une lecture est en cours, quel que soit le coup ; sinon « 🔊 Écouter » le commentaire
   * du coup affiché, grisé hors d'un coup de la partie et pendant la préparation de ce coup.
   */
  function renderListen() {
    const button = $("listen-button");
    const playing = state.playing !== null;
    const busy =
      state.comments.get(state.ply)?.status === "loading" ||
      state.speech.get(state.ply)?.status === "loading";
    const usable =
      Boolean(state.view?.meta) && !state.free && Boolean(state.analysis) && state.ply > 0 && !state.variation;
    button.disabled = !playing && (!usable || busy);
    button.classList.toggle("playing", playing);
    button.querySelector(".icon").textContent = playing ? "⏹" : "🔊";
    button.querySelector(".label").textContent = playing ? "Stop" : "Écouter";
    button.title = playing
      ? "Arrêter la lecture"
      : busy
        ? "Préparation du commentaire ou de sa voix…"
        : "Lire le commentaire du coup à voix haute";
  }

  /** Clic sur le bouton : arrête la lecture, ou lit le commentaire du coup (demandé s'il manque). */
  function listen() {
    if (state.playing !== null) {
      stopSpeech();
      return;
    }
    const status = state.comments.get(state.ply)?.status;
    if (status === "done") speak(state.ply);
    else if (status !== "loading") requestComment(state.ply, false, true);
  }

  function stopSpeech() {
    player.pause();
    setPlaying(null);
  }

  /**
   * Est-on toujours sur ce coup ? Un commentaire (4 s) ou une voix qui arrive après l'avoir quitté
   * n'est pas lu : il se lisait sur un autre coup, en coupant la lecture de celui-ci.
   */
  const stillOn = (ply) => state.ply === ply && !state.variation;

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
        if (state.playing === ply) return; // même lecture lancée entre-temps
        entry = { status: "ready", audio: result.audio, note: result.note };
        if (!stillOn(ply)) {
          state.speech.set(ply, entry); // prête pour le retour sur ce coup
          return;
        }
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

  /** Couleur du joueur à qui le coach parle : celle du compte, sinon celle d'en bas. */
  const viewerColor = () => state.myColor ?? state.orientation;

  /**
   * Après l'analyse : préparation (Python, tâche de fond) du commentaire et de la voix de
   * **chacun des coups**, ceux du joueur et ceux de son adversaire (« Ton adversaire… »), lus
   * en arrivant dessus.
   */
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
   * Sur un coup préparé, une fois par arrivée : affiche le commentaire (prioritaire s'il n'est
   * pas prêt) et le lit (phrase du coup, ou commentaire de l'IA sur une faute).
   */
  function arrive(ply, visit) {
    if (state.visit !== visit || state.handledVisit === visit) return;
    state.handledVisit = visit;
    const shown = state.comments.get(ply);
    if (shown?.status === "loading") return;
    if (shown?.status === "done") {
      if (state.playing !== ply && state.autoplay) speak(ply);
      return;
    }
    requestComment(ply); // instantané si prêt ; sinon passe avant la tâche de fond
  }

  /** `speakAfter` : lu même sans lecture automatique (bouton « 🔊 Écouter »). */
  async function requestComment(ply, retry = false, speakAfter = false) {
    const meta = state.view?.meta;
    if (!meta || !state.analysis || ply === 0) return;
    const token = state.token;
    const wantsVoice = speakAfter || state.autoplay;
    stopSpeech();
    state.comments.set(ply, { status: "loading" });
    state.speech.delete(ply);
    renderExplain();
    // Commentaire et voix déjà prêts côté Python (tâche de fond) : les deux sont demandés en
    // même temps au lieu de l'un après l'autre. La voix ne crée jamais de commentaire (Python
    // refuse un coup sans commentaire) : au pire, elle est redemandée ensuite par `speak`.
    const voice = wantsVoice && !retry && state.ready.has(ply) ? fetchVoice(meta, ply) : null;
    try {
      const result = await api.comment(meta.site, meta.game_id, ply, viewerColor(), retry);
      if (token !== state.token) return;
      state.comments.set(ply, { status: "done", ...result });
    } catch (error) {
      if (token !== state.token) return;
      state.comments.set(ply, { status: "error", text: error?.message ?? String(error) });
    }
    if (state.comments.get(ply)?.status !== "done" || !wantsVoice) {
      if (state.ply === ply) renderExplain();
      return;
    }
    if (voice) {
      const waiting = { status: "loading" }; // texte affiché, voix pas encore arrivée
      state.speech.set(ply, waiting);
      if (state.ply === ply) renderExplain();
      const entry = await voice;
      // Remplacée entre-temps (retour sur le coup : `speak` l'a redemandée ; voix changée) ?
      if (token !== state.token || state.speech.get(ply) !== waiting) return;
      if (entry) state.speech.set(ply, entry); // gardée aussi pour le retour sur ce coup
      else state.speech.delete(ply); // échec : `speak` la redemande et dit pourquoi
    } else if (state.ply === ply) {
      renderExplain();
    }
    if (token === state.token && stillOn(ply)) speak(ply);
  }

  /** Voix du commentaire d'un coup prêt : `{ status: "ready", audio, note }`, `null` si échec. */
  async function fetchVoice(meta, ply) {
    try {
      const result = await api.speak(meta.site, meta.game_id, ply, viewerColor());
      return { status: "ready", audio: result.audio, note: result.note };
    } catch {
      return null;
    }
  }

  function renderExplain() {
    // Échiquier libre : seule la position de départ (ply 0) appartient à la « partie ».
    const analysis = state.free
      ? state.freeAnalysis && { positions: [state.freeAnalysis], moves: [] }
      : state.analysis;
    // Dans une branche, le commentaire gardé est celui du coup d'où elle a été ouverte.
    const v = state.variation;
    const commentPly = v?.index > 0 ? (v.returnTo ?? state.ply) : state.ply;
    renderExplanation($("explain"), {
      ply: state.ply,
      commentPly,
      plies: state.view.plies,
      analysis,
      analysing: state.analysing,
      variation: state.variation,
      free: state.free,
      comment: state.comments.get(commentPly) ?? null,
      ready: state.ready.has(state.ply),
      speech: state.speech.get(state.ply) ?? null,
      download: state.download,
      viewer: viewerColor(),
      opening: state.view.meta?.opening ?? null,
    });
    renderListen();
    moveList.settle();
  }

  function positionAt(ply) {
    const v = state.view;
    const p = ply === 0 ? v.start : v.plies[ply - 1];
    return {
      fen: p.fen,
      lastMove: p.last_move ?? null,
      turn: p.turn,
      check: p.check,
      dests: p.dests,
      promotions: p.promotions ?? [],
      material: p.material ?? null,
    };
  }

  /** Position affichée : celle de la variante si on y est, sinon celle de la partie. */
  function displayed() {
    const v = state.variation;
    if (v && v.index > 0) {
      const m = v.moves[v.index - 1];
      return {
        fen: m.fen,
        lastMove: m.last_move,
        turn: m.turn,
        check: m.check,
        dests: m.dests,
        promotions: m.promotions ?? [],
        material: m.material ?? null,
        analysis: m.analysis,
      };
    }
    const analysis = state.free ? state.freeAnalysis : state.analysis?.positions[state.ply];
    return { ...positionAt(state.ply), analysis };
  }

  const showsBest = () => state.arrowsMode === "coach+best" || state.arrowsMode === "best";
  const showsCoach = () => state.arrowsMode === "coach+best" || state.arrowsMode === "coach";

  /** Coup de la partie affiché (avec son analyse), ou null : départ, variante, échiquier libre. */
  function shownGameMove() {
    if (state.free || state.ply === 0 || state.variation?.index > 0) return null;
    return state.analysis?.moves[state.ply - 1] ?? null;
  }

  /** Le coup est-il celui du joueur qui regarde (le compte, sinon le camp du bas) ? */
  const isViewerMove = (move) => move.is_white === (viewerColor() === "white");

  /** Après une faute, l'entraîneur montre le coup qu'il fallait jouer et la réponse adverse. */
  const isFault = (move) => move?.coach_arrows.some((a) => a.color === "green" || a.color === "reply");

  /**
   * Flèches de l'entraîneur à dessiner. La réponse adverse (`reply`) est rouge si la faute est
   * celle du joueur qui regarde (la menace qui le punit), bleue sinon (sa chance), comme Chess.com.
   */
  function coachArrowsOf(move) {
    if (!move || !showsCoach()) return [];
    const reply = isViewerMove(move) ? "red" : "blue";
    return move.coach_arrows.map((a) => (a.color === "reply" ? { ...a, color: reply } : a));
  }

  /**
   * Flèches de Stockfish (meilleurs coups de la position affichée). Sur une faute, avec les
   * flèches de l'entraîneur, elles sont masquées : vert et réponse les remplacent (Chess.com).
   */
  function engineArrows(view) {
    if (!showsBest()) return [];
    if (showsCoach() && isFault(shownGameMove())) return [];
    return view?.arrows ?? [];
  }

  /** Échiquier, pièces déplaçables, flèches et barre d'évaluation de la position affichée. */
  function refreshBoard() {
    const shown = displayed();
    // « Poc » à chaque coup affiché : lecture (← →, clics) ou coup joué à la main. Pas à
    // l'ouverture d'une partie (`shownFen` remis à zéro), ni en tournant l'échiquier.
    if (state.shownFen !== null && shown.fen !== state.shownFen) playMoveSound();
    state.shownFen = shown.fen;
    // Coup de la partie : cases et icône de sa catégorie, flèches de l'entraîneur (pas dans une
    // variante ni sur l'échiquier libre).
    const move = shownGameMove();
    board.show(shown, state.orientation, move?.category ?? null);
    const glyph = move && shown.lastMove ? { square: shown.lastMove[1], category: move.category } : null;
    board.setCoach(coachArrowsOf(move), glyph);
    // Toujours interactif : attraper une pièce suffit pour explorer une variante.
    board.setMovable(shown.turn, shown.dests, shown.promotions);
    $("game").classList.toggle("in-variation", Boolean(state.variation) && !state.free);
    // Résultat en direct s'il porte sur cette position, sinon l'analyse de la partie (p. 14).
    const view = state.live?.fen === shown.fen ? state.live.view : shown.analysis;
    board.setArrows(engineArrows(view));
    if (view) evalBar.update(view.win_white, view.eval, state.orientation);
    else if (state.variation?.index > 0 || state.free) evalBar.pending();
    moveList.render(state.view.plies, state.analysis?.moves ?? null, state.variation);
    chart.setCurrent(state.ply);
    renderPlayers(); // matériel pris et pendules de la position affichée
    renderExplain();
    $("explain").scrollTop = 0; // autre coup : l'explication se lit depuis le début
    requestLive(shown.fen);
    renderLive();
    // Défilement une fois la liste dessinée (sa hauteur est fixe, le panneau du dessous
    // s'allonge seul).
    moveList.highlight(state.ply, state.variation);
  }

  /**
   * Lance l'analyse en direct de la position affichée (Python publie dans `state.live`). Après
   * l'analyse de la partie qu'on ouvre, pour ne pas lui disputer les cœurs.
   */
  function requestLive(fen) {
    if (fen === state.liveFen || (state.analysing && !state.free)) return;
    state.liveFen = fen;
    if (state.live?.fen !== fen) state.live = null;
    sendLive({ fen, chess960: state.view.chess960 });
  }

  let liveWanted = null; // dernière demande : { fen, chess960 }, ou { fen: null } pour arrêter
  let liveSending = false;

  /**
   * Transmet la dernière demande à Python, **un appel à la fois**. Chaque appel a son propre
   * thread côté Python : deux appels rapprochés (→ maintenue) pouvaient s'y doubler, et la
   * position affichée n'était alors jamais analysée. Les positions intermédiaires sont sautées.
   */
  async function sendLive(wanted) {
    liveWanted = wanted;
    if (liveSending) return;
    liveSending = true;
    let sent = null;
    while (sent !== liveWanted) {
      sent = liveWanted;
      try {
        if (sent.fen === null) await api.liveStop();
        else await api.liveAnalyse(sent.fen, sent.chess960);
      } catch (error) {
        if (sent !== liveWanted || sent.fen === null) continue;
        state.live = { fen: sent.fen, error: error?.message ?? String(error) };
        renderLive();
      }
    }
    liveSending = false;
  }

  /** Bloc « analyse en direct » : moteur, profondeur, vitesse, temps et les lignes. */
  function renderLive() {
    drawLive($("live"));
    moveList.settle();
  }

  function drawLive(element) {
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
      const why = l.view.end ? ` : ${escapeHtml(l.view.end)}` : "";
      element.innerHTML = `<div class="live-head muted">Partie terminée dans cette position${why}.</div>`;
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

  /**
   * Branche de la meilleure suite (UCI, analyse de la partie) jouée depuis la position `base`
   * de la partie : Python donne les positions, affichées comme une variante (1er coup affiché).
   */
  async function openBranch(base, ucis) {
    if (!state.view || !ucis?.length) return;
    const fen = positionAt(base).fen;
    const returnTo = state.ply;
    const before = state.variation;
    const token = state.token;
    let plies;
    try {
      plies = await api.playLine(fen, ucis, state.view.chess960);
    } catch (error) {
      if (token === state.token) status(error?.message ?? String(error), true);
      return;
    }
    if (token !== state.token || !plies.length) return;
    // Autre coup affiché pendant l'appel : une réponse tardive y ramènerait de force.
    if (state.ply !== returnTo || state.variation !== before) return;
    stopSpeech();
    clearTimeout(state.autoTimer);
    state.ply = base;
    state.variation = { base, returnTo, moves: plies.map((p) => ({ ...p, analysis: null })), index: 1 };
    refreshBoard();
  }

  /** 💡 Expliquer : la meilleure suite après le coup affiché. */
  function explainBranch() {
    const position = state.analysis?.positions[state.ply];
    openBranch(state.ply, position?.best_pv);
  }

  /** ★ Meilleur : le coup qu'il fallait jouer et sa suite, depuis la position d'avant. */
  function bestBranch() {
    if (state.ply === 0) return;
    const position = state.analysis?.positions[state.ply - 1];
    openBranch(state.ply - 1, position?.best_pv);
  }

  /** Coups joués sur l'échiquier libre (il n'y a pas de partie derrière eux) ? */
  const freeLine = () => state.free && Boolean(state.variation);

  /** Quitte la variante : retour au coup de la partie d'où elle a été ouverte. */
  function leaveVariation() {
    const v = state.variation;
    if (v) goTo(v.returnTo ?? v.base);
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
    // Position changée pendant la validation (← →, clic) : le coup était celui de l'autre
    // position, il ne doit pas s'ajouter à celle-ci.
    if (displayed().fen !== from.fen) {
      refreshBoard();
      return;
    }
    if (!state.variation) state.variation = { base: state.ply, returnTo: state.ply, moves: [], index: 0 };
    const v = state.variation;
    const entry = { ...ply, analysis: null };
    v.moves = [...v.moves.slice(0, v.index), entry]; // nouvelle branche après la position affichée
    v.index = v.moves.length;
    refreshBoard(); // l'analyse en direct de la nouvelle position démarre
  }

  // Pendant une variante : bouton « ↩ Retour à la partie » (repère qu'on a quitté la partie).
  $("back-to-game").addEventListener("click", leaveVariation);

  /**
   * Réglages de l'écran de partie (⚙ Paramètres), relus à l'ouverture et quand ils changent :
   * choix des flèches (l'entraîneur et Stockfish par défaut) et lecture automatique.
   */
  async function loadSettings() {
    try {
      const settings = await api.getSettings();
      state.arrowsMode = settings.board?.arrows ?? "coach+best";
      state.autoplay = settings.speech?.autoplay ?? false;
    } catch {
      state.arrowsMode = "coach+best";
      state.autoplay = false;
    }
  }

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

  // Pièces prises (celles de l'adversaire), comme à côté des joueurs chez Chess.com.
  const PIECE_GLYPHS = {
    white: { p: "♙", n: "♘", b: "♗", r: "♖", q: "♕" },
    black: { p: "♟", n: "♞", b: "♝", r: "♜", q: "♛" },
  };

  /** « 8:33 », « 1:02:03 » (secondes restantes). */
  function clockText(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    const h = Math.floor(s / 3600);
    const mm = String(Math.floor((s % 3600) / 60)).padStart(h ? 2 : 1, "0");
    const ss = String(s % 60).padStart(2, "0");
    return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
  }

  /**
   * Temps restant du camp `color` au coup affiché de la partie (dernier `[%clk]` de ce camp,
   * sinon le temps de départ) ; null sans pendule, dans une variante ou sur l'échiquier libre.
   */
  function clockAt(color) {
    const v = state.view;
    if (state.free || state.variation?.index > 0 || v.clock_start == null) return null;
    for (let i = state.ply; i >= 1; i -= 1) {
      const p = v.plies[i - 1];
      if (p.is_white === (color === "white")) return p.clock ?? null;
    }
    return v.clock_start;
  }

  function playerLine(color, material) {
    const m = state.view.meta;
    const elo = m[`${color}_elo`] ? `<span class="elo">${m[`${color}_elo`]}</span>` : "";
    const mine = material?.[color];
    const opponent = color === "white" ? "black" : "white";
    const pieces = (mine?.captured ?? []).map((k) => PIECE_GLYPHS[opponent][k]).join("");
    const plus = mine?.diff ? `<span class="diff">+${mine.diff}</span>` : "";
    const captured = pieces || plus ? `<span class="captured" title="Pièces prises">${pieces}${plus}</span>` : "";
    const time = clockAt(color);
    const clock =
      time == null ? "" : `<span class="clock${state.displayTurn === color ? " running" : ""}">${clockText(time)}</span>`;
    return `<span class="who"><span class="color-dot ${color}"></span>${escapeHtml(m[color])}${elo}${captured}</span>${clock}`;
  }

  function renderPlayers() {
    if (state.free) {
      $("player-top").innerHTML = "";
      $("player-bottom").innerHTML = "";
      return;
    }
    const shown = displayed();
    state.displayTurn = shown.turn;
    const bottom = state.orientation;
    const top = bottom === "white" ? "black" : "white";
    $("player-top").innerHTML = playerLine(top, shown.material);
    $("player-bottom").innerHTML = playerLine(bottom, shown.material);
  }

  function renderHeader() {
    $("game").classList.toggle("free", state.free);
    if (state.free) {
      $("game-title").innerHTML =
        `Échiquier libre <span class="muted">déplace les pièces : les deux meilleurs coups s'affichent après chaque coup</span>`;
      $("game-title").title = "";
      $("opening").textContent = "";
      $("result-line").textContent = "";
      return;
    }
    const m = state.view.meta;
    const elo = (c) => (m[`${c}_elo`] ? ` (${m[`${c}_elo`]})` : "");
    $("game-title").innerHTML =
      `<span class="color-dot white"></span>${escapeHtml(m.white)}${elo("white")} – ` +
      `<span class="color-dot black"></span>${escapeHtml(m.black)}${elo("black")} ` +
      `<span class="muted">${siteLabel(m.site)} · ${timeControl(m.time_control)} · ${longDate(m.date)}</span>`;
    $("opening").textContent = [m.eco, m.opening].filter(Boolean).join(" · ") || "Ouverture inconnue";
    const termination = state.view.termination ? ` — ${state.view.termination}` : "";
    $("result-line").innerHTML = `<b>${escapeHtml(m.result)}</b>${escapeHtml(termination)}`;
    // Fenêtre étroite : textes coupés, complets en infobulle.
    $("game-title").title = $("game-title").textContent;
    $("result-line").title = $("result-line").textContent;
  }

  /** Bilan façon Chess.com : précision, catégories, classement de la partie, phases de jeu. */
  function renderSides() {
    if (state.free) {
      $("sides").innerHTML = "";
      return;
    }
    const m = state.view.meta;
    const a = state.analysis;
    const head = (color) => {
      const elo = m[`${color}_elo`] ? `<span class="elo">${m[`${color}_elo`]}</span>` : "";
      return `<span class="rv-player"><span class="color-dot ${color}"></span><span class="rv-name">${escapeHtml(m[color])}</span>${elo}</span>`;
    };
    const rows = [`<div class="rv-row rv-players"><span></span>${head("white")}<span></span>${head("black")}</div>`];
    if (!a) {
      rows.push(`<div class="rv-pending">${state.analysing ? "Analyse en cours…" : "Analyse indisponible."}</div>`);
      $("sides").innerHTML = `<div class="review">${rows.join("")}</div>`;
      return;
    }
    const box = (color, value, title = "") =>
      `<span class="rv-box ${color}"${title ? ` title="${escapeHtml(title)}"` : ""}>${value}</span>`;
    const acpl = (color) => (a[color].acpl != null ? `Perte moyenne : ${a[color].acpl} centipions par coup` : "");
    rows.push(
      `<div class="rv-row rv-big"><span class="rv-label">Précision</span>${box("white", oneDecimal(a.white.accuracy), acpl("white"))}<span></span>${box("black", oneDecimal(a.black.accuracy), acpl("black"))}</div>`,
    );
    const forced = (a.white.counts.forced ?? 0) + (a.black.counts.forced ?? 0);
    const categories = forced ? [...REVIEW_CATEGORIES, "forced"] : REVIEW_CATEGORIES;
    for (const key of categories) {
      const color = CATEGORY_COLORS[key];
      const n = (side) => `<span class="rv-n" style="color: ${color}">${a[side].counts[key] ?? 0}</span>`;
      rows.push(
        `<div class="rv-row"><span class="rv-label">${CATEGORY_LABELS[key]}</span>${n("white")}<span class="rv-icon">${categoryIcon(key, 20)}</span>${n("black")}</div>`,
      );
    }
    const rating = (color) => a[color].game_rating ?? "—";
    rows.push(
      `<div class="rv-row rv-big rv-sep" title="Niveau auquel chaque joueur a joué cette partie, estimé d'après sa perte moyenne par coup (ACPL), au plus son Elo + 750 (formule de Chess.com non publiée : calée sur des relevés)"><span class="rv-label">Classement de la partie</span>${box("white", rating("white"))}<span></span>${box("black", rating("black"))}</div>`,
      `<div class="rv-section">Phases de jeu</div>`,
    );
    for (const phase of PHASES) {
      const label = a.white.phases?.[phase]?.label ?? phase;
      const icon = (side) => {
        const p = a[side].phases?.[phase];
        if (!p?.category) return `<span class="rv-n muted" title="Aucun coup dans cette phase">—</span>`;
        const title = `${p.category_label} : précision ${oneDecimal(p.accuracy)} %`;
        return `<span class="rv-n" title="${escapeHtml(title)}">${categoryIcon(p.category, 22, title)}</span>`;
      };
      rows.push(`<div class="rv-row"><span class="rv-label">${escapeHtml(label)}</span>${icon("white")}<span></span>${icon("black")}</div>`);
    }
    $("sides").innerHTML = `<div class="review">${rows.join("")}</div>`;
  }

  async function analyse(meta, token) {
    state.analysing = true;
    try {
      const result = await api.analyseGame(meta.site, meta.game_id);
      if (token !== state.token || !result) return; // une autre partie a été ouverte
      state.analysis = result;
      chart.render(state.view.plies, result);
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
        } else {
          goTo(state.ply);
        }
      }
    }
  }

  return {
    async open(meta, accounts) {
      const token = reset();
      let view;
      try {
        view = await api.openGame(meta.site, meta.game_id, null);
      } catch (error) {
        if (token !== state.token) return; // partie déjà quittée
        throw error;
      }
      if (token !== state.token) return;
      state.free = false;
      state.view = view;
      const mine = accountColor(view.meta, accounts);
      state.myColor = mine?.color ?? null;
      state.orientation = mine ? mine.color : view.orientation;
      await loadSettings();
      if (token !== state.token) return;
      renderHeader();
      renderPlayers();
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
      await loadSettings();
      if (token !== state.token) return;
      renderHeader();
      renderPlayers();
      renderSides();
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
      board.setArrows(engineArrows(value.view));
      evalBar.update(value.view.win_white, value.view.eval, state.orientation);
      renderExplain();
      renderLive();
    },
    /** Échap : sort de la variante (retour à la partie) ; `false` s'il n'y en avait pas. */
    escape() {
      if (!state.variation) return false;
      leaveVariation();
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
      sendLive({ fen: null }); // Stockfish au repos sur la liste des parties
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
      // Depuis la liste des parties, la dernière partie ouverte ne doit pas se redessiner : ça
      // relancerait Stockfish sur elle.
      const shown = state.view && !$("game").hidden;
      if (kind === "board") {
        // Autre choix de flèches : la position affichée est redessinée.
        if (shown) loadSettings().then(refreshBoard);
        return;
      }
      if (kind === "live") {
        // Nouveaux réglages de l'analyse en direct : la position affichée est relancée.
        state.liveFen = null;
        state.live = null;
        if (shown) refreshBoard();
        return;
      }
      stopSpeech();
      state.speech.clear();
      if (kind === "speech") loadSettings(); // lecture automatique cochée ou décochée
      if (kind === "coach") {
        state.comments.clear();
        state.ready = new Set();
      }
      if (state.view) renderExplain();
    },
    actions: {
      // Échiquier libre : ⏮ ⏭ et ← restent dans les coups joués (`goTo` les effacerait, il n'y a
      // pas de partie où revenir).
      first: () => (freeLine() ? showVariation(0) : goTo(0)),
      // Dans une variante : ← / → la parcourent ; ← depuis son début revient dans la partie.
      prev: () => {
        const v = state.variation;
        if (v && v.index > 0) showVariation(v.index - 1);
        else if (!freeLine()) goTo(state.ply - 1);
      },
      next: () => {
        const v = state.variation;
        if (v) showVariation(v.index + 1);
        else goTo(state.ply + 1);
      },
      last: () => {
        if (freeLine()) showVariation(state.variation.moves.length);
        else goTo(state.view ? state.view.plies.length : 0);
      },
      flip: () => {
        if (!state.view) return;
        state.orientation = state.orientation === "white" ? "black" : "white";
        renderPlayers();
        refreshBoard(); // la variante affichée est gardée
      },
      listen, // bouton « 🔊 Écouter / ⏹ Stop »
    },
  };
}
