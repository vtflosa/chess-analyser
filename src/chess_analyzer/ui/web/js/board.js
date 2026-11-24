// Échiquier chessground en lecture seule : positions et flèches calculées par Python.

import { Chessground } from "../vendor/chessground/chessground.min.js";

// Épaisseur maximale d'une flèche (coup n°1) ; le n°2 est réduit selon son écart.
const MAX_LINE_WIDTH = 15;
const MIN_LINE_WIDTH = 4;

export function createBoard(element) {
  const cg = Chessground(element, {
    viewOnly: true,
    coordinates: true,
    animation: { enabled: true, duration: 180 },
    highlight: { lastMove: true, check: true },
    drawable: {
      enabled: false,
      visible: true,
      brushes: {
        best: { key: "best", color: "#15781B", opacity: 0.95, lineWidth: MAX_LINE_WIDTH },
        second: { key: "second", color: "#15781B", opacity: 0.6, lineWidth: MAX_LINE_WIDTH },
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
    /** arrows : [{ orig, dest, width (0-1), opacity, rank }] calculées par Python. */
    setArrows(arrows) {
      cg.setAutoShapes(
        (arrows ?? []).map((a) => ({
          orig: a.orig,
          dest: a.dest,
          brush: a.rank === 1 ? "best" : "second",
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
