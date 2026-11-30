// Icônes des catégories de coups, façon Chess.com : un rond de couleur et un signe blanc.
// Dessinées en SVG (viewBox 100 × 100) : `categoryIcon` pour le HTML, `boardGlyph` pour
// l'échiquier (chessground `customSvg`, coin haut droit de la case d'arrivée, comme Lichess).
// Pour remplacer un dessin par celui de Florian : SVG de préférence, sinon PNG transparent de
// 128 × 128 px, un rond par catégorie, nommé comme la clé de CATEGORY_COLORS.

// Couleurs relevées sur les captures de Chess.com (voir TEMP/Consigne affichage/).
export const CATEGORY_COLORS = {
  brilliant: "#1baca6",
  great: "#749bbf",
  best: "#81b64c",
  excellent: "#81b64c",
  good: "#95af8a",
  book: "#d5a47d",
  forced: "#97a3ad",
  inaccuracy: "#f7c631",
  mistake: "#ffa459",
  miss: "#ff7769",
  blunder: "#fa412d",
};

// Libellés de Chess.com (repris de Python, pour les infobulles hors analyse).
export const CATEGORY_LABELS = {
  brilliant: "Brillant",
  great: "Excellent",
  best: "Meilleur",
  excellent: "Très bien",
  good: "Bon",
  book: "Théorique",
  forced: "Forcé",
  inaccuracy: "Imprécision",
  mistake: "Erreur",
  miss: "Manqué",
  blunder: "Gaffe",
};

const WHITE = "#fff";

/** Étoile à 5 branches centrée sur (50, 52). */
function star() {
  const points = [];
  for (let i = 0; i < 10; i += 1) {
    const r = i % 2 ? 13.5 : 31;
    const a = -Math.PI / 2 + (i * Math.PI) / 5;
    points.push(`${(50 + r * Math.cos(a)).toFixed(1)},${(53 + r * Math.sin(a)).toFixed(1)}`);
  }
  return `<polygon points="${points.join(" ")}" fill="${WHITE}"/>`;
}

const text = (sign, size) =>
  `<text x="50" y="52" text-anchor="middle" dominant-baseline="central" font-family="Noto Sans, Arial, sans-serif"
    font-weight="800" font-size="${size}" letter-spacing="-3" fill="${WHITE}">${sign}</text>`;

const SIGNS = {
  brilliant: text("!!", 54),
  great: text("!", 64),
  best: star(),
  // Pouce levé : manchette et main.
  excellent: `<rect x="25" y="47" width="13" height="29" rx="2" fill="${WHITE}"/>
    <path d="M42 47 L52 27 C55 21 63 23 62 30 L60 41 H72 C77 41 80 45 79 50 L75 70 C74 74 71 76 67 76 H42 Z" fill="${WHITE}"/>`,
  good: `<path d="M27 52 L43 67 L73 35" fill="none" stroke="${WHITE}" stroke-width="11" stroke-linecap="round" stroke-linejoin="round"/>`,
  // Livre ouvert.
  book: `<path d="M22 32 C31 27 42 28 48 34 V73 C41 67 31 66 22 70 Z M78 32 C69 27 58 28 52 34 V73 C59 67 69 66 78 70 Z" fill="${WHITE}"/>`,
  forced: `<rect x="31" y="31" width="38" height="38" rx="4" fill="none" stroke="${WHITE}" stroke-width="9"/>`,
  inaccuracy: text("?!", 54),
  mistake: text("?", 64),
  miss: `<path d="M34 34 L66 66 M66 34 L34 66" stroke="${WHITE}" stroke-width="12" stroke-linecap="round"/>`,
  blunder: text("??", 54),
};

/** Contenu SVG (viewBox 0 0 100 100) : rond de la couleur de la catégorie et son signe. */
function inner(category) {
  const color = CATEGORY_COLORS[category] ?? "#888";
  return `<circle cx="50" cy="50" r="48" fill="${color}"/>${SIGNS[category] ?? ""}`;
}

/** Icône HTML d'une catégorie (`px` de côté), avec son libellé en infobulle. */
export function categoryIcon(category, px = 18, title = CATEGORY_LABELS[category] ?? "") {
  if (!(category in CATEGORY_COLORS)) return "";
  return `<svg class="cat-icon" width="${px}" height="${px}" viewBox="0 0 100 100" role="img"
    aria-label="${title}"><title>${title}</title>${inner(category)}</svg>`;
}

/**
 * Icône à poser sur l'échiquier (chessground `customSvg`, repère 100 × 100 de la case) : un
 * petit rond ombré qui déborde dans le coin haut droit de la case, comme sur Chess.com.
 */
export function boardGlyph(category) {
  if (!(category in CATEGORY_COLORS)) return null;
  return `<g transform="translate(64 -10) scale(0.44)">
    <circle cx="52" cy="55" r="48" fill="rgba(0,0,0,0.35)"/>${inner(category)}</g>`;
}

/**
 * Icône en image SVG autonome (data URI), pour un dessin sur canvas : points du graphique
 * (ECharts `symbol: "image://…"`). Liseré sombre pour se détacher de la courbe.
 */
export function iconDataUrl(category) {
  if (!(category in CATEGORY_COLORS)) return null;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="-4 -4 108 108">
    <circle cx="50" cy="50" r="52" fill="#161512"/>${inner(category)}</svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}
