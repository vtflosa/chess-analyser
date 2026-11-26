// Point d'entrée : écran d'accueil (liste) ↔ écran de partie, comptes, synchro, arrière-plan.

import * as api from "./api.js";
import { escapeHtml, sameName, siteLabel } from "./format.js";
import { createGameScreen } from "./game.js";
import { createHome } from "./home.js";
import { setupNavigation } from "./navigation.js";
import { createSettings } from "./settings.js";

const PAGE_SIZE = 100;
const ADD_ACCOUNT = "__add__";

const $ = (id) => document.getElementById(id);

const state = {
  accounts: [],
  filter: null, // { site, username } ou null pour tous les comptes
  loaded: 0,
  total: 0,
  syncing: false,
  background: null,
};

// --- Barre d'état ----------------------------------------------------------------------

function status(message, isError = false) {
  const el = $("status");
  el.textContent = message;
  el.classList.toggle("error", isError);
}

const errorText = (error) => error?.message ?? String(error);

// --- Écrans ----------------------------------------------------------------------------

const home = createHome($("games-body"), (meta) => openGame(meta));
const game = createGameScreen({ status });

const isGameShown = () => !$("game").hidden && !$("settings-dialog").open;

createSettings({ status, onChange: (kind) => game.settingsChanged(kind) });

async function openGame(meta) {
  $("home").hidden = true;
  $("game").hidden = false;
  game.shown();
  try {
    await game.open(meta, state.accounts);
    game.shown();
  } catch (error) {
    status(errorText(error), true);
  }
}

function showHome() {
  game.close();
  $("game").hidden = true;
  $("home").hidden = false;
  renderBackground();
}

$("back-button").addEventListener("click", showHome);
setupNavigation(document.querySelector(".controls"), { ...game.actions, back: showHome }, isGameShown);

// --- Comptes ---------------------------------------------------------------------------

const accountKey = (a) => `${a.site}|${a.username}`;

function renderAccounts() {
  const select = $("account-select");
  const options = [`<option value="">Tous les comptes</option>`];
  for (const a of state.accounts) {
    options.push(
      `<option value="${escapeHtml(accountKey(a))}">${escapeHtml(a.username)} · ${siteLabel(a.site)} (${a.game_count})</option>`,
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
  if (await runSync([account])) {
    $("add-username").value = "";
    state.filter =
      state.accounts.find((a) => a.site === account.site && sameName(a.username, account.username)) ?? null;
    renderAccounts();
    await loadGames();
  }
});

// --- Liste des parties -------------------------------------------------------------------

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
  home.render(games, state.accounts, { append });
  $("games-count").textContent = total ? `${total} partie${total > 1 ? "s" : ""}` : "";
  $("load-more").hidden = state.loaded >= total;
  $("games-empty").hidden = total > 0;
}

$("load-more").addEventListener("click", () => loadGames({ append: true }));

// --- Synchronisation ---------------------------------------------------------------------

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
    const plural = added > 1 ? "s" : "";
    if (result.cancelled) {
      status(`Mise à jour annulée (${added} partie${plural} ajoutée${plural}).`);
    } else if (errors.length) {
      status(errors.map((r) => `${siteLabel(r.site)} / ${r.username} : ${r.error}`).join(" · "), true);
    } else {
      status(`Mise à jour terminée : ${added} nouvelle${plural} partie${plural}.`);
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

// --- Analyse d'arrière-plan ----------------------------------------------------------------

function renderBackground() {
  const b = state.background;
  const text = $("bg-text");
  const toggle = $("bg-toggle");
  if (!b) {
    text.textContent = "";
    toggle.hidden = true;
    return;
  }
  toggle.hidden = Boolean(b.error) || b.done >= b.total;
  toggle.textContent = b.paused ? "▶" : "⏸";
  toggle.title = b.paused ? "Reprendre l'analyse" : "Mettre l'analyse en pause";
  if (b.error) {
    text.textContent = b.error;
    text.classList.add("error");
    return;
  }
  text.classList.remove("error");
  if (b.done >= b.total) text.textContent = `Toutes les parties sont analysées (${b.total})`;
  else if (b.paused) text.textContent = `Analyse en pause : ${b.done}/${b.total}`;
  else text.textContent = `Analyse : ${b.done}/${b.total}`;
}

api.onState("background", (value) => {
  state.background = value;
  renderBackground();
});

api.onState("summary", (value) => home.updateSummary(value.site, value.game_id, value.summary));
api.onState("analysis", (value) => game.onProgress(value));
api.onState("speech", (value) => game.onSpeech(value));

$("bg-toggle").addEventListener("click", async () => {
  if (!state.background) return;
  try {
    state.background = await api.setBackgroundPaused(!state.background.paused);
    renderBackground();
  } catch (error) {
    status(errorText(error), true);
  }
});

// --- Démarrage ------------------------------------------------------------------------------

async function start() {
  const real = await api.connect();
  $("mock-banner").hidden = real;
  try {
    await loadAccounts();
    await loadGames();
    state.background = await api.backgroundStatus();
    renderBackground();
    status(state.accounts.length ? "Prêt." : "Ajoute un compte Lichess ou Chess.com pour commencer.");
  } catch (error) {
    status(errorText(error), true);
  }
}

start();
