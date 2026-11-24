// Tableau des parties (colonne de gauche).

import {
  OUTCOME_TEXT,
  escapeHtml,
  outcome,
  sameName,
  shortDate,
  siteLabel,
  timeControl,
} from "./format.js";

/** Couleur jouée par l'un des comptes, ou null. */
export function accountColor(meta, accounts) {
  for (const a of accounts) {
    if (a.site !== meta.site) continue;
    if (sameName(meta.white, a.username)) return { color: "white", username: a.username };
    if (sameName(meta.black, a.username)) return { color: "black", username: a.username };
  }
  return null;
}

const SITE_TAGS = { lichess: "Li", chesscom: "Cc" };

function row(meta, accounts, showSite) {
  const mine = accountColor(meta, accounts);
  const tr = document.createElement("tr");
  tr.dataset.key = `${meta.site}|${meta.game_id}`;
  let opponentCell;
  let resultCell;
  if (mine) {
    const opp = mine.color === "white" ? "black" : "white";
    const elo = meta[`${opp}_elo`] ? ` (${meta[`${opp}_elo`]})` : "";
    opponentCell = `<span class="color-dot ${mine.color}" title="Tu avais les ${
      mine.color === "white" ? "blancs" : "noirs"
    }"></span>${escapeHtml(meta[opp])}${elo}`;
    const o = outcome(meta.result, mine.color);
    resultCell = `<span class="res-${o}" title="${OUTCOME_TEXT[o].label}">${OUTCOME_TEXT[o].symbol}</span>`;
  } else {
    opponentCell = `${escapeHtml(meta.white)} – ${escapeHtml(meta.black)}`;
    resultCell = escapeHtml(meta.result);
  }
  const site = showSite
    ? `<span class="site-tag" title="${siteLabel(meta.site)}">${SITE_TAGS[meta.site] ?? "?"}</span>`
    : "";
  tr.innerHTML = `<td>${shortDate(meta.date)}</td><td title="${escapeHtml(
    meta.opening ?? "",
  )}">${site}${opponentCell}</td><td>${resultCell}</td><td>${timeControl(meta.time_control)}</td>`;
  return tr;
}

export function createGameList(tbody, onSelect) {
  let selectedKey = null;
  tbody.addEventListener("click", (event) => {
    const tr = event.target.closest("tr");
    if (!tr) return;
    onSelect(tr.dataset.key);
  });
  return {
    /** Remplace (`append=false`) ou complète la liste. */
    render(games, accounts, { append = false, showSite = false } = {}) {
      if (!append) tbody.replaceChildren();
      for (const meta of games) tbody.append(row(meta, accounts, showSite));
      this.select(selectedKey);
    },
    select(key) {
      selectedKey = key;
      for (const tr of tbody.children) tr.classList.toggle("selected", tr.dataset.key === key);
    },
  };
}
