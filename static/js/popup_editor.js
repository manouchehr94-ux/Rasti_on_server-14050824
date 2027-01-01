(() => {
  const form = document.getElementById("popup-form");
  const card = document.getElementById("popup-preview");
  if (!form || !card) return;
  const frame = document.getElementById("popup-preview-frame");
  const input = name => form.elements.namedItem(name);
  const value = name => input(name)?.value || "";
  const sources = { image: card.dataset.desktopSrc, mobile_image: card.dataset.mobileSrc };
  const urls = {};
  let device = "desktop";
  function refreshImage(name) {
    if (urls[name]) URL.revokeObjectURL(urls[name]);
    urls[name] = input(name)?.files?.[0] ? URL.createObjectURL(input(name).files[0]) : "";
  }
  function selected(name) {
    return urls[name] || (!input("remove_" + name)?.checked ? sources[name] : "");
  }
  function text(selector, value) {
    const node = card.querySelector(selector);
    node.textContent = value;
    node.hidden = !value;
  }
  function render() {
    text("h2", value("title"));
    text(".rs-popup-body", value("body") || (!value("title") && !selected("image") && !selected("mobile_image") ? "متن اطلاعیه شما" : ""));
    text("code", value("coupon_code"));
    card.querySelector(".rs-popup-coupon").hidden = !value("coupon_code");
    text(".rs-popup-cta", value("button_label") && value("button_url") ? value("button_label") : "");
    const image = card.querySelector("img");
    const src = device === "mobile" ? selected("mobile_image") || selected("image") : selected("image") || selected("mobile_image");
    if (src) image.src = src; else image.removeAttribute("src");
    image.hidden = !src;
    for (const key of ["size", "radius", "font"]) card.dataset[key] = value(key);
    function lum(hex) {
      const rgb = hex.slice(1).match(/../g).map(x => parseInt(x, 16) / 255).map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
      return rgb[0]*0.2126 + rgb[1]*0.7152 + rgb[2]*0.0722;
    }
    const validColor = color => /^#[0-9a-f]{6}$/i.test(color);
    const bg = validColor(value("background")) ? value("background") : "#FFFFFF";
    const bgL = lum(bg);
    const ratio = fg => (Math.max(lum(fg), bgL)+0.05)/(Math.min(lum(fg), bgL)+0.05);
    const fg = validColor(value("foreground")) && ratio(value("foreground")) >= 4.5 ? value("foreground") : (ratio("#000000") >= ratio("#FFFFFF") ? "#000000" : "#FFFFFF");
    card.style.setProperty("--popup-bg", bg);
    card.style.setProperty("--popup-fg", fg);
    const scope = value("scope");
    const pages = form.querySelector("#id_selected_pages");
    if (pages) pages.closest(".form-group").hidden = scope !== "selected";
  }
  for (const name of ["image", "mobile_image"]) input(name)?.addEventListener("change", () => { refreshImage(name); render(); });
  form.addEventListener("input", render);
  form.addEventListener("change", render);
  document.querySelectorAll("[data-popup-device]").forEach(button => button.addEventListener("click", () => {
    device = button.dataset.popupDevice;
    frame.style.maxWidth = { desktop:"640px", tablet:"440px", mobile:"320px" }[device];
    document.querySelectorAll("[data-popup-device]").forEach(b => b.setAttribute("aria-pressed", String(b === button)));
    render();
  }));
  render();
})();
