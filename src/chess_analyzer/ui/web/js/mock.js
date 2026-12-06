// Faux backend pour développer l'interface dans un navigateur (python -m http.server).
// Les données viennent de mock-data.js (tools/make_mock_data.py : vraies analyses Stockfish).

import { ACCOUNTS, ANALYSES, GAMES, LINES, START, VIEWS } from "./mock-data.js";

const listeners = {};
const background = { running: false, paused: false, done: GAMES.length, total: GAMES.length, error: null };

function publish(key, value) {
  for (const callback of listeners[key] ?? []) callback(value);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const sameName = (a, b) => a && b && a.toLowerCase() === b.toLowerCase();

let lastPlayer = null;

// Un joueur factice par compte des données factices.
const players = ACCOUNTS.map((a, i) => ({
  player_id: i + 1,
  lichess: a.site === "lichess" ? a.username : null,
  chesscom: a.site === "chesscom" ? a.username : null,
}));

const accountsOf = (p) =>
  [
    ["lichess", p.lichess],
    ["chesscom", p.chesscom],
  ].filter(([, name]) => name);

const playsIn = (g, accounts) =>
  accounts.some(([site, name]) => g.site === site && (sameName(g.white, name) || sameName(g.black, name)));

function playerDict(p) {
  const accounts = accountsOf(p).map(([site, username]) => ({
    site,
    username,
    last_game_date: null,
    synced_at: null,
    game_count: GAMES.filter((g) => playsIn(g, [[site, username]])).length,
  }));
  const game_count = GAMES.filter((g) => playsIn(g, accountsOf(p))).length;
  return { ...p, accounts, game_count };
}

const mockCache = { maxMb: 500, empty: false };

export const mockApi = {
  onState(key, callback) {
    (listeners[key] ??= []).push(callback);
  },
  async get_last_player() {
    return lastPlayer;
  },
  async set_last_player(playerId) {
    lastPlayer = playerId;
  },
  async get_players() {
    return players.map(playerDict);
  },
  async save_player(playerId, lichess, chesscom) {
    lichess = lichess?.trim() || null;
    chesscom = chesscom?.trim() || null;
    if (!lichess && !chesscom) throw new Error("Indique au moins un pseudo (Lichess ou Chess.com)");
    let p = players.find((x) => x.player_id === playerId);
    if (!p) players.push((p = { player_id: players.length + 1 }));
    Object.assign(p, { lichess, chesscom });
    return playerDict(p);
  },
  async delete_player(playerId) {
    const i = players.findIndex((p) => p.player_id === playerId);
    if (i < 0) throw new Error(`Compte introuvable : ${playerId}`);
    const { game_count } = playerDict(players[i]);
    players.splice(i, 1);
    return { deleted_games: game_count }; // les données factices ne sont pas modifiées
  },
  async list_games(playerId, limit, offset) { // pas de tri ici : il est fait par Python
    const player = players.find((p) => p.player_id === playerId);
    const games = player ? GAMES.filter((g) => playsIn(g, accountsOf(player))) : GAMES;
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
  // Échiquier d'analyse : pas de règles d'échecs en JS, donc pas de coup joué à la main ici.
  async start_position() {
    return START;
  },
  async explore_move() {
    throw new Error("Échiquier d'analyse indisponible hors de l'application (données factices).");
  },
  // Branches « Expliquer » / « Meilleur » : suites précalculées par Python (mock-data.js).
  async play_line(fen, ucis) {
    const plies = LINES[`${fen}|${ucis.join(" ")}`];
    if (!plies) throw new Error("Branche indisponible hors de l'application (données factices).");
    return plies;
  },
  // Analyse en direct factice : l'analyse de la partie si la position y figure, publiée d'un coup.
  async live_analyse(fen) {
    let view = null;
    for (const [key, v] of Object.entries(VIEWS)) {
      const i = [v.start.fen, ...v.plies.map((p) => p.fen)].indexOf(fen);
      if (i >= 0) view = ANALYSES[key].positions[i];
    }
    view ??= { win_white: 50, eval: "+0.20", best_line: "1. e4", lines: [{ eval: "+0.20", line: "1. e4" }],
      arrows: [{ orig: "e2", dest: "e4", width: 1, opacity: 1, rank: 1 }] };
    await sleep(300);
    const time = mockSettings.live.time_s;
    publish("live", { fen, engine: "Stockfish (factice)", depth: 22, nps: 4500000, elapsed_s: time, time_s: time, done: true, error: null, view });
  },
  async live_stop() {},
  async set_live(changes) {
    Object.assign(mockSettings.live, changes);
    return mockSettings;
  },
  // Cache disque factice : parts de cache_budget.py.
  async cache_usage() {
    const parts = [["comments", "Commentaires audio de l'IA", 55, 96], ["phrases", "Phrases audio", 30, 41],
      ["games", "Analyses des parties, textes de l'IA", 10, 2.4], ["live", "Analyse en direct", 5, 1.1]];
    const MB = 1024 * 1024;
    const items = parts.map(([key, label, share, used]) => ({
      key, label, bytes: mockCache.empty ? 0 : used * MB, limit_bytes: (mockCache.maxMb * MB * share) / 100 }));
    return { max_mb: mockCache.maxMb, choices: [300, 400, 500, 600, 700, 800, 900, 1000], items,
      used_bytes: items.reduce((sum, i) => sum + i.bytes, 0), standard_bytes: 0.5 * MB };
  },
  async set_cache_budget(maxMb) {
    mockCache.maxMb = maxMb;
    return this.cache_usage();
  },
  async clear_cache() {
    mockCache.empty = true;
    return this.cache_usage();
  },
  async delete_voice(name) {
    Object.assign(mockSettings.speech.piper_voices.find((v) => v.name === name) ?? {}, { installed: false });
    return mockSettings;
  },
  async prepare_comments() {
    return { plies: [] }; // pas de préparation en tâche de fond dans le navigateur
  },
  async stop_comments() {},
  async set_screen() {},
  async prepare_recent() {},
  async set_prepare(enabled) {
    mockSettings.prepare = enabled;
    return mockSettings;
  },
  async comment(site, gameId, ply) {
    await sleep(700);
    return {
      text: `Commentaire factice du coup ${ply} : dans l'application, le coach explique ici le coup à partir des faits de Stockfish.`,
      provider: "gemini",
      provider_label: "Gemini (Google)",
      model: "gemini/gemini-flash-latest",
      duration_s: 0.7,
      failures: [],
    };
  },
  async get_settings() {
    return mockSettings;
  },
  async set_coach_style(style) {
    mockSettings.coach_style = style;
    return mockSettings;
  },
  async update_status() {
    return null; // pas de mise à jour hors installation
  },
  async app_info() {
    return { version: "v1.0.1 (données factices)", url: "https://github.com/vtflosa/chess-analyser" };
  },
  async restart_app() {
    throw new Error("Redémarrage impossible ici : relance l'application à la main.");
  },
  async check_updates() {
    throw new Error("Les mises à jour ne concernent que l'application installée (ici : données factices).");
  },
  async set_auto_update(enabled) {
    mockSettings.update.auto = enabled;
    return mockSettings;
  },
  async coach_status() {
    return {
      state: "ok",
      active: { provider: "claude-code", label: "Claude Code (abonnement)", model: "claude-sonnet-5-5" },
      preferred: { provider: "claude-code", label: "Claude Code (abonnement)", model: "claude-sonnet-5-5" },
      reason: null,
      source: "test",
      at: new Date().toISOString(),
    };
  },
  async test_coach() {
    await sleep(800);
    return {
      checked_at: new Date().toISOString(),
      results: mockSettings.models.map((m) =>
        m.provider === "groq"
          ? { ...m, ok: false, kind: "no_key", reason: "sans clé : sauté", detail: "", duration_s: 0 }
          : { ...m, ok: true, kind: null, reason: "fonctionne", detail: "", duration_s: 0.6 },
      ),
      alerts: [],
    };
  },
  async set_coach_models(models) {
    const byModel = Object.fromEntries(mockSettings.models.map((m) => [m.model, m]));
    mockSettings.models = models.map((m) => byModel[m]);
    return mockSettings;
  },
  async set_claude({ model, effort }) {
    if (effort) mockSettings.claude.effort = effort;
    if (model) {
      mockSettings.claude.model = model;
      for (const m of mockSettings.models) {
        if (m.provider === "claude-code") m.model = model;
        if (m.provider === "anthropic") m.model = `anthropic/${model}`;
      }
    }
    return mockSettings;
  },
  async set_api_key(provider, key) {
    const p = mockSettings.providers.find((x) => x.id === provider);
    p.configured = Boolean(key);
    return { provider, configured: p.configured };
  },
  async speak() {
    await sleep(400);
    return { audio: silentWav(1.5), engine: "piper", voice: mockSettings.speech.piper_voice, note: null };
  },
  async set_speech(changes) {
    Object.assign(mockSettings.speech, changes);
    return mockSettings;
  },
  async set_sound(changes) {
    Object.assign(mockSettings.sound, changes);
    return mockSettings;
  },
  async set_arrows(mode) {
    mockSettings.board.arrows = mode;
    return mockSettings;
  },
};

/** WAV silencieux (8 kHz, 8 bits) en data URI : la lecture se teste sans son. */
function silentWav(seconds) {
  const samples = Math.round(8000 * seconds);
  const bytes = new Uint8Array(44 + samples).fill(128, 44);
  const view = new DataView(bytes.buffer);
  const text = (offset, value) => [...value].forEach((c, i) => view.setUint8(offset + i, c.charCodeAt(0)));
  text(0, "RIFF");
  view.setUint32(4, 36 + samples, true);
  text(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, 8000, true);
  view.setUint32(28, 8000, true);
  view.setUint16(32, 1, true);
  view.setUint16(34, 8, true);
  text(36, "data");
  view.setUint32(40, samples, true);
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return `data:audio/wav;base64,${btoa(binary)}`;
}

const mockSettings = {
  coach_style: "coach",
  prepare: true,
  styles: [
    { value: "coach", label: "Coach qui tutoie, 3 à 4 phrases" },
    { value: "short", label: "Neutre et très court, 1 à 2 phrases" },
    { value: "detailed", label: "Détaillé et pédagogique, 6 à 8 phrases" },
  ],
  models: [
    { provider: "claude-code", model: "claude-sonnet-5-5" },
    { provider: "anthropic", model: "anthropic/claude-sonnet-5-5" },
    { provider: "gemini", model: "gemini/gemini-flash-lite-latest" },
    { provider: "gemini", model: "gemini/gemini-flash-latest" },
    { provider: "groq", model: "groq/openai/gpt-oss-120b" },
  ],
  claude: {
    model: "claude-sonnet-5-5",
    effort: "low",
    models: [
      { value: "claude-haiku-5-5", label: "Haiku 5.5 — le plus rapide, moins juste" },
      { value: "claude-sonnet-5-5", label: "Sonnet 5.5 — conseillé (par défaut)" },
      { value: "claude-opus-5-5", label: "Opus 5.5 — plus lent (≈ 9 s)" },
      { value: "claude-fable-5-2", label: "Fable 5.2 — le plus puissant, crédits en plus de l'abonnement" },
    ],
    efforts: [
      { value: "low", label: "Faible — rapide, conseillé (par défaut)" },
      { value: "medium", label: "Moyen" },
      { value: "high", label: "Élevé" },
      { value: "xhigh", label: "Très élevé" },
      { value: "max", label: "Maximal — le plus lent" },
    ],
  },
  providers: [
    { id: "claude-code", label: "Claude Code (abonnement)", key_url: "https://code.claude.com/docs/en/setup", needs_key: false, configured: true, in_chain: true },
    { id: "anthropic", label: "Claude (clé API)", key_url: "https://console.anthropic.com/settings/keys", needs_key: true, configured: false, in_chain: true },
    { id: "gemini", label: "Gemini (Google)", key_url: "https://aistudio.google.com/apikey", needs_key: true, configured: true, in_chain: true },
    { id: "groq", label: "Groq", key_url: "https://console.groq.com/keys", needs_key: true, configured: false, in_chain: true },
  ],
  sound: { move: true, volume: 50 },
  board: {
    arrows: "coach+best",
    arrow_modes: [
      { value: "coach+best", label: "Entraîneur + meilleurs coups" },
      { value: "best", label: "Meilleurs coups" },
      { value: "coach", label: "Entraîneur" },
      { value: "none", label: "Aucune" },
    ],
  },
  live: { time_s: 8, lines: 2, threads: 7, hash_mb: 64, time_choices: [4, 6, 8, 10, 12], max_lines: 3,
    cpu_count: 8, hash_choices: [16, 32, 64, 128, 256, 512, 1024] },
  update: { installed: false, auto: true, version: "v1.0.1 (données factices)", last_check: null, status: null },
  speech: {
    engine: "piper",
    engines: [
      { value: "piper", label: "Piper (local, hors ligne)", available: true },
      { value: "edge", label: "edge-tts (en ligne, Microsoft)", available: false },
    ],
    edge_install_hint: 'pip install -e "."',
    piper_voice: "fr_FR-siwis-medium",
    piper_voices: [
      { name: "fr_FR-siwis-medium", label: "Siwis (femme)", installed: true, size_mb: 63 },
      { name: "fr_FR-tom-medium", label: "Tom (homme)", installed: false, size_mb: 64 },
    ],
    edge_voice: "fr-FR-DeniseNeural",
    edge_voices: [
      { name: "fr-FR-DeniseNeural", label: "Denise (femme)" },
      { name: "fr-FR-HenriNeural", label: "Henri (homme)" },
    ],
    autoplay: true,
  },
};
