// Écran d'accueil : tableau des parties, une ligne par partie, vue depuis le compte.

import {
  OUTCOME_TEXT,
  accuracyClass,
  escapeHtml,
  outcome,
  percent,
  sameName,
  shortDate,
  siteLabel,
  timeControl,
} from "./format.js";
import { CATEGORY_COLORS, CATEGORY_LABELS, categoryIcon } from "./icons.js";

// Logos des sites (img/lichess.png, img/chesscom.png) ; texte court en secours.
const SITE_TAGS = { lichess: "Li", chesscom: "Cc" };

function siteLogo(site) {
  const label = escapeHtml(siteLabel(site));
  if (!(site in SITE_TAGS)) return `<span class="site-tag" title="${label}">?</span>`;
  return `<img class="site-logo ${site}" src="img/${site}.png" alt="${SITE_TAGS[site]}" title="${label}">`;
}

const OUTCOME_BADGES = { win: "Victoire", loss: "Défaite", draw: "Nulle", unknown: "—" };

/** Couleur jouée par l'un des comptes : { color, username } ou null. */
export function accountColor(meta, accounts) {
  for (const a of accounts) {
    if (a.site !== meta.site) continue;
    if (sameName(meta.white, a.username)) return { color: "white", username: a.username };
    if (sameName(meta.black, a.username)) return { color: "black", username: a.username };
  }
  return null;
}

// Colonnes « Bons coups » (de la meilleure catégorie à la moins bonne) et « Fautes » (de la
// pire à la moins grave) : même ordre que GOOD_ORDER et FAULT_ORDER de ui/game_list.py (tri).
const GOOD_MOVES = ["brilliant", "great", "best", "excellent", "good"];
const FAULTS = ["blunder", "miss", "mistake", "inaccuracy"];

/** Compteurs avec l'icône de leur catégorie (estompés si zéro) ; `counts` : { clé: nombre }. */
function chips(counts, kinds) {
  return kinds
    .map((key) => {
      const n = counts?.[key] ?? 0;
      const label = CATEGORY_LABELS[key];
      return `<span class="chip${n ? "" : " zero"}" title="${label} : ${n}" style="color: ${CATEGORY_COLORS[key]}">${categoryIcon(key, 15, label)}${n}</span>`;
    })
    .join("");
}

/** Classement de la partie (niveau estimé) : le mien / celui de l'adversaire. */
function ratings(mySide, oppSide) {
  if (!mySide) return `<span class="pending">…</span>`;
  const value = (side) => side?.game_rating ?? "—";
  return `<span class="rating">${value(mySide)}</span><span class="acc-opp">/ ${value(oppSide)}</span>`;
}

/** Nom limité à ≈ 20 caractères (« … » au-delà), complet dans l'infobulle. */
function nameSpan(name) {
  const text = escapeHtml(name ?? "");
  return `<span class="name" title="${text}">${text}</span>`;
}

/**
 * Titre de la colonne avant « Adversaire » : « Joueur » (tous les comptes : couleur + pseudo)
 * ou « Couleur » (un compte choisi : couleur seule, pour gagner de la place).
 */
export function setPlayerHeader(th, showPlayer) {
  th.textContent = showPlayer ? "Joueur" : "Couleur";
  th.title = showPlayer
    ? "Compte qui a joué et sa couleur (tri : nom, puis blancs d'abord)"
    : "Couleur jouée (tri : blancs d'abord)";
  th.classList.toggle("dot-only", !showPlayer);
}

function cells(meta, accounts, showPlayer) {
  const mine = accountColor(meta, accounts);
  const me = mine?.color ?? "white";
  const opp = me === "white" ? "black" : "white";
  const s = meta.summary;
  const mySide = s?.[me];
  const oppSide = s?.[opp];
  const o = outcome(meta.result, me);
  const oppElo = meta[`${opp}_elo`] ? ` <span class="muted">(${meta[`${opp}_elo`]})</span>` : "";
  const pending = `<span class="pending">…</span>`;
  const colorTitle = me === "white" ? "Tu avais les blancs" : "Tu avais les noirs";
  const good = s ? chips(mySide.counts, GOOD_MOVES) : pending;
  const faults = s ? chips(mySide.counts, FAULTS) : pending;
  return `
    <td>${shortDate(meta.date)}</td>
    <td>${siteLogo(meta.site)}</td>
    <td class="player-col${showPlayer ? "" : " dot-only"}"><span class="color-dot ${me}" title="${colorTitle}"></span>${showPlayer ? nameSpan(meta[me]) : ""}</td>
    <td>${nameSpan(meta[opp])}${oppElo}</td>
    <td>${meta[`${me}_elo`] ?? ""}</td>
    <td><span class="badge ${o}" title="${OUTCOME_TEXT[o].label}">${OUTCOME_BADGES[o]}</span></td>
    <td><span class="acc ${accuracyClass(mySide?.accuracy)}">${percent(mySide?.accuracy)}</span><span class="acc-opp">/ ${percent(oppSide?.accuracy)}</span></td>
    <td>${ratings(mySide, oppSide)}</td>
    <td>${good}</td>
    <td>${faults}</td>
    <td>${timeControl(meta.time_control)}</td>
    <td class="wide" title="${escapeHtml(meta.opening ?? "")}">${escapeHtml([meta.eco, meta.opening].filter(Boolean).join(" · "))}</td>`;
}

export function createHome(tbody, onOpen) {
  const rows = new Map(); // clé → { tr, meta }
  let accounts = [];
  let showPlayer = false; // « Tous les comptes » : pseudo du compte à côté de sa couleur

  tbody.addEventListener("click", (event) => {
    const tr = event.target.closest("tr");
    if (tr) onOpen(rows.get(tr.dataset.key).meta);
  });

  return {
    render(games, accountList, { append = false, showPlayer: withPlayer = false } = {}) {
      accounts = accountList;
      showPlayer = withPlayer;
      if (!append) {
        tbody.replaceChildren();
        rows.clear();
      }
      for (const meta of games) {
        const tr = document.createElement("tr");
        tr.dataset.key = `${meta.site}|${meta.game_id}`;
        tr.innerHTML = cells(meta, accounts, showPlayer);
        tbody.append(tr);
        rows.set(tr.dataset.key, { tr, meta });
      }
    },
    /** Met à jour une ligne quand son analyse vient de se terminer. */
    updateSummary(site, gameId, summary) {
      const row = rows.get(`${site}|${gameId}`);
      if (!row) return;
      row.meta = { ...row.meta, summary };
      row.tr.innerHTML = cells(row.meta, accounts, showPlayer);
      row.tr.classList.remove("updated");
      void row.tr.offsetWidth; // relance l'animation
      row.tr.classList.add("updated");
    },
  };
}
