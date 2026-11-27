// Liste des coups (colonne de droite), en paires blanc / noir, avec les symboles d'analyse.

import { escapeHtml } from "./format.js";

const MISS_ICONS = { missed_capture: "◆", missed_opportunity: "■" };

function cell(ply, analysis) {
  const a = analysis?.[ply.ply - 1];
  const sym = a?.symbol ? `<span class="sym ${a.category}">${escapeHtml(a.symbol)}</span>` : "";
  const miss = a?.missed
    ? `<span class="miss ${a.missed}" title="${escapeHtml(a.missed_label)}">${MISS_ICONS[a.missed]}</span>`
    : "";
  // Coup théorique : couleur à part, sans symbole (comme le livre de Chess.com).
  const book = a?.category === "book" ? ` book" title="Coup théorique` : "";
  return `<li class="move${book}" data-ply="${ply.ply}">${escapeHtml(ply.san)}${sym}${miss}</li>`;
}

export function createMoveList(element, onSelect) {
  element.addEventListener("click", (event) => {
    const target = event.target.closest("[data-ply]");
    if (target) onSelect(Number(target.dataset.ply));
  });

  return {
    /** `analysis` : liste des coups analysés (facultative, ajoutée à la fin de l'analyse). */
    render(plies, analysis = null) {
      const parts = [];
      let i = 0;
      while (i < plies.length) {
        const first = plies[i];
        parts.push(`<li class="num">${first.move_number}</li>`);
        if (first.is_white) {
          parts.push(cell(first, analysis));
          i += 1;
        } else {
          parts.push(`<li class="move muted">…</li>`); // partie qui commence aux noirs
        }
        const second = plies[i];
        if (second && !second.is_white) {
          parts.push(cell(second, analysis));
          i += 1;
        } else {
          parts.push(`<li></li>`);
        }
      }
      element.innerHTML = parts.join("");
    },
    highlight(ply) {
      for (const c of element.querySelectorAll(".move.current")) c.classList.remove("current");
      const target = element.querySelector(`[data-ply="${ply}"]`);
      if (target) {
        target.classList.add("current");
        target.scrollIntoView({ block: "nearest" });
      } else if (ply === 0) {
        element.scrollTop = 0;
      }
    },
  };
}
