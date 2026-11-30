(() => {
  const dialog = document.querySelector("[data-cart-drawer]");
  if (typeof dialog?.showModal !== "function") return;

  const cartPath = dialog.dataset.cartPath;
  const previewUrl = dialog.dataset.cartPreviewUrl;
  const content = dialog.querySelector("[data-cart-drawer-content]");
  const status = dialog.querySelector("[data-cart-drawer-status]");
  const fallback = dialog.querySelector("[data-cart-drawer-fallback]");
  let pending;

  dialog.addEventListener("close", () => pending?.abort());

  async function loadCartPreview() {
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    content.replaceChildren();
    fallback.hidden = false;
    status.hidden = false;
    status.textContent = "در حال دریافت سبد خرید…";

    try {
      const response = await fetch(previewUrl, {
        credentials: "same-origin",
        redirect: "error",
        signal: controller.signal,
      });
      if (!response.ok) throw new Error("Cart preview unavailable");
      const html = await response.text();
      if (controller.signal.aborted) return;
      content.innerHTML = html;
      fallback.hidden = true;
      status.hidden = true;
    } catch {
      if (!controller.signal.aborted) {
        status.textContent = "دریافت خلاصه سبد خرید ممکن نشد.";
      }
    }
  }

  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey ||
        event.ctrlKey || event.shiftKey || event.altKey || dialog.open) return;

    const link = event.target.closest("a[href]");
    if (!link || !link.closest("header, .gmn-cart") ||
        link.origin !== location.origin || link.pathname !== cartPath ||
        link.search || link.hash || link.target || link.hasAttribute("download")) return;

    dialog.showModal();
    event.preventDefault();
    event.stopImmediatePropagation();
    if (previewUrl) loadCartPreview();
  }, true);
})();
