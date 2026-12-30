/* Owner-only observation of GET status endpoints (jobs & build requests).
 * Resilient against 502/503/HTML proxy restarts, with AbortController, zero overlapping polls,
 * exponential backoff, and clean 401/403 re-login handling.
 */
(function () {
  "use strict";
  if (window.__rastisiOpsLiveJobInitialized) { return; }
  window.__rastisiOpsLiveJobInitialized = true;

  async function fetchJsonSafely(url, signal) {
    var res = await fetch(url, {
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
      signal: signal
    });
    if (res.status === 401 || res.status === 403) {
      return { kind: "auth", status: res.status };
    }
    if (res.status === 404) {
      return { kind: "not_found", status: res.status };
    }
    if (res.status === 502 || res.status === 503 || res.status === 504) {
      return { kind: "proxy_restart", status: res.status };
    }
    var ct = String(res.headers.get("content-type") || "").toLowerCase();
    if (!res.ok || ct.indexOf("application/json") === -1) {
      return { kind: "proxy_restart", status: res.status };
    }
    var data = await res.json();
    if (!data || !data.ok) {
      return { kind: "error", status: res.status };
    }
    return { kind: "ok", status: res.status, data: data };
  }

  function initLiveJob(root) {
    var url = root.getAttribute("data-ops-live-job");
    if (!url) { return; }
    var phase = root.querySelector("[data-live-phase]");
    var meta = root.querySelector("[data-live-meta]");
    var progress = root.querySelector("[data-live-progress]");
    var log = root.querySelector("[data-live-log]");
    var summary = root.querySelector("[data-live-summary]");
    var spinner = root.querySelector("[data-live-spinner]");
    var nextAction = root.querySelector("[data-live-next-action]");

    var retry = 3000;
    var received = "";
    var inFlight = false;
    var timerId = null;
    var controller = null;

    function schedule(delayMs) {
      if (timerId !== null) { window.clearTimeout(timerId); }
      timerId = window.setTimeout(poll, document.hidden ? Math.max(15000, delayMs) : delayMs);
    }

    async function poll() {
      if (inFlight) { return; }
      inFlight = true;
      if (controller && typeof controller.abort === "function") {
        try { controller.abort(); } catch (_e) {}
      }
      controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      var timeoutId = controller ? window.setTimeout(function () { controller.abort(); }, 15000) : null;
      try {
        var r = await fetchJsonSafely(url, controller ? controller.signal : undefined);
        if (r.kind === "auth") {
          if (spinner) { spinner.hidden = true; }
          if (meta) {
            meta.textContent = "نشست مدیریت منقضی شده یا دسترسی قطع شد (کد " + r.status + ") — برای ادامه دوباره وارد شوید. آخرین دریافت: " + (received || "نامشخص");
          }
          return;
        }
        if (r.kind === "not_found") {
          if (spinner) { spinner.hidden = true; }
          if (meta) { meta.textContent = "رکورد عملیات یافت نشد — آخرین دریافت: " + (received || "نامشخص"); }
          return;
        }
        if (r.kind !== "ok") {
          if (spinner) { spinner.hidden = true; }
          retry = Math.min(30000, retry * 2);
          if (meta) {
            meta.textContent = "سرور موقتاً در حال بازراه‌اندازی یا به‌روزرسانی است (کد " + r.status + ") — تلاش مجدد خودکار تا " + Math.round(retry / 1000) + " ثانیه دیگر... آخرین دریافت: " + (received || "هنوز دریافت نشده");
          }
          schedule(retry);
          return;
        }

        var d = r.data;
        received = new Date(d.observed_at).toLocaleString("fa-IR");
        retry = 3000;

        if (phase) { phase.textContent = d.ui_phase || d.status_display || ""; }
        if (summary) { summary.textContent = d.summary || ""; }
        if (nextAction) {
          nextAction.textContent = d.next_action || "";
          nextAction.hidden = !d.next_action;
        }

        var isRunningOrQueued = !d.is_terminal && !d.heartbeat_stale && (d.queue_state === "running" || d.queue_state === "queued_worker_healthy");
        if (spinner) { spinner.hidden = !isRunningOrQueued; }

        if (progress) {
          var complete = d.status === "verified" && d.progress_percent === 100;
          progress.hidden = !complete && d.queue_state !== "running";
          if (complete) { progress.value = 100; } else { progress.removeAttribute("value"); }
        }

        var hb = d.worker_health && d.worker_health.last_seen_at;
        var age = d.phase_at && !d.is_terminal ? Math.max(0, Math.floor((Date.parse(d.observed_at) - Date.parse(d.phase_at)) / 1000)) : null;
        var hbPart = hb ? " | ضربان اجراکننده: " + new Date(hb).toLocaleString("fa-IR") : "";
        if (d.heartbeat_stale) {
          hbPart += " (هشدار: ضربان اجراکننده متوقف یا قدیمی است)";
        }
        if (meta) {
          meta.textContent =
            "صف: " + d.queue_seconds + " ثانیه" +
            " | اجرا: " + (d.running_seconds == null ? "شروع نشده" : d.running_seconds + " ثانیه") +
            (age == null ? "" : " | از آخرین مشاهده مرحله: " + age + " ثانیه") +
            " | دریافت: " + received +
            (d.last_update ? " | آخرین ثبت: " + new Date(d.last_update).toLocaleString("fa-IR") : "") +
            hbPart;
        }

        if (log && log.textContent !== (d.log_tail || "")) {
          var stick = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
          log.textContent = d.log_tail || "";
          log.hidden = !d.log_tail;
          if (stick) { log.scrollTop = log.scrollHeight; }
        }

        if (d.is_terminal) { return; }
        schedule(retry);
      } catch (_err) {
        if (spinner) { spinner.hidden = true; }
        retry = Math.min(30000, retry * 2);
        if (meta) {
          meta.textContent = "ارتباط موقتاً قطع شد (در حال تلاش مجدد تا " + Math.round(retry / 1000) + " ثانیه دیگر) — آخرین دریافت: " + (received || "هنوز دریافت نشده");
        }
        schedule(retry);
      } finally {
        if (timeoutId !== null) { window.clearTimeout(timeoutId); }
        inFlight = false;
      }
    }

    poll();
  }

  function initLiveBuild(root) {
    var baseUrl = root.getAttribute("data-ops-live-build");
    if (!baseUrl) { return; }
    var statusBadge = root.querySelector("[data-build-status]");
    var messageEl = root.querySelector("[data-build-message]");
    var metaEl = root.querySelector("[data-build-meta]");
    var spinner = root.querySelector("[data-live-spinner]");
    var ghLink = root.querySelector("[data-build-github-link]");
    var candLink = root.querySelector("[data-build-candidate-link]");

    var retry = 10000;
    var received = "";
    var inFlight = false;
    var timerId = null;
    var controller = null;

    function schedule(delayMs) {
      if (timerId !== null) { window.clearTimeout(timerId); }
      timerId = window.setTimeout(poll, document.hidden ? Math.max(25000, delayMs) : delayMs);
    }

    async function poll() {
      if (inFlight) { return; }
      inFlight = true;
      if (controller && typeof controller.abort === "function") {
        try { controller.abort(); } catch (_e) {}
      }
      controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      var pollUrl = baseUrl;
      var timeoutId = controller ? window.setTimeout(function () { controller.abort(); }, 15000) : null;
      try {
        var r = await fetchJsonSafely(pollUrl, controller ? controller.signal : undefined);
        if (r.kind === "auth") {
          if (spinner) { spinner.hidden = true; }
          if (metaEl) { metaEl.textContent = "نشست مدیریت منقضی شده یا دسترسی قطع شد — لطفاً دوباره وارد شوید."; }
          return;
        }
        if (r.kind === "not_found") {
          if (spinner) { spinner.hidden = true; }
          return;
        }
        if (r.kind !== "ok") {
          if (spinner) { spinner.hidden = true; }
          retry = Math.min(45000, retry * 2);
          if (metaEl) {
            metaEl.textContent = "ارتباط موقتاً نامطمئن (کد " + r.status + ") — تلاش مجدد خودکار تا " + Math.round(retry / 1000) + " ثانیه دیگر...";
          }
          schedule(retry);
          return;
        }

        var d = r.data;
        received = new Date(d.observed_at).toLocaleString("fa-IR");
        retry = 10000;

        if (statusBadge) { statusBadge.textContent = d.status_display || d.status || ""; }
        if (messageEl && d.status_message) { messageEl.textContent = d.status_message; }
        if (spinner) { spinner.hidden = !d.is_active || d.poll_stale; }
        if (ghLink && d.github_run_url) {
          ghLink.href = d.github_run_url;
          ghLink.hidden = false;
        }
        if (candLink && d.candidate_url) {
          candLink.href = d.candidate_url;
          candLink.hidden = false;
        }
        if (metaEl) {
          metaEl.textContent =
            (d.github_run_id ? "شناسه اجرا: #" + d.github_run_id + " | " : "") +
            "آخرین دریافت از پنل: " + received +
            " | آخرین استعلام GitHub: " + (d.last_polled_at ? new Date(d.last_polled_at).toLocaleString("fa-IR") : "هنوز ثبت نشده") +
            (d.poll_stale ? " | وضعیت اجرا هنوز به‌روز تأیید نشده است." : "");
        }

        if (d.is_terminal) {
          if (spinner) { spinner.hidden = true; }
          return;
        }
        schedule(retry);
      } catch (_err) {
        if (spinner) { spinner.hidden = true; }
        retry = Math.min(45000, retry * 2);
        if (metaEl) {
          metaEl.textContent = "ارتباط موقتاً قطع شد — تلاش مجدد خودکار تا " + Math.round(retry / 1000) + " ثانیه دیگر...";
        }
        schedule(retry);
      } finally {
        if (timeoutId !== null) { window.clearTimeout(timeoutId); }
        inFlight = false;
      }
    }

    schedule(4000);
  }

  document.querySelectorAll("[data-ops-live-job]").forEach(initLiveJob);
  document.querySelectorAll("[data-ops-live-build]").forEach(initLiveBuild);
})();
