// Point d'entrée de l'interface : état de l'écran et enchaînement des actions.

import * as api from "./api.js";
import { createBoard } from "./board.js";
import { escapeHtml, longDate, sameName, siteLabel, timeControl } from "./format.js";
import { accountColor, createGameList } from "./games.js";
import { createMoveList } from "./moves.js";
import { setupNavigation } from "./navigation.js";

const PAGE_SIZE = 100;
const ADD_ACCOUNT = "__add__";

const $ = (id) => document.getElementById(id);

const state = {
  accounts: [],
  filter: null, // { site, username } ou null pour tous les comptes
  loaded: 0,
  total: 0,
  view: null, // partie ouverte (game_view côté Python)
  ply: 0,
  orientation: "white",
  syncing: false,
};

const board = createBoard($("board"));
const gameList = createGameList($("games-body"), (key) => openGame(key));
const moveList = createMoveList($("moves"), (ply) => goTo(ply));

// --- Barre d'état ----------------------------------------------------------------------

function status(message, isError = false) {
  const el = $("status");
  el.textContent = message;
  el.classList.toggle("error", isError);
}

function errorText(error) {
  return error?.message ?? String(error);
}

// --- Comptes -----------------------------------------------------------------------------

function accountKey(a) {
  return `${a.site}|${a.username}`;
}

function renderAccounts() {
  const select = $("account-select");
  const options = [`<option value="">Tous les comptes</option>`];
  for (const a of state.accounts) {
    options.push(
      `<option value="${escapeHtml(accountKey(a))}">${escapeHtml(a.username)} · ${siteLabel(
        a.site,
      )} (${a.game_count})</option>`,
    );
  }
  options.push(`<option value="${ADD_ACCOUNT}">+ Ajouter un compte…</option>`);
  select.innerHTML = options.join("");
  select.value = state.filter ? accountKey(state.filter) : "";
  $("add-account").hidden = state.accounts.length > 0;
  $("sync-button").disabled = state.accounts.length === 0 && !state.syncing;
}

async function loadAccounts() {
  state.accounts = await api.getAccounts();
  if (state.filter && !state.accounts.some((a) => accountKey(a) === accountKey(state.filter))) {
    state.filter = null;
  }
  renderAccounts();
}

$("account-select").addEventListener("change", async (event) => {
  const value = event.target.value;
  if (value === ADD_ACCOUNT) {
    $("add-account").hidden = false;
    $("add-username").focus();
    event.target.value = state.filter ? accountKey(state.filter) : "";
    return;
  }
  state.filter = value ? state.accounts.find((a) => accountKey(a) === value) : null;
  await loadGames();
});

$("add-account").addEventListener("submit", async (event) => {
  event.preventDefault();
  const account = { site: $("add-site").value, username: $("add-username").value.trim() };
  if (!account.username) return;
  const ok = await runSync([account]);
  if (ok) {
    $("add-username").value = "";
    state.filter = state.accounts.find(
      (a) => a.site === account.site && sameName(a.username, account.username),
    ) ?? null;
    renderAccounts();
    await loadGames();
  }
});

// --- Liste des parties ----------------------------------------------------------------------

async function loadGames({ append = false } = {}) {
  const offset = append ? state.loaded : 0;
  const { total, games } = await api.listGames(
    state.filter?.username ?? null,
    state.filter?.site ?? null,
    PAGE_SIZE,
    offset,
  );
  state.total = total;
  state.loaded = offset + games.length;
  gameList.render(games, state.accounts, { append, showSite: !state.filter });
  $("games-count").textContent = total ? `${total} partie${total > 1 ? "s" : ""}` : "";
  $("load-more").hidden = state.loaded >= total;
  $("games-empty").hidden = total > 0;
}

$("load-more").addEventListener("click", () => loadGames({ append: true }));

// --- Partie ouverte -------------------------------------------------------------------------

async function openGame(key) {
  const [site, gameId] = key.split("|");
  gameList.select(key);
  try {
    const view = await api.openGame(site, gameId, state.filter?.username ?? null);
    // L'échiquier est tourné du côté de celui de nos comptes qui a joué la partie.
    const mine = accountColor(view.meta, state.accounts);
    state.view = view;
    state.orientation = mine ? mine.color : view.orientation;
    renderGameInfo();
    moveList.render(view.plies);
    goTo(0);
    status(`Partie ouverte : ${view.plies.length} demi-coups.`);
  } catch (error) {
    status(errorText(error), true);
  }
}

function playerLine(color) {
  const m = state.view.meta;
  const elo = m[`${color}_elo`] ? `<span class="elo">${m[`${color}_elo`]}</span>` : "";
  return `<span><span class="color-dot ${color}"></span>${escapeHtml(m[color])}${elo}</span>`;
}

function renderGameInfo() {
  const m = state.view.meta;
  $("game-header").innerHTML = `${siteLabel(m.site)} · ${timeControl(
    m.time_control,
  )} · ${longDate(m.date)}`;
  renderPlayers();
  $("opening").textContent = [m.eco, m.opening].filter(Boolean).join(" · ") || "Ouverture inconnue";
  const termination = state.view.termination ? ` — ${state.view.termination}` : "";
  $("result-line").textContent = `${m.result}${termination}`;
}

function renderPlayers() {
  const bottom = state.orientation;
  const top = bottom === "white" ? "black" : "white";
  $("player-top").innerHTML = playerLine(top);
  $("player-bottom").innerHTML = playerLine(bottom);
}

function positionAt(ply) {
  const view = state.view;
  if (ply === 0) {
    return { fen: view.start.fen, lastMove: null, turn: view.start.turn, check: view.start.check };
  }
  const p = view.plies[ply - 1];
  return { fen: p.fen, lastMove: p.last_move, turn: p.turn, check: p.check };
}

function goTo(ply) {
  if (!state.view) return;
  state.ply = Math.max(0, Math.min(ply, state.view.plies.length));
  board.show(positionAt(state.ply), state.orientation);
  moveList.highlight(state.ply);
}

setupNavigation(document.querySelector(".controls"), {
  first: () => goTo(0),
  prev: () => goTo(state.ply - 1),
  next: () => goTo(state.ply + 1),
  last: () => goTo(state.view ? state.view.plies.length : 0),
  flip: () => {
    if (!state.view) return;
    state.orientation = state.orientation === "white" ? "black" : "white";
    renderPlayers();
    goTo(state.ply);
  },
});

// --- Synchronisation ------------------------------------------------------------------------

function setSyncing(running) {
  state.syncing = running;
  const button = $("sync-button");
  button.textContent = running ? "Annuler" : "Mettre à jour";
  button.classList.toggle("primary", !running);
  button.classList.toggle("danger", running);
  button.disabled = !running && state.accounts.length === 0;
}

api.onState("sync", (value) => {
  if (value?.running && value.report) {
    const r = value.report;
    status(`${siteLabel(r.site)} / ${r.username} : ${r.fetched} parties reçues…`);
  }
});

/** Lance la synchro ; renvoie true si aucun compte n'a échoué. */
async function runSync(accounts) {
  setSyncing(true);
  status("Mise à jour en cours…");
  try {
    const result = await api.sync(accounts);
    const added = result.reports.reduce((n, r) => n + r.added, 0);
    const errors = result.reports.filter((r) => r.error);
    if (result.cancelled) {
      status(`Mise à jour annulée (${added} parties ajoutées).`);
    } else if (errors.length) {
      status(errors.map((r) => `${siteLabel(r.site)} / ${r.username} : ${r.error}`).join(" · "), true);
    } else {
      status(`Mise à jour terminée : ${added} nouvelle${added > 1 ? "s" : ""} partie${added > 1 ? "s" : ""}.`);
    }
    await loadAccounts();
    await loadGames();
    return errors.length === 0 && !result.cancelled;
  } catch (error) {
    status(errorText(error), true);
    return false;
  } finally {
    setSyncing(false);
  }
}

$("sync-button").addEventListener("click", () => {
  if (state.syncing) {
    api.cancelSync();
    status("Annulation…");
    return;
  }
  runSync(state.accounts.map((a) => ({ site: a.site, username: a.username })));
});

// --- Démarrage ------------------------------------------------------------------------------

async function start() {
  const real = await api.connect();
  $("mock-banner").hidden = real;
  try {
    await loadAccounts();
    await loadGames();
    status(state.accounts.length ? "Prêt." : "Ajoute un compte Lichess ou Chess.com pour commencer.");
  } catch (error) {
    status(errorText(error), true);
  }
}

start();
