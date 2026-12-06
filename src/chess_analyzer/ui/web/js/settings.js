// Fenêtre Paramètres : style du commentaire, modèle et effort de Claude, lecture à voix haute,
// clés API (elles ne reviennent jamais de Python), cache disque et mises à jour.

import * as api from "./api.js";
import { escapeHtml } from "./format.js";
import { configureSound, playMove } from "./sound.js";

const $ = (id) => document.getElementById(id);

export function createSettings({ status, onChange }) {
  const dialog = $("settings-dialog");
  let chain = []; // modèles dans l'ordre d'essai
  let shownSettings = null; // derniers paramètres affichés
  let checks = null; // résultat du test des clés : [{ provider, model, ok, reason, … }]
  let testing = false;
  let shownUpdate = null; // section « Mises à jour » affichée (version, réglage…)
  let checkingUpdate = false; // recherche demandée en cours
  let updateResult = null; // résultat de la dernière recherche demandée (ou installation)

  const seconds = (s) => `${s.toLocaleString("fr-FR", { maximumFractionDigits: 1 })} s`;
  const stateSpan = ({ cls, text, title = "" }) =>
    `<span class="state ${cls}"${title ? ` title="${escapeHtml(title)}"` : ""}>${escapeHtml(text)}</span>`;

  /** Statut d'un fournisseur : fonctionne, raison de l'échec (rouge), non configurée… */
  function providerState(p) {
    if (!p.configured) return { cls: "muted", text: p.needs_key ? "non configurée" : "non installé" };
    if (!p.in_chain) return { cls: "muted", text: "✓ configurée (hors chaîne, non testée)" };
    if (testing) return { cls: "testing", text: "test en cours…" };
    const mine = (checks ?? []).filter((c) => c.provider === p.id);
    if (!mine.length) return { cls: "ok", text: p.needs_key ? "✓ configurée" : "✓ installé" };
    const ok = mine.find((c) => c.ok);
    if (ok) return { cls: "ok", text: `✓ fonctionne (${seconds(ok.duration_s)})` };
    return { cls: "error", text: mine[0].reason, title: mine[0].detail };
  }

  /** Statut d'un modèle de la chaîne (un fournisseur peut avoir un modèle en panne). */
  function modelState(m, p) {
    if (!p?.configured) return { cls: "muted", text: p?.needs_key === false ? "non installé : sauté" : "sans clé : sauté" };
    if (testing) return { cls: "testing", text: "test…" };
    const c = (checks ?? []).find((x) => x.model === m.model);
    if (!c) return { cls: "ok", text: "✓ clé" };
    if (c.ok) return { cls: "ok", text: `✓ ${seconds(c.duration_s)}` };
    return { cls: c.kind === "no_key" ? "muted" : "error", text: c.reason, title: c.detail };
  }

  /** Teste les clés (Python : un petit appel par modèle, gardé 10 min sauf `force`). */
  async function runTest(force = false) {
    testing = true;
    if (shownSettings) render(shownSettings);
    let alerts = [];
    try {
      const result = await api.testCoach(force);
      checks = result?.results ?? null;
      alerts = result?.alerts ?? [];
    } catch (error) {
      status(`Test des clés impossible : ${error?.message ?? error}`, true);
    } finally {
      testing = false;
      if (shownSettings) render(shownSettings);
    }
    // Alerte en rouge seulement pour le moteur principal ou le 1er repli (choix de Florian,
    // règle dans Python : `serialize.chain_alerts`) ; les autres pannes restent visibles ici.
    if (alerts.length) status(`Coach à vérifier : ${alerts.join(" · ")}`, true);
  }

  const option = (value, label, selected, disabled = false) =>
    `<option value="${escapeHtml(value)}"${selected ? " selected" : ""}${disabled ? " disabled" : ""}>${escapeHtml(label)}</option>`;

  function renderSpeech(speech) {
    $("autoplay-check").checked = speech.autoplay;
    $("engine-select").innerHTML = speech.engines
      .map((e) => option(e.value, e.available ? e.label : `${e.label} — non installé`, e.value === speech.engine, !e.available))
      .join("");
    const voices =
      speech.engine === "edge"
        ? speech.edge_voices.map((v) => option(v.name, v.label, v.name === speech.edge_voice))
        : speech.piper_voices.map((v) =>
            option(v.name, `${v.label} — ${v.installed ? "installée" : `${v.size_mb} Mo à télécharger`}`, v.name === speech.piper_voice),
          );
    $("voice-select").innerHTML = voices.join("");
    const edge = speech.engines.find((e) => e.value === "edge");
    $("speech-text").textContent =
      speech.engine === "edge"
        ? "edge-tts envoie le texte du commentaire (sans pseudo) à Microsoft. En cas d'échec, la voix locale Piper prend le relais."
        : `Piper fonctionne hors ligne ; une voix est téléchargée une fois (vérifiée) à sa première lecture.${
            edge?.available ? "" : ` Pour les voix en ligne : ${speech.edge_install_hint}`
          }`;
  }

  let shownVoices = null;

  /** Voix Piper installées que l'on peut supprimer (toutes sauf celle choisie). */
  function renderVoices(speech) {
    const others = speech.piper_voices.filter((v) => v.installed && v.name !== speech.piper_voice);
    const html = others
      .map(
        (v) => `<div data-voice="${escapeHtml(v.name)}">
          <span class="muted small">Voix locale installée, non utilisée : ${escapeHtml(v.label)} (${v.size_mb} Mo)</span>
          <button type="button">Supprimer</button></div>`,
      )
      .join("");
    if (html === shownVoices) return; // ne pas annuler une confirmation en cours (fin du test des clés)
    shownVoices = html;
    $("installed-voices").innerHTML = html;
  }

  /** Bouton à confirmer par un 2e clic dans les 4 s ; renvoie `true` au 2e clic. */
  function confirmed(button, question) {
    if (button.dataset.armed) {
      clearTimeout(Number(button.dataset.armed));
      delete button.dataset.armed;
      return true;
    }
    const label = button.textContent;
    button.textContent = question;
    button.dataset.armed = setTimeout(() => {
      delete button.dataset.armed;
      button.textContent = label;
    }, 4000);
    return false;
  }

  // --- Cache disque ---------------------------------------------------------------------

  const mega = (bytes) => {
    if (bytes > 0 && bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024)} Ko`;
    const mb = bytes / (1024 * 1024);
    return `${mb.toLocaleString("fr-FR", { maximumFractionDigits: mb < 10 ? 1 : 0 })} Mo`;
  };

  function renderCache(usage) {
    $("cache-size").value = usage.max_mb;
    $("cache-size-text").textContent = megabytes(usage.max_mb);
    $("cache-usage").innerHTML = usage.items
      .map((item) => {
        const percent = Math.min(100, (100 * item.bytes) / item.limit_bytes);
        return `<span>${escapeHtml(item.label)}</span>
          <span class="bar"><span style="width:${percent.toFixed(1)}%"></span></span>
          <span class="size">${mega(item.bytes)} / ${mega(item.limit_bytes)}</span>`;
      })
      .join("");
    $("cache-text").textContent =
      `Utilisé : ${mega(usage.used_bytes)} sur ${megabytes(usage.max_mb)}. ` +
      `Toujours gardé en plus : phrases générales, ${mega(usage.standard_bytes)}.`;
  }

  async function refreshCache() {
    try {
      renderCache(await api.cacheUsage());
    } catch (error) {
      $("cache-text").textContent = error?.message ?? String(error);
    }
  }

  function renderSound(sound) {
    configureSound(sound);
    $("move-sound-check").checked = sound.move;
    $("move-volume").value = sound.volume;
    $("move-volume").disabled = !sound.move;
    $("move-volume-text").textContent = `${sound.volume} %`;
  }

  const megabytes = (mb) => (mb >= 1024 ? `${mb / 1024} Go` : `${mb} Mo`);
  // Texte affiché à côté de chaque curseur de l'analyse en direct.
  const liveTexts = {
    time: (v) => `${v} s`,
    lines: (v, live) => `${v} / ${live.max_lines}`,
    threads: (v, live) => `${v} / ${live.cpu_count}`,
    hash: (i, live) => megabytes(live.hash_choices[i]),
  };
  let shownLive = null;

  function renderLive(live) {
    shownLive = live;
    const set = (name, value, max) => {
      const input = $(`live-${name}`);
      if (max !== undefined) input.max = max;
      input.value = value;
      $(`live-${name}-text`).textContent = liveTexts[name](Number(value), live);
    };
    set("time", live.time_s);
    set("lines", live.lines, live.max_lines);
    set("threads", live.threads, live.cpu_count);
    set("hash", Math.max(0, live.hash_choices.indexOf(live.hash_mb)), live.hash_choices.length - 1);
  }

  function render(settings) {
    shownSettings = settings;
    $("prepare-check").checked = settings.prepare;
    renderUpdate(settings.update);
    renderSpeech(settings.speech);
    renderVoices(settings.speech);
    renderSound(settings.sound);
    renderLive(settings.live);
    if (settings.board) {
      $("arrows-select").innerHTML = settings.board.arrow_modes
        .map((m) => option(m.value, m.label, m.value === settings.board.arrows))
        .join("");
    }
    $("style-select").innerHTML = settings.styles
      .map(
        (s) =>
          `<option value="${s.value}"${s.value === settings.coach_style ? " selected" : ""}>${escapeHtml(s.label)}</option>`,
      )
      .join("");
    if (settings.claude) {
      const { claude } = settings;
      $("claude-model-select").innerHTML = claude.models.map((m) => option(m.value, m.label, m.value === claude.model)).join("");
      $("claude-effort-select").innerHTML = claude.efforts.map((e) => option(e.value, e.label, e.value === claude.effort)).join("");
    }
    renderChain(settings);
    const restoreKeys = typedKeys();
    $("providers").innerHTML = settings.providers
      .map((p) =>
        p.needs_key === false
          ? `
        <div class="provider-row" data-provider="${p.id}">
          <span>${escapeHtml(p.label)}${p.in_chain ? "" : ' <span class="muted small">(hors chaîne)</span>'}</span>
          <span class="muted small no-key">pas de clé : ton abonnement Claude, par la commande claude</span>
          ${stateSpan(providerState(p))}
          <a class="url" href="${escapeHtml(p.key_url)}" target="_blank" rel="noopener"
             title="Ouvrir dans le navigateur pour installer Claude Code">${escapeHtml(p.key_url)}</a>
        </div>`
          : `
        <div class="provider-row" data-provider="${p.id}">
          <span>${escapeHtml(p.label)}${p.in_chain ? "" : ' <span class="muted small">(hors chaîne)</span>'}</span>
          <input type="password" placeholder="${p.configured ? "Nouvelle clé (remplace l'ancienne)" : "Colle la clé ici"}" autocomplete="off">
          <button type="button" data-action="save">Enregistrer</button>
          <button type="button" data-action="clear"${p.configured ? "" : " disabled"}>Effacer</button>
          ${stateSpan(providerState(p))}
          <a class="url" href="${escapeHtml(p.key_url)}" target="_blank" rel="noopener"
             title="Ouvrir dans le navigateur pour créer une clé">${escapeHtml(p.key_url)}</a>
        </div>`,
      )
      .join("");
    restoreKeys();
  }

  /**
   * Clés en cours de saisie : la fin du test des clés (4 s ou plus) redessine les fournisseurs et
   * effaçait ce qu'on venait de taper. Renvoie la fonction qui les remet en place.
   */
  function typedKeys() {
    const input = (id) => $("providers").querySelector(`[data-provider="${id}"] input`);
    const typed = [...$("providers").querySelectorAll("[data-provider] input")].map((i) => ({
      id: i.closest("[data-provider]").dataset.provider,
      value: i.value,
      focused: i === document.activeElement,
    }));
    return () => {
      for (const { id, value, focused } of typed) {
        const field = input(id);
        if (!field) continue;
        field.value = value;
        if (focused) field.focus();
      }
    };
  }

  /** Chaîne de modèles dans l'ordre d'essai, avec ↑ ↓ pour la réordonner. */
  function renderChain(settings) {
    const byId = Object.fromEntries(settings.providers.map((p) => [p.id, p]));
    chain = settings.models.map((m) => m.model);
    const last = settings.models.length - 1;
    $("chain").innerHTML = settings.models
      .map((m, i) => {
        const p = byId[m.provider];
        const model = m.model.startsWith(`${m.provider}/`) ? m.model.slice(m.provider.length + 1) : m.model;
        const state = stateSpan(modelState(m, p));
        return `
        <li data-index="${i}"${p?.configured ? "" : ' class="skipped"'}>
          <span class="rank">${i + 1}</span>
          <span class="name">${escapeHtml(p?.label ?? m.provider)}</span>
          <span class="model">${escapeHtml(model)}</span>
          ${state}
          <button type="button" data-move="-1" title="Essayer plus tôt"${i === 0 ? " disabled" : ""}>↑</button>
          <button type="button" data-move="1" title="Essayer plus tard"${i === last ? " disabled" : ""}>↓</button>
        </li>`;
      })
      .join("");
  }

  // Fenêtre fermée sans enregistrer : la clé tapée ne reste pas dans la page.
  dialog.addEventListener("close", () => {
    for (const field of $("providers").querySelectorAll("input")) field.value = "";
  });

  async function refresh() {
    render(await api.getSettings());
  }

  // Bouton ⚙ de l'accueil et de l'écran de partie.
  for (const button of document.querySelectorAll(".settings-open")) {
    button.addEventListener("click", async () => {
      try {
        await refresh();
        dialog.showModal();
        runTest(); // affichage tout de suite, statuts testés ensuite
        refreshCache();
      } catch (error) {
        status(error?.message ?? String(error), true);
      }
    });
  }

  $("style-select").addEventListener("change", async (event) => {
    try {
      render(await api.setCoachStyle(event.target.value));
      status("Style du commentaire enregistré.");
      onChange("coach");
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });

  /** Modèle ou effort de Claude : appliqué aux prochains commentaires (ceux faits restent). */
  async function saveClaude(changes, message, retest) {
    try {
      render(await api.setClaude(changes));
      status(message);
      if (retest) runTest(); // autre modèle : le test des clés est à refaire
    } catch (error) {
      if (shownSettings) render(shownSettings); // le choix enregistré revient
      status(error?.message ?? String(error), true);
    }
  }

  const chosen = (select) => select.selectedOptions[0]?.textContent.split(" — ")[0] ?? select.value;

  $("claude-model-select").addEventListener("change", (event) =>
    saveClaude({ model: event.target.value }, `Modèle Claude enregistré : ${chosen(event.target)}.`, true),
  );

  $("claude-effort-select").addEventListener("change", (event) =>
    saveClaude({ effort: event.target.value }, `Effort de Claude enregistré : ${chosen(event.target).toLowerCase()}.`, false),
  );

  $("prepare-check").addEventListener("change", async (event) => {
    const on = event.target.checked;
    try {
      render(await api.setPrepare(on));
      status(on ? "Dernières parties préparées à l'avance." : "Préparation à l'avance désactivée.");
    } catch (error) {
      event.target.checked = !on;
      status(error?.message ?? String(error), true);
    }
  });

  async function saveSpeech(changes, message) {
    try {
      render(await api.setSpeech(changes));
      status(message);
      onChange("speech");
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  }

  async function saveSound(changes, message) {
    try {
      render(await api.setSound(changes));
      status(message);
      playMove(); // aperçu du réglage
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  }

  // Analyse en direct : valeur affichée pendant le glissement, enregistrée au lâcher (la
  // position en cours est relancée avec les nouveaux réglages).
  const LIVE_FIELDS = { time: "time_s", lines: "lines", threads: "threads", hash: "hash_mb" };
  for (const [name, field] of Object.entries(LIVE_FIELDS)) {
    const input = $(`live-${name}`);
    input.addEventListener("input", () => {
      if (shownLive) $(`live-${name}-text`).textContent = liveTexts[name](Number(input.value), shownLive);
    });
    input.addEventListener("change", async () => {
      const value = name === "hash" ? shownLive.hash_choices[Number(input.value)] : Number(input.value);
      try {
        render(await api.setLive({ [field]: value }));
        status("Réglage de l'analyse en direct enregistré.");
        onChange("live"); // la position affichée est réanalysée avec ces réglages
      } catch (error) {
        status(error?.message ?? String(error), true);
      }
    });
  }

  $("move-sound-check").addEventListener("change", (event) => {
    const on = event.target.checked;
    saveSound({ move: on }, on ? "Son des pièces activé." : "Son des pièces coupé.");
  });

  // Pendant le glissement : volume appliqué tout de suite (texte mis à jour) ; enregistré au lâcher.
  $("move-volume").addEventListener("input", (event) => {
    const volume = Number(event.target.value);
    configureSound({ move: true, volume });
    $("move-volume-text").textContent = `${volume} %`;
  });

  $("move-volume").addEventListener("change", (event) => {
    saveSound({ volume: Number(event.target.value) }, "Volume du son des pièces enregistré.");
  });

  $("arrows-select").addEventListener("change", async (event) => {
    try {
      render(await api.setArrows(event.target.value));
      status("Choix des flèches enregistré.");
      onChange("board"); // la position affichée est redessinée
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });

  $("autoplay-check").addEventListener("change", (event) => {
    const on = event.target.checked;
    saveSpeech({ autoplay: on }, on ? "Lecture automatique activée." : "Lecture automatique désactivée.");
  });

  $("engine-select").addEventListener("change", (event) => {
    saveSpeech({ engine: event.target.value }, "Moteur de lecture enregistré.");
  });

  $("voice-select").addEventListener("change", (event) => {
    const field = $("engine-select").value === "edge" ? "edge_voice" : "piper_voice";
    saveSpeech({ [field]: event.target.value }, "Voix enregistrée.");
  });

  $("installed-voices").addEventListener("click", async (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const name = button.closest("[data-voice]").dataset.voice;
    const voice = shownSettings.speech.piper_voices.find((v) => v.name === name);
    if (!confirmed(button, `Supprimer ${voice?.size_mb ?? ""} Mo ?`)) return;
    try {
      render(await api.deleteVoice(name));
      status("Voix supprimée.");
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });

  // Taille du cache : valeur affichée pendant le glissement, appliquée au lâcher (une baisse
  // efface tout de suite ce qui dépasse).
  $("cache-size").addEventListener("input", (event) => {
    $("cache-size-text").textContent = megabytes(Number(event.target.value));
  });
  $("cache-size").addEventListener("change", async (event) => {
    try {
      renderCache(await api.setCacheBudget(Number(event.target.value)));
      status("Taille du cache disque enregistrée.");
    } catch (error) {
      status(error?.message ?? String(error), true);
      refreshCache();
    }
  });
  $("clear-cache-button").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    if (!confirmed(button, "Tout effacer ? L'IA sera réinterrogée")) return;
    button.textContent = "Vider le cache";
    button.disabled = true;
    try {
      renderCache(await api.clearCache());
      status("Cache disque vidé.");
      onChange("coach"); // les commentaires affichés ne sont plus en cache : leur lecture échouait
    } catch (error) {
      status(error?.message ?? String(error), true);
    } finally {
      button.disabled = false;
    }
  });

  $("chain").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-move]");
    if (!button) return;
    const from = Number(button.closest("[data-index]").dataset.index);
    const to = from + Number(button.dataset.move);
    if (to < 0 || to >= chain.length) return;
    const order = [...chain];
    [order[from], order[to]] = [order[to], order[from]];
    try {
      const settings = await api.setCoachModels(order);
      render(settings);
      const labels = Object.fromEntries(settings.providers.map((p) => [p.id, p.label]));
      status(`Ordre d'essai enregistré : ${settings.models.map((m) => labels[m.provider] ?? m.provider).join(" → ")}.`);
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });

  $("retest-button").addEventListener("click", () => runTest(true));

  // --- Mises à jour -------------------------------------------------------------------------

  const dateTime = (iso) =>
    new Date(iso).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });

  /** Résultat d'une recherche : texte, couleur, bouton Redémarrer si une version est prête. */
  function updateText(s) {
    const n = s.titles?.length ?? 0;
    const what = n ? `${n} modification${n > 1 ? "s" : ""}` : "nouvelle version";
    switch (s.state) {
      case "checking":
        return { cls: "testing", text: "Recherche sur GitHub…" };
      case "up_to_date":
        return { cls: "ok", text: "✓ Tu as la dernière version." };
      case "installing":
        return { cls: "testing", text: "Nouvelle version trouvée : installation (une à quelques minutes)…" };
      case "ready":
        return { cls: "ready", text: `⬆ Mise à jour installée (${what}), active au prochain lancement.`, restart: true };
      case "updated":
        return { cls: "ok", text: `✓ Mis à jour (${what}).` };
      case "waiting":
        return { cls: "warn", text: "Une nouvelle version est en test sur GitHub : réessaie dans quelques minutes." };
      case "offline":
      case "tests_failed":
        return { cls: "warn", text: s.message };
      default:
        return { cls: "error", text: s.message || "Mise à jour impossible." };
    }
  }

  function renderUpdateResult(s) {
    const el = $("update-result");
    if (!s) {
      el.className = "small";
      el.textContent = "";
      el.title = "";
      return;
    }
    const { cls, text, restart } = updateText(s);
    el.className = `small ${cls}`;
    el.innerHTML = escapeHtml(text) + (restart ? ' <button type="button" data-restart>Redémarrer</button>' : "");
    el.title = (s.titles ?? []).map((t) => `• ${t}`).join("\n");
  }

  function renderUpdate(info) {
    if (!info) return;
    shownUpdate = info;
    const auto = $("auto-update-check");
    auto.checked = info.auto;
    auto.disabled = !info.installed;
    const button = $("check-update-button");
    button.disabled = !info.installed || checkingUpdate;
    button.textContent = checkingUpdate ? "Recherche en cours…" : "Rechercher les mises à jour";
    const parts = [`Version ${info.version}`];
    if (info.last_check) parts.push(`dernière recherche le ${dateTime(info.last_check)}`);
    if (!info.installed) parts.push("mises à jour seulement dans l'application installée (ici : dépôt de développement)");
    $("update-version").textContent = parts.join(" · ");
    // Sans recherche demandée : une version prête, en cours d'installation ou un souci.
    const shown = ["ready", "installing", "tests_failed", "error"].includes(info.status?.state) ? info.status : null;
    renderUpdateResult(updateResult ?? shown);
  }

  // Installation commencée, version prête : publiées par Python pendant la recherche.
  api.onState("update", (s) => {
    if (!s || !(checkingUpdate || ["installing", "ready"].includes(s.state))) return;
    updateResult = s;
    renderUpdateResult(s);
  });

  $("auto-update-check").addEventListener("change", async (event) => {
    const on = event.target.checked;
    try {
      render(await api.setAutoUpdate(on));
      status(
        on
          ? "Mises à jour automatiques activées."
          : "Mises à jour automatiques désactivées : ⚙ Paramètres › « Rechercher les mises à jour ».",
      );
    } catch (error) {
      event.target.checked = !on;
      status(error?.message ?? String(error), true);
    }
  });

  $("check-update-button").addEventListener("click", async () => {
    if (checkingUpdate) return;
    checkingUpdate = true;
    updateResult = { state: "checking" };
    renderUpdate(shownUpdate);
    let info = shownUpdate;
    try {
      info = await api.checkUpdates();
      updateResult = info.result;
    } catch (error) {
      updateResult = { state: "error", message: error?.message ?? String(error) };
    } finally {
      checkingUpdate = false;
      renderUpdate(info);
    }
  });

  $("update-result").addEventListener("click", async (event) => {
    if (!event.target.closest("[data-restart]")) return;
    try {
      status("Redémarrage sur la nouvelle version…");
      await api.restartApp();
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });

  $("providers").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const row = button.closest("[data-provider]");
    const input = row.querySelector("input");
    const key = button.dataset.action === "save" ? input.value.trim() : "";
    if (button.dataset.action === "save" && !key) return;
    input.value = ""; // la clé ne reste pas dans la page
    try {
      const result = await api.setApiKey(row.dataset.provider, key);
      status(result.configured ? "Clé enregistrée dans le trousseau." : "Clé effacée.");
      await refresh();
      runTest(); // la clé a changé : nouveau test
      onChange("coach");
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });
}
