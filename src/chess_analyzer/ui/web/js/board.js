// Échiquier chessground : positions, flèches et cases atteignables calculées par Python.
// En mode analyse, les pièces se déplacent à la souris ; le coup est transmis à Python
// (`onMove(uci)`), qui le valide et renvoie la position suivante.

import { Chessground } from "../vendor/chessground/chessground.min.js";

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

/** `onMove(uci)` : coup joué à la main sur l'échiquier d'analyse (ex. « e2e4 »). */
export function createBoard(element, onMove = () => {}) {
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
      events: { after: (orig, dest) => onMove(`${orig}${dest}`) },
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

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => cg.redrawAll(), 50);
  });

  return {
    /** position : { fen, lastMove: [de, vers] | null, turn, check } */
    show(position, orientation) {
      cg.set({
        fen: position.fen,
        lastMove: position.lastMove ?? undefined,
        turnColor: position.turn,
        check: position.check ? position.turn : false,
        orientation,
      });
      current = positionKey(position.fen);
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
     * calculées par Python ; `dests` nul : échiquier en lecture seule.
     */
    setMovable(color, dests) {
      cg.set({
        movable: {
          color: dests ? color : undefined,
          dests: new Map(Object.entries(dests ?? {})),
        },
      });
      if (!dests) cg.selectSquare(null);
    },
    /** arrows : [{ orig, dest, width (0-1), opacity, rank }] calculées par Python. */
    setArrows(arrows) {
      cg.setAutoShapes(
        (arrows ?? []).map((a) => ({
          orig: a.orig,
          dest: a.dest,
          brush: BRUSHES[a.rank] ?? "third",
          modifiers: {
            lineWidth: Math.max(MIN_LINE_WIDTH, Math.round(MAX_LINE_WIDTH * a.width)),
          },
        })),
      );
    },
    redraw() {
      cg.redrawAll();
    },
  };
}
