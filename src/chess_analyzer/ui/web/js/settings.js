// Fenêtre Paramètres : style du commentaire, lecture à voix haute et clés API
// (les clés ne reviennent jamais de Python).

import * as api from "./api.js";
import { escapeHtml } from "./format.js";

const $ = (id) => document.getElementById(id);

export function createSettings({ status, onChange }) {
  const dialog = $("settings-dialog");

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

  function render(settings) {
    renderSpeech(settings.speech);
    $("style-select").innerHTML = settings.styles
      .map(
        (s) =>
          `<option value="${s.value}"${s.value === settings.coach_style ? " selected" : ""}>${escapeHtml(s.label)}</option>`,
      )
      .join("");
    const byId = Object.fromEntries(settings.providers.map((p) => [p.id, p]));
    const chain = settings.models.map((m) => byId[m.provider]?.label ?? m.provider);
    $("chain-text").textContent = `Ordre d'essai : ${chain.join(" → ")}. Un fournisseur sans clé est sauté.`;
    $("providers").innerHTML = settings.providers
      .map(
        (p) => `
        <div class="provider-row" data-provider="${p.id}">
          <span>${escapeHtml(p.label)}${p.in_chain ? "" : ' <span class="muted small">(hors chaîne)</span>'}</span>
          <input type="password" placeholder="${p.configured ? "Nouvelle clé (remplace l'ancienne)" : "Colle la clé ici"}" autocomplete="off">
          <button type="button" data-action="save">Enregistrer</button>
          <button type="button" data-action="clear"${p.configured ? "" : " disabled"}>Effacer</button>
          <span class="state ${p.configured ? "ok" : "muted"}">${p.configured ? "✓ configurée" : "non configurée"}</span>
          <span class="url">${escapeHtml(p.key_url)}</span>
        </div>`,
      )
      .join("");
  }

  async function refresh() {
    render(await api.getSettings());
  }

  // Bouton ⚙ de l'accueil et de l'écran de partie.
  for (const button of document.querySelectorAll(".settings-open")) {
    button.addEventListener("click", async () => {
      try {
        await refresh();
        dialog.showModal();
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

  async function saveSpeech(changes, message) {
    try {
      render(await api.setSpeech(changes));
      status(message);
      onChange("speech");
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  }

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
      onChange("coach");
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });
}
