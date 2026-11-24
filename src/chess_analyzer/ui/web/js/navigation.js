// Navigation au clavier et par les boutons ⏮ ◀ ▶ ⏭ ⇅.

const KEYS = {
  ArrowLeft: "prev",
  ArrowRight: "next",
  ArrowUp: "first",
  Home: "first",
  ArrowDown: "last",
  End: "last",
  f: "flip",
  F: "flip",
};

/** `actions` : { first, prev, next, last, flip } */
export function setupNavigation(controls, actions) {
  controls.addEventListener("click", (event) => {
    const button = event.target.closest("[data-nav]");
    if (button) actions[button.dataset.nav]();
  });
  document.addEventListener("keydown", (event) => {
    const tag = event.target.tagName;
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
    if (event.ctrlKey || event.altKey || event.metaKey) return;
    const action = KEYS[event.key];
    if (!action) return;
    event.preventDefault();
    actions[action]();
  });
}
