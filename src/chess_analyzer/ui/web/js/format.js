// Mise en forme pour l'affichage (aucune règle d'échecs).

const SITE_LABELS = { lichess: "Lichess", chesscom: "Chess.com" };

export const siteLabel = (site) => SITE_LABELS[site] ?? site;

export const sameName = (a, b) => Boolean(a && b && a.toLowerCase() === b.toLowerCase());

/** « 24/11/26 » */
export function shortDate(iso) {
  const d = new Date(iso);
  return d.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit", year: "2-digit" });
}

/** « 24 nov. 2026 à 17:04 » */
export function longDate(iso) {
  const d = new Date(iso);
  const day = d.toLocaleDateString("fr-FR", { day: "numeric", month: "short", year: "numeric" });
  const time = d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  return `${day} à ${time}`;
}

/** Cadence PGN → texte : « 600+5 » → « 10+5 », « 600 » → « 10 min », « 1/259200 » → « 3 j ». */
export function timeControl(tc) {
  if (!tc || tc === "-") return "corresp.";
  if (tc.startsWith("1/")) return `${Math.round(Number(tc.slice(2)) / 86400)} j`;
  const [base, inc] = tc.split("+").map(Number);
  const minutes = base >= 60 ? `${base / 60}` : `${base}s`;
  return inc ? `${minutes}+${inc}` : base >= 60 ? `${minutes} min` : minutes;
}

/** Résultat vu du joueur `color` : "win" | "loss" | "draw" | "unknown". */
export function outcome(result, color) {
  if (result === "1/2-1/2") return "draw";
  if (result === "1-0") return color === "white" ? "win" : "loss";
  if (result === "0-1") return color === "black" ? "win" : "loss";
  return "unknown";
}

export const OUTCOME_TEXT = {
  win: { symbol: "+", label: "Gagné" },
  loss: { symbol: "−", label: "Perdu" },
  draw: { symbol: "½", label: "Nulle" },
  unknown: { symbol: "?", label: "Inconnu" },
};

export function escapeHtml(text) {
  return String(text ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
}

/** Classe CSS d'une précision (couleur). */
export function accuracyClass(value) {
  if (value == null) return "pending";
  if (value >= 90) return "great";
  if (value >= 75) return "good";
  if (value >= 60) return "fair";
  return "poor";
}

/** « 87 % » ou « … » si pas encore analysée. */
export const percent = (value) => (value == null ? "…" : `${Math.round(value)} %`);

/** Nom du matériel gagné par une prise, d'après sa valeur en points. */
export function materialName(points) {
  if (points >= 9) return "la dame";
  if (points >= 5) return "une tour";
  if (points >= 3) return "une pièce";
  return `${points} point${points > 1 ? "s" : ""} de matériel`;
}
