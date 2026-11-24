// Faux backend pour développer l'interface dans un navigateur (python -m http.server).
// Les données viennent de mock-data.js (tools/make_mock_data.py : vraies analyses Stockfish).

import { ACCOUNTS, ANALYSES, GAMES, VIEWS } from "./mock-data.js";

const listeners = {};
const background = { running: false, paused: false, done: GAMES.length, total: GAMES.length, error: null };

function publish(key, value) {
  for (const callback of listeners[key] ?? []) callback(value);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const sameName = (a, b) => a && b && a.toLowerCase() === b.toLowerCase();

export const mockApi = {
  onState(key, callback) {
    (listeners[key] ??= []).push(callback);
  },
  async get_accounts() {
    return ACCOUNTS;
  },
  async list_games(username, site, limit, offset) {
    const games = GAMES.filter(
      (g) =>
        (!site || g.site === site) &&
        (!username || sameName(g.white, username) || sameName(g.black, username)),
    );
    return { total: games.length, games: games.slice(offset, offset + limit) };
  },
  async open_game(site, gameId, username) {
    const view = VIEWS[`${site}|${gameId}`];
    if (!view) throw new Error(`Partie introuvable : ${site}/${gameId}`);
    const orientation = sameName(view.meta.black, username) ? "black" : "white";
    return { ...view, orientation };
  },
  async analyse_game(site, gameId) {
    const analysis = ANALYSES[`${site}|${gameId}`];
    const total = analysis.positions.length;
    for (let done = 0; done <= total; done += 8) {
      publish("analysis", { site, game_id: gameId, done: Math.min(done, total), total });
      await sleep(60);
    }
    return analysis;
  },
  async set_background_paused(paused) {
    background.paused = paused;
    publish("background", { ...background });
    return { ...background };
  },
  async background_status() {
    return { ...background };
  },
  async sync(accounts) {
    publish("sync", { running: true, report: null });
    for (const [i, account] of accounts.entries()) {
      await sleep(400);
      publish("sync", { running: true, report: { ...account, fetched: 50 * (i + 1), added: 0 } });
    }
    const reports = accounts.map((a) => ({ ...a, fetched: 1, added: 0, completed: true, error: null }));
    publish("sync", { running: false, cancelled: false, reports });
    return { cancelled: false, reports };
  },
  async cancel_sync() {},
  async comment(site, gameId, ply) {
    await sleep(700);
    return {
      text: `Commentaire factice du coup ${ply} : dans l'application, le coach explique ici le coup à partir des faits de Stockfish.`,
      provider: "gemini",
      provider_label: "Gemini (Google)",
      model: "gemini/gemini-flash-latest",
      duration_s: 0.7,
    };
  },
  async get_settings() {
    return mockSettings;
  },
  async set_coach_style(style) {
    mockSettings.coach_style = style;
    return mockSettings;
  },
  async set_api_key(provider, key) {
    const p = mockSettings.providers.find((x) => x.id === provider);
    p.configured = Boolean(key);
    return { provider, configured: p.configured };
  },
};

const mockSettings = {
  coach_style: "coach",
  styles: [
    { value: "coach", label: "Coach qui tutoie, 3 à 5 phrases" },
    { value: "short", label: "Neutre et très court, 1 à 2 phrases" },
    { value: "detailed", label: "Détaillé et pédagogique, 6 à 8 phrases" },
  ],
  models: [
    { provider: "gemini", model: "gemini/gemini-flash-latest" },
    { provider: "mistral", model: "mistral/mistral-small-latest" },
    { provider: "groq", model: "groq/openai/gpt-oss-120b" },
  ],
  providers: [
    { id: "gemini", label: "Gemini (Google)", key_url: "https://aistudio.google.com/apikey", configured: true, in_chain: true },
    { id: "mistral", label: "Mistral", key_url: "https://console.mistral.ai/api-keys", configured: false, in_chain: true },
    { id: "groq", label: "Groq", key_url: "https://console.groq.com/keys", configured: false, in_chain: true },
    { id: "anthropic", label: "Claude (Anthropic)", key_url: "https://console.anthropic.com/settings/keys", configured: false, in_chain: false },
  ],
};
