// Liste des coups (colonne de droite), en paires blanc / noir, façon Chess.com :
// - icône et couleur de la catégorie pour les **coups clés** seulement (choix de Florian) ;
// - le coup en cours est remonté en haut de la liste ;
// - une variante (coups joués à la main, « Expliquer », « Meilleur ») s'affiche en **branche**,
//   sur une rangée pleine largeur sous son coup de départ, le coup affiché en bleu.

import { escapeHtml } from "./format.js";
import { CATEGORY_COLORS, categoryIcon } from "./icons.js";

// Coups clés : le dernier coup théorique (`book_end`) et ces catégories.
const KEY_CATEGORIES = new Set(["brilliant", "great", "inaccuracy", "mistake", "miss", "blunder"]);

const isKey = (a) => Boolean(a) && (KEY_CATEGORIES.has(a.category) || (a.category === "book" && a.book_end));

/** Libellé d'une catégorie, avec la gravité d'un « Manqué » : « Manqué (erreur) ». */
export const categoryTitle = (a) =>
  a.fault_label ? `${a.category_label} (${a.fault_label.toLowerCase()})` : a.category_label;

function cell(ply, analysis) {
  const a = analysis?.[ply.ply - 1];
  if (!isKey(a)) return `<li class="move" data-ply="${ply.ply}">${escapeHtml(ply.san)}</li>`;
  const title = escapeHtml(categoryTitle(a));
  return `<li class="move key" data-ply="${ply.ply}" title="${title}" style="--cat: ${CATEGORY_COLORS[a.category]}">${categoryIcon(a.category, 16, title)}<span>${escapeHtml(ply.san)}</span></li>`;
}

const number = (n) => `<li class="num">${n}</li>`;
const ellipsis = `<li class="move muted">…</li>`;

/** Branche : numéros de coups et coups cliquables (`data-var-index`), le coup affiché en bleu. */
function branchRow(variation) {
  const steps = variation.moves.map((m, i) => {
    const num = m.is_white ? `${m.move_number}.` : i === 0 ? `${m.move_number}…` : "";
    const current = i + 1 === variation.index ? " current" : "";
    return `${num ? `<span class="bnum">${num}</span>` : ""}<span class="bmove${current}" data-var-index="${i + 1}">${escapeHtml(m.san)}</span>`;
  });
  return `<li class="branch" title="Variante : ← → pour la parcourir, Échap pour revenir à la partie">${steps.join(" ")}</li>`;
}

export function createMoveList(element, onSelect, onSelectVariation = () => {}) {
  element.addEventListener("click", (event) => {
    const step = event.target.closest("[data-var-index]");
    if (step) {
      onSelectVariation(Number(step.dataset.varIndex));
      return;
    }
    const target = event.target.closest("[data-ply]");
    if (target) onSelect(Number(target.dataset.ply));
  });

  /** Remonte l'élément en haut de la liste (comme Chess.com). */
  function scrollToTop(target) {
    element.scrollTop = Math.max(0, target.offsetTop);
  }

  return {
    /**
     * `analysis` : coups analysés (facultatif, ajouté à la fin de l'analyse) ; `variation` :
     * `{ base, moves, index }` de la branche affichée, ou null.
     */
    render(plies, analysis = null, variation = null) {
      const base = variation?.moves.length ? variation.base : null;
      const parts = [];
      if (base === 0) parts.push(branchRow(variation));
      let i = 0;
      while (i < plies.length) {
        const first = plies[i];
        parts.push(number(first.move_number));
        let last = first;
        if (first.is_white) {
          parts.push(cell(first, analysis));
          i += 1;
          const reply = plies[i];
          if (base === first.ply && reply && !reply.is_white) {
            // Branche après un coup blanc : la rangée est coupée, comme sur Chess.com.
            parts.push(ellipsis, branchRow(variation), number(first.move_number), ellipsis);
          }
        } else {
          parts.push(ellipsis); // partie qui commence aux noirs
        }
        const second = plies[i];
        if (second && !second.is_white) {
          parts.push(cell(second, analysis));
          last = second;
          i += 1;
        } else {
          parts.push(`<li></li>`);
        }
        if (base !== null && base !== 0 && base === last.ply) parts.push(branchRow(variation));
      }
      element.innerHTML = parts.join("");
    },
    /** Coup en cours (ou coup affiché de la branche) en surbrillance, remonté en haut. */
    highlight(ply, variation = null) {
      for (const c of element.querySelectorAll(".current")) c.classList.remove("current");
      const target =
        variation?.index > 0
          ? element.querySelector(`[data-var-index="${variation.index}"]`)
          : element.querySelector(`[data-ply="${ply}"]`);
      if (target) {
        target.classList.add("current");
        scrollToTop(target.closest(".branch") ?? target);
      } else if (ply === 0) {
        element.scrollTop = 0;
      }
    },
  };
}
