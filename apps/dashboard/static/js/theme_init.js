/* RastiSi Store Admin — CSP-safe pre-paint theme initializer & storage guard.
 * Loaded synchronously (no defer/async) in <head> so data-theme is applied
 * to <html> before first paint, preventing Dark Mode FOUC without inline JS.
 * Exposes safe helpers for Alpine.js when localStorage is unavailable or holds
 * an unexpected value.
 */
(function () {
  function normalizeAdminTheme(value) {
    return value === "dark" ? "dark" : "";
  }

  function readAdminTheme() {
    try {
      return normalizeAdminTheme(window.localStorage.getItem("adminTheme"));
    } catch (e) {
      return "";
    }
  }

  function applyAdminTheme(value) {
    var normalized = normalizeAdminTheme(value);
    try {
      window.localStorage.setItem("adminTheme", normalized);
    } catch (e) {}
    document.documentElement.setAttribute(
      "data-theme",
      normalized === "dark" ? "dark" : "light"
    );
    return normalized;
  }

  window.__rastiReadAdminTheme = readAdminTheme;
  window.__rastiApplyAdminTheme = applyAdminTheme;

  document.documentElement.setAttribute(
    "data-theme",
    readAdminTheme() === "dark" ? "dark" : "light"
  );
})();
