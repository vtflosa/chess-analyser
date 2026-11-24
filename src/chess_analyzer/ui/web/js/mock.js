// Faux backend pour développer l'interface dans un navigateur (python -m http.server).
// Les données viennent de mock-data.js, généré par Python à partir des fixtures de tests.

import { ACCOUNTS, GAMES, VIEWS } from "./mock-data.js";

const listeners = {};

function publish(key, value) {
  for (const callback of listeners[key] ?? []) callback(value);
}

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
  async sync(accounts) {
    publish("sync", { running: true, report: null });
    for (const [i, account] of accounts.entries()) {
      await new Promise((r) => setTimeout(r, 400));
      publish("sync", { running: true, report: { ...account, fetched: 50 * (i + 1), added: 0 } });
    }
    const reports = accounts.map((a) => ({ ...a, fetched: 1, added: 0, completed: true, error: null }));
    publish("sync", { running: false, cancelled: false, reports });
    return { cancelled: false, reports };
  },
  async cancel_sync() {},
};
