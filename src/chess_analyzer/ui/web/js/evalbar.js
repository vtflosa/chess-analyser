// Barre d'évaluation verticale : part des blancs = chances de gain des blancs.

export function createEvalBar(element) {
  element.innerHTML = `<div class="white"></div><div class="text"></div>`;
  const white = element.querySelector(".white");
  const text = element.querySelector(".text");
  return {
    /** winWhite : 0 à 100 ; orientation : côté en bas de l'échiquier. */
    update(winWhite, evalText, orientation) {
      element.classList.remove("pending");
      const share = Math.max(2, Math.min(98, winWhite));
      white.style.height = `${share}%`;
      const whiteAtBottom = orientation === "white";
      white.style.top = whiteAtBottom ? "auto" : "0";
      white.style.bottom = whiteAtBottom ? "0" : "auto";
      // Le texte s'affiche du côté qui mène.
      const whiteLeads = winWhite >= 50;
      const atBottom = whiteLeads === whiteAtBottom;
      text.textContent = evalText.replace(/^\+/, "");
      text.style.top = atBottom ? "auto" : "4px";
      text.style.bottom = atBottom ? "4px" : "auto";
      text.style.color = whiteLeads ? "#262421" : "#e8e6e3";
    },
    pending() {
      element.classList.add("pending");
      white.style.height = "50%";
      text.textContent = "";
    },
  };
}
