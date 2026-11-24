// Fenêtre Paramètres : style du commentaire et clés API (les clés ne reviennent jamais de Python).

import * as api from "./api.js";
import { escapeHtml } from "./format.js";

const $ = (id) => document.getElementById(id);

export function createSettings({ status, onChange }) {
  const dialog = $("settings-dialog");

  function render(settings) {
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

  $("settings-button").addEventListener("click", async () => {
    try {
      await refresh();
      dialog.showModal();
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });

  $("style-select").addEventListener("change", async (event) => {
    try {
      render(await api.setCoachStyle(event.target.value));
      status("Style du commentaire enregistré.");
      onChange();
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
      onChange();
    } catch (error) {
      status(error?.message ?? String(error), true);
    }
  });
}
