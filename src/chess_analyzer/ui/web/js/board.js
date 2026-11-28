// Échiquier chessground : positions, flèches et cases atteignables calculées par Python.
// En mode analyse, les pièces se déplacent à la souris ; le coup est transmis à Python
// (`onMove(uci)`), qui le valide et renvoie la position suivante.

import { Chessground } from "../vendor/chessground/chessground.min.js";

// Épaisseur maximale d'une flèche (coup n°1) ; le n°2 est réduit selon son écart.
const MAX_LINE_WIDTH = 15;
const MIN_LINE_WIDTH = 4;
// Brosse de chaque flèche selon son rang (meilleur coup, 2e, 3e ligne de l'analyse).
const BRUSHES = { 1: "best", 2: "second", 3: "third" };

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
      },
    },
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
