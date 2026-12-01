// Liste des coups (colonne de droite), en paires blanc / noir, façon Chess.com :
// - icône et couleur de la catégorie pour les **coups clés** seulement (choix de Florian) ;
// - le coup en cours est remonté en haut de la liste, et **y reste** quand la liste change de
//   hauteur (commentaire ou analyse en direct qui arrive dessous) ;
// - une variante (coups joués à la main, « Expliquer », « Meilleur ») s'affiche en **branche**,
//   sur une rangée pleine largeur sous le coup d'où elle a été ouverte, le coup affiché en bleu ;
//   ce coup d'origine reste en haut de la liste tant qu'on est dans la branche.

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

/** Coup de la partie d'où la variante a été ouverte (0 : position de départ). */
const originOf = (variation) => variation.returnTo ?? variation.base;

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

  let anchor = null; // coup à garder en haut : celui de la partie (l'origine, dans une branche)
  let step = null; // coup affiché de la branche, à garder visible
  let height = 0; // hauteur de la liste au dernier défilement

  /**
   * Remonte le coup en cours en haut de la liste (comme Chess.com) ; près de la fin, il est
   * visible sans être tout en haut. Dans une très longue branche, on descend juste assez pour
   * que son coup affiché reste visible.
   */
  function keepInView() {
    height = element.clientHeight;
    element.scrollTop = anchor?.offsetTop ?? 0;
    if (!step) return;
    const hidden = step.offsetTop + step.offsetHeight - (element.scrollTop + element.clientHeight);
    if (hidden > 0) element.scrollTop += hidden + 4;
  }

  /**
   * Les panneaux du dessous (commentaire, analyse en direct) fixent la hauteur de la liste et
   * arrivent après le changement de coup : sans ça, le coup en cours sortait de la liste.
   * Seulement si la hauteur a changé : la molette reste libre pendant l'analyse en direct.
   */
  function settle() {
    if (element.clientHeight !== height) keepInView();
  }

  // Fenêtre redimensionnée. Ne suffit pas pour les panneaux : une hauteur qui change puis revient
  // entre deux images n'est pas signalée, alors que le défilement a été calculé pour l'autre.
  new ResizeObserver(settle).observe(element);

  return {
    /**
     * `analysis` : coups analysés (facultatif, ajouté à la fin de l'analyse) ; `variation` :
     * `{ base, returnTo, moves, index }` de la branche affichée, ou null. Elle est placée sous
     * son coup d'origine : celui qu'elle prolonge, ou qu'elle remplace (« Meilleur »).
     */
    render(plies, analysis = null, variation = null) {
      const origin = variation?.moves.length ? originOf(variation) : null;
      const parts = [];
      if (origin === 0) parts.push(branchRow(variation));
      let i = 0;
      while (i < plies.length) {
        const first = plies[i];
        parts.push(number(first.move_number));
        let last = first;
        if (first.is_white) {
          parts.push(cell(first, analysis));
          i += 1;
          const reply = plies[i];
          if (origin === first.ply && reply && !reply.is_white) {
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
        if (origin !== null && origin !== 0 && origin === last.ply) parts.push(branchRow(variation));
      }
      element.innerHTML = parts.join("");
    },
    /** Coup en cours (ou coup affiché de la branche) en surbrillance, gardé en haut. */
    highlight(ply, variation = null) {
      for (const c of element.querySelectorAll(".current, .origin")) c.classList.remove("current", "origin");
      const cellOf = (n) => element.querySelector(`[data-ply="${n}"]`);
      step = variation?.index > 0 ? element.querySelector(`[data-var-index="${variation.index}"]`) : null;
      anchor = cellOf(variation ? originOf(variation) : ply);
      (step ?? cellOf(ply))?.classList.add("current");
      if (variation) anchor?.classList.add("origin");
      keepInView();
    },
    /** À appeler quand un panneau du dessous a changé : le coup en cours reste en haut. */
    settle,
  };
}
