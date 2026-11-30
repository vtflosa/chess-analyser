// Échiquier chessground : positions, flèches et cases atteignables calculées par Python.
// En mode analyse, les pièces se déplacent à la souris ; le coup est transmis à Python
// (`onMove(uci)`), qui le valide et renvoie la position suivante. Comme la revue de Chess.com,
// les cases du dernier coup prennent la couleur de sa catégorie, son icône est posée sur la
// case d'arrivée, et les flèches de l'entraîneur s'ajoutent à celles de Stockfish.

import { Chessground } from "../vendor/chessground/chessground.min.js";
import { boardGlyph } from "./icons.js";

// Épaisseur maximale d'une flèche (coup n°1) ; le n°2 est réduit selon son écart.
const MAX_LINE_WIDTH = 15;
const MIN_LINE_WIDTH = 4;
// Brosse de chaque flèche selon son rang (meilleur coup, 2e, 3e ligne de l'analyse).
const BRUSHES = { 1: "best", 2: "second", 3: "third" };

// Dessins à la main, comme Chess.com (clic droit) : couleurs de Chess.com.
const USER_COLORS = {
  orange: "#ffaa00",
  red: "#f8553f",
  blue: "#52b0dc",
  green: "#9fcf3f",
};
const USER_LINE_WIDTH = 11;
// Flèches de l'entraîneur, couleurs de Chess.com (orange : idée du coup ; après une faute,
// vert : le coup qu'il fallait jouer, rouge ou bleu : la réponse adverse, selon que la faute
// est la tienne ou celle de l'adversaire), mêmes couleurs que les dessins à la main, un peu
// plus fines que la flèche n°1 de Stockfish.
const COACH_LINE_WIDTH = 10;

/**
 * Couleur selon les touches tenues (couleurs de Chess.com). Flèche : orange, Ctrl rouge,
 * Maj vert, Ctrl + Maj bleu. Case : rouge, Ctrl orange, Maj vert, Ctrl + Maj bleu.
 * Chess.com met le bleu sur Alt, mais sous Cinnamon Alt + clic droit redimensionne la fenêtre
 * (et Alt + clic gauche la déplace) : le clic n'arrive jamais ici. Alt reste accepté pour
 * les bureaux qui le laissent passer.
 */
function userColor(event, isArrow) {
  if ((event.ctrlKey && event.shiftKey) || event.altKey) return "blue";
  if (event.ctrlKey) return isArrow ? "red" : "orange";
  if (event.shiftKey) return "green";
  return isArrow ? "orange" : "red";
}

/** Clé d'une position pour ses dessins : la FEN sans les compteurs de coups. */
const positionKey = (fen) => fen.split(" ").slice(0, 4).join(" ");

// Promotion : pièces proposées, dans l'ordre de Lichess (dame au plus près de la case).
const PROMOTION_PIECES = [
  { letter: "q", role: "queen", label: "Dame" },
  { letter: "n", role: "knight", label: "Cavalier" },
  { letter: "r", role: "rook", label: "Tour" },
  { letter: "b", role: "bishop", label: "Fou" },
];

/**
 * `onMove(uci)` : coup joué à la main sur l'échiquier d'analyse (ex. « e2e4 », « e7e8n ») ;
 * `onCancel()` : promotion annulée (la pièce doit revenir à sa place).
 */
export function createBoard(element, onMove = () => {}, onCancel = () => {}) {
  const cg = Chessground(element, {
    coordinates: true,
    animation: { enabled: true, duration: 180 },
    highlight: { lastMove: true, check: true },
    // Rien de déplaçable tant que `setMovable` n'a pas donné de cases (Python).
    movable: {
      free: false,
      color: undefined,
      dests: new Map(),
      showDests: true,
      events: { after: (orig, dest) => moved(orig, dest) },
    },
    premovable: { enabled: false },
    drawable: {
      enabled: false,
      visible: true,
      brushes: {
        best: { key: "best", color: "#15781B", opacity: 0.95, lineWidth: MAX_LINE_WIDTH },
        second: { key: "second", color: "#15781B", opacity: 0.6, lineWidth: MAX_LINE_WIDTH },
        third: { key: "third", color: "#15781B", opacity: 0.4, lineWidth: MAX_LINE_WIDTH },
        ...Object.fromEntries(
          Object.entries(USER_COLORS).map(([name, color]) => [
            `user-${name}`,
            { key: `user-${name}`, color, opacity: 0.8, lineWidth: USER_LINE_WIDTH },
          ]),
        ),
        ...Object.fromEntries(
          ["orange", "red", "blue", "green"].map((name) => [
            `coach-${name}`,
            { key: `coach-${name}`, color: USER_COLORS[name], opacity: 0.85, lineWidth: COACH_LINE_WIDTH },
          ]),
        ),
      },
    },
    // Le clic droit sert aux dessins (gérés ci-dessous) : pas de menu contextuel.
    disableContextMenu: true,
  });

  // --- Dessins à la main (flèches et cases), gardés par position ------------------------
  // Le dessin natif de chessground (`drawable.enabled`) suit Lichess (vert par défaut, Maj =
  // Ctrl) : on gère le clic droit nous-mêmes pour reprendre Chess.com.
  const annotations = new Map(); // clé de position → { arrows: [{ orig, dest, color }], squares: Map }
  let current = null; // clé de la position affichée
  let drawing = null; // { orig } pendant un clic droit

  function notes() {
    if (!annotations.has(current)) annotations.set(current, { arrows: [], squares: new Map() });
    return annotations.get(current);
  }

  function renderAnnotations(preview = null) {
    const n = annotations.get(current);
    const arrows = [...(n?.arrows ?? [])];
    if (preview) arrows.push(preview);
    cg.setShapes(arrows.map((a) => ({ orig: a.orig, dest: a.dest, brush: `user-${a.color}` })));
    const squares = new Map([...(n?.squares ?? [])].map(([key, color]) => [key, `hl-${color}`]));
    cg.set({ highlight: { custom: squares } });
  }

  const keyAt = (event) => cg.getKeyAtDomPos([event.clientX, event.clientY]);

  element.addEventListener("mousedown", (event) => {
    if (event.button === 0) {
      // Clic gauche : efface les dessins de la position (le clic sert aussi à jouer).
      const n = annotations.get(current);
      if (n && (n.arrows.length || n.squares.size)) {
        annotations.delete(current);
        renderAnnotations();
      }
    } else if (event.button === 2) {
      const orig = keyAt(event);
      if (orig) drawing = { orig };
    }
  });

  document.addEventListener("mousemove", (event) => {
    if (!drawing) return;
    const dest = keyAt(event);
    const preview =
      dest && dest !== drawing.orig ? { orig: drawing.orig, dest, color: userColor(event, true) } : null;
    renderAnnotations(preview);
  });

  document.addEventListener("mouseup", (event) => {
    if (!drawing || event.button !== 2) return;
    const { orig } = drawing;
    drawing = null;
    const dest = keyAt(event);
    if (dest && current) {
      const n = notes();
      if (dest === orig) {
        // Case : même couleur = retirée, autre couleur = remplacée.
        const color = userColor(event, false);
        if (n.squares.get(orig) === color) n.squares.delete(orig);
        else n.squares.set(orig, color);
      } else {
        const color = userColor(event, true);
        const i = n.arrows.findIndex((a) => a.orig === orig && a.dest === dest);
        const same = i >= 0 && n.arrows[i].color === color;
        if (i >= 0) n.arrows.splice(i, 1);
        if (!same) n.arrows.push({ orig, dest, color });
      }
    }
    renderAnnotations();
  });

  // --- Promotion : choix de la pièce ------------------------------------------------------
  // Python donne les coups de promotion (`promotions`, ex. « e7e8 ») ; on ne fait qu'afficher
  // les 4 pièces en colonne depuis la case d'arrivée, comme Lichess.
  let promotions = new Set();
  let movableColor = "white";
  let boardOrientation = "white";
  let shownKey = null;
  let chooser = null; // { element, uci, key }

  function moved(orig, dest) {
    const uci = `${orig}${dest}`;
    if (promotions.has(uci)) askPromotion(uci);
    else onMove(uci);
  }

  function closeChooser() {
    if (!chooser) return;
    chooser.element.remove();
    chooser = null;
    document.removeEventListener("keydown", chooserKeys, true);
  }

  function chooserKeys(event) {
    // Clavier bloqué pendant le choix (pas de navigation dans la partie) ; Échap annule.
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.key === "Escape") cancelPromotion();
  }

  function cancelPromotion() {
    closeChooser();
    onCancel();
  }

  function askPromotion(uci) {
    closeChooser();
    const dest = uci.slice(2, 4);
    const file = dest.charCodeAt(0) - 97;
    const column = boardOrientation === "white" ? file : 7 - file;
    // Rangée de promotion du camp qui joue : en haut s'il joue du côté du bas de l'échiquier.
    const fromTop = movableColor === boardOrientation;
    const overlay = document.createElement("div");
    overlay.className = "cg-wrap promotion-chooser";
    overlay.title = "Choisis la pièce (Échap ou clic à côté : annuler)";
    PROMOTION_PIECES.forEach(({ letter, role, label }, i) => {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.piece = letter;
      button.title = label;
      button.style.left = `${column * 12.5}%`;
      button.style[fromTop ? "top" : "bottom"] = `${i * 12.5}%`;
      button.innerHTML = `<piece class="${role} ${movableColor}"></piece>`;
      overlay.append(button);
    });
    overlay.addEventListener("mousedown", (event) => {
      event.preventDefault();
      const button = event.target.closest("button[data-piece]");
      if (!button) {
        cancelPromotion();
        return;
      }
      closeChooser();
      onMove(uci + button.dataset.piece);
    });
    overlay.addEventListener("contextmenu", (event) => event.preventDefault());
    element.parentElement.append(overlay);
    chooser = { element: overlay, uci, key: shownKey, orientation: boardOrientation };
    document.addEventListener("keydown", chooserKeys, true);
  }

  // --- Flèches automatiques : Stockfish, entraîneur, icône de la catégorie ---------------
  let engineArrows = []; // [{ orig, dest, width, opacity, rank }] (Python)
  let coachArrows = []; // [{ orig, dest, color }] (Python)
  let glyph = null; // { square, category } : icône sur la case d'arrivée du dernier coup
  let shownCategory = null;

  function renderAutoShapes() {
    // Une flèche de Stockfish identique à une flèche de l'entraîneur (la réponse adverse après
    // une faute est aussi le meilleur coup) n'est dessinée qu'une fois, aux couleurs de
    // l'entraîneur, comme sur Chess.com.
    const coached = new Set(coachArrows.map((a) => `${a.orig}${a.dest}`));
    const shapes = engineArrows.filter((a) => !coached.has(`${a.orig}${a.dest}`)).map((a) => ({
      orig: a.orig,
      dest: a.dest,
      brush: BRUSHES[a.rank] ?? "third",
      modifiers: { lineWidth: Math.max(MIN_LINE_WIDTH, Math.round(MAX_LINE_WIDTH * a.width)) },
    }));
    for (const a of coachArrows) shapes.push({ orig: a.orig, dest: a.dest, brush: `coach-${a.color}` });
    const html = glyph && boardGlyph(glyph.category);
    if (html) shapes.push({ orig: glyph.square, customSvg: { html } });
    cg.setAutoShapes(shapes);
  }

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => cg.redrawAll(), 50);
  });

  return {
    /**
     * position : { fen, lastMove: [de, vers] | null, turn, check } ; `category` : catégorie du
     * dernier coup (cases colorées de sa couleur), `null` pour le surlignage habituel.
     */
    show(position, orientation, category = null) {
      if (category !== shownCategory) {
        if (shownCategory) element.classList.remove(`cat-${shownCategory}`);
        if (category) element.classList.add(`cat-${category}`);
        shownCategory = category;
      }
      cg.set({
        fen: position.fen,
        lastMove: position.lastMove ?? undefined,
        turnColor: position.turn,
        check: position.check ? position.turn : false,
        orientation,
      });
      current = positionKey(position.fen);
      shownKey = position.fen;
      boardOrientation = orientation;
      // Autre position ou échiquier tourné : le choix en cours n'a plus de sens.
      if (chooser && (chooser.key !== shownKey || chooser.orientation !== orientation)) closeChooser();
      renderAnnotations(); // dessins de cette position (s'il y en a)
    },
    /** Oublie tous les dessins (nouvelle partie, échiquier libre). */
    clearAnnotations() {
      annotations.clear();
      drawing = null;
      renderAnnotations();
    },
    /**
     * Pièces déplaçables du camp `color`, vers les cases `dests` ({ "g1": ["f3", "h3"] })
     * calculées par Python ; `dests` nul : échiquier en lecture seule. `promotionMoves` :
     * coups de promotion (« e7e8 »), pour lesquels on demande la pièce.
     */
    setMovable(color, dests, promotionMoves = []) {
      movableColor = color;
      promotions = new Set(promotionMoves ?? []);
      cg.set({
        movable: {
          color: dests ? color : undefined,
          dests: new Map(Object.entries(dests ?? {})),
        },
      });
      if (!dests) cg.selectSquare(null);
    },
    /** Flèches de Stockfish : [{ orig, dest, width (0-1), opacity, rank }] calculées par Python. */
    setArrows(arrows) {
      engineArrows = arrows ?? [];
      renderAutoShapes();
    },
    /**
     * Flèches de l'entraîneur [{ orig, dest, color }] et icône de la catégorie du dernier coup
     * (`{ square, category }` ou null), calculées par Python.
     */
    setCoach(arrows, icon = null) {
      coachArrows = arrows ?? [];
      glyph = icon;
      renderAutoShapes();
    },
    redraw() {
      cg.redrawAll();
    },
  };
}
