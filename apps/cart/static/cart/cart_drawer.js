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
      showPreview(html);
      fallback.hidden = true;
      status.hidden = true;
    } catch {
      if (!controller.signal.aborted) {
        status.textContent = "دریافت خلاصه سبد خرید ممکن نشد.";
      }
    }
  }

  function showPreview(html) {
    content.innerHTML = html;
    const count = content.querySelector("[data-cart-preview-count]")?.dataset.cartPreviewCount;
    if (count !== undefined) {
      document.querySelectorAll('[id="cart-count"], [id="mobile-cart-count"]').forEach((badge) => {
        badge.textContent = count;
        if (badge.id === "mobile-cart-count") {
          badge.setAttribute("aria-label", `${count} کالا در سبد`);
          badge.classList.toggle("is-empty", count === "۰" || count === "0");
        }
      });
    }
  }

  let saving = false;
  dialog.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("[data-cart-drawer-edit]")) return;
    event.preventDefault();
    if (saving) return;
    saving = true;
    const buttons = content.querySelectorAll("button");
    buttons.forEach((button) => { button.disabled = true; });
    status.hidden = false;
    status.textContent = "در حال به‌روزرسانی…";
    try {
      const response = await fetch(event.submitter?.getAttribute("formaction") || form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        redirect: "error",
      });
      if (!response.ok) throw new Error("Cart update unavailable");
      showPreview(await response.text());
      dialog.querySelector(".store-cart-drawer-header button").focus();
      const triggers = response.headers.get("HX-Trigger");
      let toast;
      if (triggers?.trimStart().startsWith("{")) {
        try {
          const detail = JSON.parse(triggers).toast;
          if (typeof detail?.message === "string" && detail.message.trim()) toast = detail;
        } catch (error) {
          if (!(error instanceof SyntaxError)) throw error;
        }
      }
      status.textContent = toast?.message || "سبد خرید به‌روزرسانی شد.";
      if (toast) {
        dialog.dispatchEvent(new CustomEvent("toast", { detail: toast, bubbles: true }));
      }
    } catch {
      status.textContent = "به‌روزرسانی انجام نشد. سبد خرید را دوباره باز کنید.";
    } finally {
      saving = false;
      buttons.forEach((button) => { button.disabled = false; });
    }
  });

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
    if (previewUrl && !saving) loadCartPreview();
  }, true);
})();
