/* Owner-only observation of the existing GET endpoint. No operation requests. */
(function () {
  "use strict";
  var root = document.querySelector("[data-ops-live-job]");
  if (!root) { return; }
  var phase = root.querySelector("[data-live-phase]"), meta = root.querySelector("[data-live-meta]");
  var progress = root.querySelector("[data-live-progress]"), log = root.querySelector("[data-live-log]");
  var summary = root.querySelector("[data-live-summary]"), retry = 3000, received = "";
  async function poll() {
    try {
      var res = await fetch(root.getAttribute("data-ops-live-job"), {credentials: "same-origin", cache: "no-store"});
      if ([401, 403, 404].indexOf(res.status) !== -1) {
        meta.textContent = "دسترسی به وضعیت قطع شد — آخرین دریافت: " + (received || "نامشخص");
        return;
      }
      if (!res.ok) { throw new Error("status unavailable"); }
      var d = await res.json();
      if (!d.ok) { throw new Error("status unavailable"); }
      received = new Date(d.observed_at).toLocaleString("fa-IR");
      retry = 3000;
      phase.textContent = d.ui_phase || d.status_display;
      summary.textContent = d.summary || "";
      var complete = d.status === "verified" && d.progress_percent === 100;
      progress.hidden = !complete && d.queue_state !== "running";
      if (complete) { progress.value = 100; } else { progress.removeAttribute("value"); }
      var hb = d.worker_health && d.worker_health.last_seen_at;
      var age = d.phase_at && !d.is_terminal ? Math.max(0, Math.floor((Date.parse(d.observed_at) - Date.parse(d.phase_at)) / 1000)) : null;
      meta.textContent = "صف: " + d.queue_seconds + " ثانیه | اجرا: " + (d.running_seconds == null ? "شروع نشده" : d.running_seconds + " ثانیه") + (age == null ? "" : " | از آخرین مشاهده مرحله: " + age + " ثانیه") + " | دریافت: " + received + (d.last_update ? " | آخرین ثبت: " + new Date(d.last_update).toLocaleString("fa-IR") : "") + (hb ? " | ضربان: " + new Date(hb).toLocaleString("fa-IR") : "");
      if (log.textContent !== d.log_tail) {
        var stick = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
        log.textContent = d.log_tail || "";
        log.hidden = !d.log_tail;
        if (stick) { log.scrollTop = log.scrollHeight; }
      }
      if (d.is_terminal) { return; }
    } catch (err) {
      retry = Math.min(30000, retry * 2);
      meta.textContent = "ارتباط نامطمئن — آخرین دریافت: " + (received || "هنوز دریافت نشده");
    }
    window.setTimeout(poll, document.hidden ? Math.max(15000, retry) : retry);
  }
  poll();
})();
