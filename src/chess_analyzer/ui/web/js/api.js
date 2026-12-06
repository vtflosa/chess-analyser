// Accès à l'API Python (pywebview.api), ou aux données factices hors de l'application.
// Toute la logique est côté Python : ces fonctions ne font que transmettre.

import { mockApi } from "./mock.js";

let backend = null;
let isMock = false;
let subscriptions = []; // [clé, fonction] demandés avant la connexion à Python
// Attente de pywebview : longue dans l'application (PC lent), courte dans un navigateur, où il
// n'arrivera jamais. WebKitGTK expose le pont de pywebview dès le début de la page.
const APP_TIMEOUT_MS = 30000;
const BROWSER_TIMEOUT_MS = 1500;

function waitForPywebview(timeoutMs) {
  return new Promise((resolve) => {
    if (window.pywebview?.api) {
      resolve(true);
      return;
    }
    const timer = setTimeout(() => resolve(false), timeoutMs);
    window.addEventListener(
      "pywebviewready",
      () => {
        clearTimeout(timer);
        resolve(true);
      },
      { once: true },
    );
  });
}

/** Se connecte à Python ; renvoie false si on tourne dans un simple navigateur. */
export async function connect() {
  const inApp = Boolean(window.webkit?.messageHandlers?.jsBridge);
  const real = await waitForPywebview(inApp ? APP_TIMEOUT_MS : BROWSER_TIMEOUT_MS);
  backend = real ? window.pywebview.api : mockApi;
  isMock = !real;
  const pending = subscriptions;
  subscriptions = null;
  for (const [key, callback] of pending) onState(key, callback);
  return real;
}

/** Appelle `callback(valeur)` à chaque changement de `pywebview.state[key]`. */
export function onState(key, callback) {
  if (subscriptions) {
    subscriptions.push([key, callback]); // `window.pywebview` n'existe peut-être pas encore
    return;
  }
  if (isMock) {
    mockApi.onState(key, callback);
    return;
  }
  window.pywebview.state.addEventListener("change", (event) => {
    if (event.detail.key === key) callback(event.detail.value);
  });
}

export const getPlayers = () => backend.get_players();
export const getLastPlayer = () => backend.get_last_player();
export const setLastPlayer = (playerId) => backend.set_last_player(playerId);
export const savePlayer = (playerId, lichess, chesscom) => backend.save_player(playerId, lichess, chesscom);
export const deletePlayer = (playerId) => backend.delete_player(playerId);
export const listGames = (playerId, limit, offset, sort, descending) =>
  backend.list_games(playerId, limit, offset, sort, descending);
export const openGame = (site, gameId, username) => backend.open_game(site, gameId, username);
export const sync = (accounts) => backend.sync(accounts);
export const cancelSync = () => backend.cancel_sync();
export const analyseGame = (site, gameId) => backend.analyse_game(site, gameId);
export const setBackgroundPaused = (paused) => backend.set_background_paused(paused);
export const backgroundStatus = () => backend.background_status();
// Échiquier d'analyse : Python valide les coups et donne les cases atteignables (`dests`).
export const startPosition = () => backend.start_position();
export const exploreMove = (fen, uci, chess960) => backend.explore_move(fen, uci, chess960);
// Branches « Expliquer » / « Meilleur » : la suite (UCI) jouée par Python.
export const playLine = (fen, ucis, chess960) => backend.play_line(fen, ucis, chess960);
// Analyse en direct de la position affichée : résultats publiés dans `state.live`.
export const liveAnalyse = (fen, chess960) => backend.live_analyse(fen, chess960);
export const liveStop = () => backend.live_stop();
export const setLive = (changes) => backend.set_live(changes);
// `viewer` : couleur du joueur à qui le coach parle (un coup de l'autre camp = « ton adversaire »).
export const comment = (site, gameId, ply, viewer, retry = false) =>
  backend.comment(site, gameId, ply, viewer, retry);
export const getSettings = () => backend.get_settings();
export const setCoachStyle = (style) => backend.set_coach_style(style);
export const prepareComments = (site, gameId, color) => backend.prepare_comments(site, gameId, color);
export const stopComments = () => backend.stop_comments();
// Dernières parties préparées à l'avance (`state.recent`) : elle laisse la place à la partie
// ouverte. Deux appels peuvent se doubler en route : `seq` croissant, le plus récent l'emporte.
let screenSeq = 0;
export const setScreen = (screen) => {
  screenSeq = Math.max(screenSeq + 1, Date.now());
  return backend.set_screen(screen, screenSeq);
};
export const prepareRecent = () => backend.prepare_recent();
export const setPrepare = (enabled) => backend.set_prepare(enabled);
export const testCoach = (force) => backend.test_coach(force);
export const coachStatus = () => backend.coach_status();
export const updateStatus = () => backend.update_status();
export const appInfo = () => backend.app_info();
export const restartApp = () => backend.restart_app();
export const checkUpdates = () => backend.check_updates();
export const setAutoUpdate = (enabled) => backend.set_auto_update(enabled);
export const setCoachModels = (models) => backend.set_coach_models(models);
export const setClaude = (changes) => backend.set_claude(changes);
export const setApiKey = (provider, key) => backend.set_api_key(provider, key);
export const speak = (site, gameId, ply, viewer) => backend.speak(site, gameId, ply, viewer);
export const setSpeech = (changes) => backend.set_speech(changes);
export const setSound = (changes) => backend.set_sound(changes);
export const setArrows = (mode) => backend.set_arrows(mode);
export const deleteVoice = (name) => backend.delete_voice(name);
export const cacheUsage = () => backend.cache_usage();
export const setCacheBudget = (maxMb) => backend.set_cache_budget(maxMb);
export const clearCache = () => backend.clear_cache();
