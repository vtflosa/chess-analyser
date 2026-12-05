// Point d'entrée : écran d'accueil (liste) ↔ écran de partie, comptes, synchro, arrière-plan.

import * as api from "./api.js";
import { escapeHtml, sameName, siteLabel } from "./format.js";
import { createGameScreen } from "./game.js";
import { createHome, setPlayerHeader } from "./home.js";
import { categoryIcon } from "./icons.js";
import { setupNavigation } from "./navigation.js";
import { createSettings } from "./settings.js";
import { configureSound } from "./sound.js";

const PAGE_SIZE = 100;
// Mise à jour automatique (ouverture, changement de compte) : un compte mis à jour il y a
// moins de 5 min est sauté, pour ne pas solliciter les sites (Lichess répond vite en 429).
const AUTO_SYNC_MIN_INTERVAL_MS = 5 * 60 * 1000;
const ADD_ACCOUNT = "__add__";
const EDIT_ACCOUNT = "__edit__";

const $ = (id) => document.getElementById(id);

const state = {
  players: [],
  accounts: [], // comptes de tous les joueurs : { site, username, … }
  filter: null, // player_id du joueur affiché, ou null pour tous les comptes
  editing: null, // player_id modifié dans le formulaire, ou null pour un nouveau compte
  loaded: 0,
  total: 0,
  sort: { key: "date", descending: true }, // colonne de tri du tableau (tri fait par Python)
  syncing: false,
  recent: null, // préparation à l'avance des dernières parties (publiée par Python)
  pendingSync: null, // comptes à mettre à jour dès la fin de la synchro en cours
  background: null,
};

// --- Barre d'état ----------------------------------------------------------------------

/** Message de la barre d'état ; `progress` (0 à 1) remplit la barre de gauche à droite. */
function status(message, isError = false, progress = null) {
  $("status-text").textContent = message;
  $("status").classList.toggle("error", isError);
  const bar = $("status-progress");
  bar.hidden = progress === null;
  if (progress !== null) bar.style.width = `${Math.round(Math.min(1, Math.max(0, progress)) * 100)}%`;
}

const errorText = (error) => error?.message ?? String(error);

// --- Écrans ----------------------------------------------------------------------------

const home = createHome($("games-body"), (meta) => openGame(meta));
const game = createGameScreen({ status });

const isGameShown = () => !$("game").hidden && !$("settings-dialog").open && !$("help-dialog").open;

createSettings({ status, onChange: (kind) => game.settingsChanged(kind) });

/**
 * Clic sur le fond assombri autour d'une fenêtre (Paramètres, Aide) = ✕ : elle se ferme.
 * Le fond appartient au `<dialog>` : le clic est hors de son cadre. Il doit commencer et
 * finir dehors, sinon un curseur glissé puis relâché au-dehors fermerait la fenêtre.
 */
function closeOnBackdrop(dialog) {
  const outside = (event) => {
    if (event.target !== dialog) return false;
    const r = dialog.getBoundingClientRect();
    return event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom;
  };
  let pressedOutside = false;
  dialog.addEventListener("pointerdown", (event) => {
    pressedOutside = outside(event);
  });
  dialog.addEventListener("click", (event) => {
    if (pressedOutside && outside(event)) dialog.close();
    pressedOutside = false;
  });
}

closeOnBackdrop($("settings-dialog"));
closeOnBackdrop($("help-dialog"));

// --- Aide et raccourcis (bouton « ? Aide », F1 ou ?) ------------------------------------

// Icônes des catégories dans l'aide (dessinées en SVG par icons.js, sans appel à Python).
for (const element of document.querySelectorAll("[data-cat-icon]")) {
  element.innerHTML = categoryIcon(element.dataset.catIcon, 18);
}

function openHelp() {
  const help = $("help-dialog");
  if (help.open) return;
  if ($("settings-dialog").open) $("settings-dialog").close();
  help.showModal();
}

for (const button of document.querySelectorAll(".help-open")) button.addEventListener("click", openHelp);
document.addEventListener("keydown", (event) => {
  const tag = event.target.tagName;
  if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
  if (event.key === "F1" || (event.key === "?" && !event.ctrlKey && !event.altKey)) {
    event.preventDefault();
    openHelp();
  }
});

/** Écran affiché : la préparation à l'avance (Python) laisse la place à la partie ouverte. */
const announce = (screen) => api.setScreen(screen).catch(() => {});

async function openGame(meta) {
  announce("game");
  $("home").hidden = true;
  $("game").hidden = false;
  game.shown();
  try {
    await game.open(meta, viewAccounts());
    game.shown();
  } catch (error) {
    showHome(); // sinon l'écran reste sur la partie précédente
    status(errorText(error), true);
  }
}

function showHome() {
  game.close();
  announce("home"); // reprise de la préparation à l'avance
  $("game").hidden = true;
  $("home").hidden = false;
  renderBackground();
}

async function openFreeBoard() {
  announce("free");
  $("home").hidden = true;
  $("game").hidden = false;
  game.shown();
  try {
    await game.openFree();
    game.shown();
  } catch (error) {
    showHome();
    status(errorText(error), true);
  }
}

$("back-button").addEventListener("click", showHome);
$("free-board-button").addEventListener("click", openFreeBoard);
// Échap : sort d'abord d'une variante de l'échiquier d'analyse, puis revient à la liste.
const back = () => game.escape() || showHome();
setupNavigation(document.querySelector(".controls"), { ...game.actions, back }, isGameShown);

// --- Comptes (joueurs) -----------------------------------------------------------------
// Un joueur = une personne, avec un pseudo Lichess et/ou Chess.com (différents possibles).

const accountsOf = (players) => players.flatMap((p) => p.accounts);
const syncTargets = (accounts) => accounts.map((a) => ({ site: a.site, username: a.username }));

/** « Pionnier · Lichess + Chess.com », « flo (Lichess) · flo_cc (Chess.com) », « x · Lichess ». */
function playerLabel(p) {
  if (p.lichess && p.chesscom) {
    return sameName(p.lichess, p.chesscom)
      ? `${p.lichess} · Lichess + Chess.com`
      : `${p.lichess} (Lichess) · ${p.chesscom} (Chess.com)`;
  }
  return p.lichess ? `${p.lichess} · Lichess` : `${p.chesscom} · Chess.com`;
}

function renderAccounts() {
  const select = $("account-select");
  const options = [`<option value="">Tous les comptes</option>`];
  for (const p of state.players) {
    options.push(`<option value="${p.player_id}">${escapeHtml(playerLabel(p))} (${p.game_count})</option>`);
  }
  if (state.filter) options.push(`<option value="${EDIT_ACCOUNT}">✎ Modifier ce compte…</option>`);
  options.push(`<option value="${ADD_ACCOUNT}">+ Ajouter un compte…</option>`);
  select.innerHTML = options.join("");
  select.value = state.filter ? String(state.filter) : "";
  select.hidden = state.players.length === 0 || !$("account-form").hidden;
  if (state.players.length === 0) openAccountForm(null);
  $("account-cancel").hidden = state.players.length === 0;
  $("sync-button").disabled = state.accounts.length === 0 && !state.syncing;
}

async function loadAccounts() {
  state.players = await api.getPlayers();
  state.accounts = accountsOf(state.players);
  if (state.filter && !state.players.some((p) => p.player_id === state.filter)) state.filter = null;
  renderAccounts();
}

/** Formulaire à deux pseudos : `player` à modifier, ou `null` pour un nouveau compte. */
function openAccountForm(player) {
  state.editing = player?.player_id ?? null;
  $("lichess-username").value = player?.lichess ?? "";
  $("chesscom-username").value = player?.chesscom ?? "";
  $("account-submit").textContent = player ? "Enregistrer" : "Ajouter";
  resetDelete();
  $("account-delete").hidden = !player;
  $("account-form").hidden = false;
  $("account-select").hidden = true; // le formulaire remplace le menu le temps de la saisie
  $("lichess-username").focus();
}

function closeAccountForm() {
  $("account-form").hidden = true;
  $("account-select").hidden = state.players.length === 0;
  state.editing = null;
  resetDelete();
}

// Retrait d'un compte : un premier clic demande confirmation (nombre de parties supprimées).
let confirmDelete = false;

function resetDelete() {
  confirmDelete = false;
  $("account-delete").textContent = "Retirer ce compte";
  $("account-delete").classList.remove("danger");
}

$("account-delete").addEventListener("click", async () => {
  const player = state.players.find((p) => p.player_id === state.editing);
  if (!player) return;
  if (state.syncing) {
    status("Attends la fin de la mise à jour pour retirer un compte.", true);
    return;
  }
  if (!confirmDelete) {
    confirmDelete = true;
    $("account-delete").classList.add("danger");
    const n = player.game_count;
    $("account-delete").textContent = `Supprimer ${n} partie${n > 1 ? "s" : ""} ?`;
    status(`« ${playerLabel(player)} » sera retiré et ses parties supprimées de la base.`);
    return;
  }
  try {
    const { deleted_games: n } = await api.deletePlayer(player.player_id);
    const plural = n > 1 ? "s" : "";
    status(`Compte « ${playerLabel(player)} » retiré : ${n} partie${plural} supprimée${plural}.`);
    if (state.filter === player.player_id) state.filter = null;
    closeAccountForm();
    await loadAccounts();
    await loadGames();
  } catch (error) {
    resetDelete();
    status(errorText(error), true);
  }
});

$("account-select").addEventListener("change", async (event) => {
  const value = event.target.value;
  if (value === ADD_ACCOUNT || value === EDIT_ACCOUNT) {
    event.target.value = state.filter ? String(state.filter) : "";
    openAccountForm(value === EDIT_ACCOUNT ? state.players.find((p) => p.player_id === state.filter) : null);
    return;
  }
  closeAccountForm();
  state.filter = value ? Number(value) : null;
  renderAccounts();
  const saved = api.setLastPlayer(state.filter).catch(() => {});
  try {
    await saved; // les parties à préparer sont celles du compte affiché
    await loadGames();
  } catch (error) {
    status(errorText(error), true);
  }
  autoSync();
});

/** Comptes du compte affiché (tous les comptes si « Tous les comptes »). */
function currentAccounts() {
  const player = state.players.find((p) => p.player_id === state.filter);
  return player ? player.accounts : state.accounts;
}

/**
 * Comptes d'où l'on regarde une partie, par priorité : ceux du compte affiché d'abord. Une partie
 * entre deux comptes enregistrés s'affichait toujours vue du premier (résultat, précision).
 */
const viewAccounts = () => [...currentAccounts(), ...state.accounts];

/**
 * Met à jour les comptes affichés, sauf ceux mis à jour il y a moins de 5 min. Rien à télécharger :
 * les dernières parties sont préparées tout de suite (sinon, dès qu'elles sont arrivées).
 */
function autoSync(accounts = currentAccounts()) {
  const now = Date.now();
  const stale = accounts.filter(
    (a) => !a.synced_at || now - Date.parse(a.synced_at) > AUTO_SYNC_MIN_INTERVAL_MS,
  );
  if (!stale.length || state.syncing) api.prepareRecent().catch(() => {});
  if (!stale.length) return;
  if (state.syncing) {
    state.pendingSync = accounts; // relancé à la fin de la synchro en cours
    return;
  }
  runSync(syncTargets(stale));
}

$("account-cancel").addEventListener("click", closeAccountForm);

$("account-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const lichess = $("lichess-username").value.trim();
  const chesscom = $("chesscom-username").value.trim();
  if (!lichess && !chesscom) {
    status("Indique au moins un pseudo : Lichess, Chess.com ou les deux.", true);
    $("lichess-username").focus();
    return;
  }
  let player;
  try {
    player = await api.savePlayer(state.editing, lichess || null, chesscom || null);
  } catch (error) {
    status(errorText(error), true);
    return;
  }
  // Le compte est enregistré : en cas d'erreur de téléchargement (pseudo mal tapé), le
  // formulaire reste ouvert sur ce compte pour corriger.
  state.editing = player.player_id;
  $("account-submit").textContent = "Enregistrer";
  $("account-delete").hidden = false;
  state.filter = player.player_id;
  api.setLastPlayer(state.filter).catch(() => {});
  await loadAccounts();
  await stopSync(); // mise à jour automatique en cours : ce compte passe d'abord
  if (await runSync(syncTargets(player.accounts))) closeAccountForm();
  renderAccounts();
});

// --- Liste des parties -------------------------------------------------------------------

let listToken = 0;

async function loadGames({ append = false } = {}) {
  const token = ++listToken;
  const offset = append ? state.loaded : 0;
  const { key, descending } = state.sort;
  const { total, games } = await api.listGames(state.filter, PAGE_SIZE, offset, key, descending);
  // Autre compte, autre tri ou 2e clic sur « Charger plus » entre-temps : réponse périmée.
  if (token !== listToken) return;
  state.total = total;
  state.loaded = offset + games.length;
  const showPlayer = state.filter === null; // « Tous les comptes »
  setPlayerHeader($("player-col"), showPlayer);
  home.render(games, viewAccounts(), { append, showPlayer });
  $("games-count").textContent = total ? `${total} partie${total > 1 ? "s" : ""}` : "";
  $("load-more").hidden = state.loaded >= total;
  $("games-empty").hidden = total > 0;
}

$("load-more").addEventListener("click", () => {
  loadGames({ append: true }).catch((error) => status(errorText(error), true));
});

/** Flèche ▲ ▼ sur la colonne triée (`aria-sort`, dessinée en CSS). */
function renderSort() {
  for (const th of document.querySelectorAll("table.games th[data-sort]")) {
    const active = th.dataset.sort === state.sort.key;
    th.setAttribute("aria-sort", active ? (state.sort.descending ? "descending" : "ascending") : "none");
  }
}

// Clic sur un titre : tri sur cette colonne (sens habituel de la colonne d'abord :
// `data-desc` = du plus grand au plus petit), nouveau clic = sens inverse.
document.querySelector("table.games thead").addEventListener("click", (event) => {
  const th = event.target.closest("th[data-sort]");
  if (!th) return;
  const key = th.dataset.sort;
  const descending = key === state.sort.key ? !state.sort.descending : th.hasAttribute("data-desc");
  state.sort = { key, descending };
  renderSort();
  $("games-body").closest(".games-scroll").scrollTop = 0;
  loadGames().catch((error) => status(errorText(error), true));
});
renderSort();

// --- Synchronisation ---------------------------------------------------------------------

let syncIdle = []; // promesses en attente de la fin de la synchro

/** Annule la synchro en cours (parties reçues gardées) et attend qu'elle soit finie. */
function stopSync() {
  if (!state.syncing) return Promise.resolve();
  state.pendingSync = null;
  api.cancelSync();
  return new Promise((resolve) => syncIdle.push(resolve));
}

function setSyncing(running) {
  state.syncing = running;
  if (!running) {
    for (const resolve of syncIdle) resolve();
    syncIdle = [];
  }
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
    const pending = state.pendingSync;
    state.pendingSync = null;
    if (pending) {
      // comptes à jour depuis : `autoSync` les saute
      const fresh = state.accounts.filter((a) =>
        pending.some((p) => p.site === a.site && sameName(p.username, a.username)),
      );
      setTimeout(() => autoSync(fresh), 0);
    }
  }
}

$("sync-button").addEventListener("click", () => {
  if (state.syncing) {
    api.cancelSync();
    status("Annulation…");
    return;
  }
  // « Mettre à jour » revient au tri par date, partie la plus récente en haut.
  state.sort = { key: "date", descending: true };
  renderSort();
  // Compte affiché d'abord : ses parties arrivent, sont analysées et préparées plus tôt.
  runSync(syncTargets([...new Set(viewAccounts())]));
});

// --- Analyse d'arrière-plan ----------------------------------------------------------------

/** « Préparation de la dernière partie : 12/34 » (commentaires et voix, avant de l'ouvrir). */
function preparingText(r) {
  const many = r.games_left > 1;
  const what = many ? `des ${r.games_left} dernières parties` : "de la dernière partie";
  return `Préparation ${what}${r.total ? ` : ${r.done}/${r.total}` : "…"}`;
}

function renderBackground() {
  const b = state.background;
  const text = $("bg-text");
  const toggle = $("bg-toggle");
  if (!b) {
    text.textContent = "";
    toggle.hidden = true;
    return;
  }
  const preparing = state.recent?.running ? state.recent : null;
  toggle.hidden = Boolean(b.error) || (b.done >= b.total && !preparing && !b.paused);
  toggle.textContent = b.paused ? "▶" : "⏸";
  toggle.title = b.paused ? "Reprendre l'analyse" : "Mettre l'analyse en pause";
  if (b.error) {
    text.textContent = b.error;
    text.classList.add("error");
    return;
  }
  text.classList.remove("error");
  if (b.done >= b.total && b.paused) text.textContent = "Préparation en pause";
  else if (b.done >= b.total && preparing) text.textContent = preparingText(preparing);
  else if (b.done >= b.total) text.textContent = `Toutes les parties sont analysées (${b.total})`;
  else if (b.paused) text.textContent = `Analyse en pause : ${b.done}/${b.total}`;
  else text.textContent = `Analyse : ${b.done}/${b.total}`;
}

api.onState("background", (value) => {
  state.background = value;
  renderBackground();
});

api.onState("recent", (value) => {
  state.recent = value;
  renderBackground();
});

api.onState("summary", (value) => home.updateSummary(value.site, value.game_id, value.summary));

// --- Coach en service (à droite de la barre d'état) --------------------------------------

/** Modèle du coach qui répond : le privilégié, un repli (orange) ou aucun (rouge). */
function renderCoachStatus(s) {
  const el = $("coach-status");
  el.hidden = !s;
  if (!s) return;
  el.className = `coach-status ${s.state}`;
  const why = s.reason ? ` — ${s.reason}` : "";
  if (s.state === "ok") el.textContent = `💬 Coach : ${s.active.label}`;
  else if (s.state === "fallback") el.textContent = `⚠ Coach en repli : ${s.active.label}${why}`;
  else el.textContent = `⚠ Coach indisponible${why}`;
  const lines = [];
  if (s.active) lines.push(`En service : ${s.active.label} (${s.active.model})`);
  if (s.state !== "ok" && s.preferred) lines.push(`Privilégié : ${s.preferred.label} (${s.preferred.model})`);
  if (s.reason) lines.push(s.reason);
  lines.push(s.source === "test" ? "D'après le test des clés." : "D'après le dernier commentaire.");
  lines.push("Clic : ⚙ Paramètres");
  el.title = lines.join("\n");
}

$("coach-status").addEventListener("click", () => document.querySelector(".settings-open").click());

// --- Mise à jour (installation seulement, à droite de la barre d'état) -------------------

const modifications = (n) => `${n} modification${n > 1 ? "s" : ""}`;

/** Mise à jour en cours d'installation, installée (clic : redémarrer), nouveautés après une
 * mise à jour, ou souci. Rien pour « à jour », « tests en cours » et « hors ligne » (nouvel
 * essai plus tard). */
function renderUpdateStatus(s) {
  const el = $("update-status");
  el.hidden = !s || !["installing", "ready", "updated", "tests_failed", "error"].includes(s.state);
  if (el.hidden) return;
  el.className = `coach-status update-status ${s.state}`;
  const titles = s.titles ?? [];
  const list = titles.map((t) => `• ${t}`).join("\n");
  if (s.state === "ready") {
    const what = titles.length ? ` (${modifications(titles.length)})` : "";
    el.textContent = `⬆ Mise à jour installée${what} · Redémarrer`;
    el.title = [s.message, list, "Clic : redémarrer maintenant (sinon, au prochain lancement)."]
      .filter(Boolean)
      .join("\n\n");
  } else if (s.state === "installing") {
    el.textContent = "⬇ Installation de la mise à jour…";
    el.title = `${s.message}\nElle sera active au prochain lancement. Clic : masquer.`;
  } else if (s.state === "updated") {
    const more = titles.length > 1 ? ` (+${titles.length - 1})` : "";
    el.textContent = titles.length ? `✓ Mis à jour : ${titles[0]}${more}` : "✓ Mis à jour";
    el.title = [`Nouveautés de cette version${s.current ? ` (${s.current})` : ""} :`, list, "Clic : masquer."]
      .filter(Boolean)
      .join("\n");
  } else {
    el.textContent = s.state === "tests_failed" ? "⚠ Mise à jour en attente" : "⚠ Mise à jour impossible";
    el.title = `${s.message}\nClic : masquer.`;
  }
}

$("update-status").addEventListener("click", async () => {
  const el = $("update-status");
  if (!el.classList.contains("ready")) {
    el.hidden = true;
    return;
  }
  try {
    status("Redémarrage sur la nouvelle version…");
    await api.restartApp();
  } catch (error) {
    status(errorText(error), true);
  }
});
api.onState("update", renderUpdateStatus);
api.onState("coach", renderCoachStatus);
api.onState("analysis", (value) => game.onProgress(value));
api.onState("comments", (value) => game.onComments(value));
api.onState("speech", (value) => game.onSpeech(value));
api.onState("live", (value) => game.onLive(value));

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
  // Après la connexion à Python : le test du coach du démarrage est peut-être déjà fini.
  api.coachStatus().then(renderCoachStatus).catch(() => {});
  api.updateStatus().then(renderUpdateStatus).catch(() => {});
  api
    .appInfo()
    .then((info) => {
      $("help-version").textContent = `Analyseur d'échecs ${info.version}`;
      $("help-project").href = info.url;
      $("help-project").hidden = false;
    })
    .catch(() => {});
  try {
    await loadAccounts();
    api.getSettings().then((s) => configureSound(s.sound)).catch(() => {}); // son des pièces
    const last = await api.getLastPlayer();
    if (state.players.some((p) => p.player_id === last)) {
      state.filter = last;
      renderAccounts();
    }
    await loadGames();
    state.background = await api.backgroundStatus();
    renderBackground();
    status(
      state.players.length
        ? "Prêt."
        : "Indique ton pseudo Lichess, Chess.com ou les deux pour commencer.",
    );
    autoSync(); // parties du compte affiché, sans attendre « Mettre à jour »
  } catch (error) {
    status(errorText(error), true);
  }
}

start();
