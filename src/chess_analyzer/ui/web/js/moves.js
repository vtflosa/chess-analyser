// Liste des coups (colonne de droite), en paires blanc / noir.

import { escapeHtml } from "./format.js";

export function createMoveList(element, onSelect) {
  element.addEventListener("click", (event) => {
    const cell = event.target.closest("[data-ply]");
    if (cell) onSelect(Number(cell.dataset.ply));
  });

  return {
    render(plies) {
      const parts = [];
      let i = 0;
      while (i < plies.length) {
        const first = plies[i];
        parts.push(`<li class="num">${first.move_number}</li>`);
        if (first.is_white) {
          parts.push(`<li class="move" data-ply="${first.ply}">${escapeHtml(first.san)}</li>`);
          i += 1;
        } else {
          parts.push(`<li class="move muted">…</li>`); // partie qui commence aux noirs
        }
        const second = plies[i];
        if (second && !second.is_white) {
          parts.push(`<li class="move" data-ply="${second.ply}">${escapeHtml(second.san)}</li>`);
          i += 1;
        } else {
          parts.push(`<li></li>`);
        }
      }
      element.innerHTML = parts.join("");
    },
    highlight(ply) {
      for (const cell of element.querySelectorAll(".move.current")) cell.classList.remove("current");
      const cell = element.querySelector(`[data-ply="${ply}"]`);
      if (cell) {
        cell.classList.add("current");
        cell.scrollIntoView({ block: "nearest" });
      } else if (ply === 0) {
        element.scrollTop = 0;
      }
    },
  };
}
