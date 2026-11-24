// Échiquier chessground en lecture seule : affiche les positions calculées par Python.

import { Chessground } from "../vendor/chessground/chessground.min.js";

export function createBoard(element) {
  const cg = Chessground(element, {
    viewOnly: true,
    coordinates: true,
    animation: { enabled: true, duration: 180 },
    highlight: { lastMove: true, check: true },
    drawable: { enabled: false, visible: true },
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
    clear() {
      cg.set({ fen: "8/8/8/8/8/8/8/8", lastMove: undefined, check: false });
    },
  };
}
