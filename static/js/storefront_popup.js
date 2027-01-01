(() => {
  const popup = document.querySelector("dialog[data-popup-key]");
  if (!popup || typeof popup.showModal !== "function") return;
  const frequency = popup.dataset.frequency;
  const key = "rs-popup:" + popup.dataset.popupKey;
  function storage() { return frequency === "visit" ? sessionStorage : localStorage; }
  function seen() {
    if (frequency === "page") return false;
    try {
      const shown = Number(storage().getItem(key) || 0);
      return shown > 0 && (frequency !== "daily" || Date.now() - shown < 86400000);
    } catch (_) { return false; }
  }
  function mark() {
    if (frequency !== "page") {
      try { storage().setItem(key, String(Date.now())); } catch (_) { /* storage disabled */ }
    }
  }
  let previous;
  popup.querySelector(".rs-popup-close").addEventListener("click", () => popup.close());
  popup.addEventListener("click", event => {
    if (event.target !== popup) return;
    const rect = popup.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) popup.close();
  });
  popup.addEventListener("close", () => {
    if (previous && previous.isConnected && typeof previous.focus === "function") previous.focus();
  });
  const copy = popup.querySelector("[data-popup-copy]");
  if (copy) copy.addEventListener("click", async () => {
    const code = popup.querySelector("code");
    const status = popup.querySelector("[data-popup-status]");
    try {
      await navigator.clipboard.writeText(code.textContent);
      status.textContent = "کد کپی شد";
    } catch (_) {
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = window.getSelection();
      selection.removeAllRanges(); selection.addRange(range);
      status.textContent = "کد را کپی کنید";
    }
  });
  function show() {
    if (seen() || document.visibilityState === "hidden") return;
    if (document.querySelector("dialog[open], .overlay.open")) return;
    previous = document.activeElement;
    popup.showModal();
    mark();
  }
  window.setTimeout(show, Math.max(0, Math.min(60, Number(popup.dataset.delay) || 0)) * 1000);
})();
