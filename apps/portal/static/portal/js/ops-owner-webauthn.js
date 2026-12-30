/* RastiSi Operations Center — Independent Owner WebAuthn Client (ES256 / Ed25519 / RS256)
 *
 * Enforces:
 * - HTTPS-only (window.isSecureContext && window.location.protocol === "https:")
 * - Real navigator.credentials.create() for root-code enrollment
 * - Real navigator.credentials.get() with userVerification="required" for activate & rollback
 * - No insecure fallback, no duplicate submission, clear Persian recovery messages
 * - Never logs enrollment codes or WebAuthn assertions
 */
(function () {
  "use strict";

  function b64uToBytes(value) {
    if (typeof value !== "string" || !value.length) {
      throw new Error("داده base64url نامعتبر است.");
    }
    var padded = value.replace(/-/g, "+").replace(/_/g, "/");
    while (padded.length % 4 !== 0) {
      padded += "=";
    }
    var bin = window.atob(padded);
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i += 1) {
      out[i] = bin.charCodeAt(i);
    }
    return out;
  }

  function bytesToB64u(buf) {
    var bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
    var bin = "";
    for (var i = 0; i < bytes.length; i += 1) {
      bin += String.fromCharCode(bytes[i]);
    }
    return window.btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
  }

  function getCsrfToken(root) {
    var input = root && root.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input && input.value) {
      return input.value;
    }
    var globalInput = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (globalInput && globalInput.value) {
      return globalInput.value;
    }
    var parts = (document.cookie || "").split(";");
    for (var i = 0; i < parts.length; i += 1) {
      var kv = parts[i].trim();
      if (kv.indexOf("csrftoken=") === 0) {
        return decodeURIComponent(kv.slice("csrftoken=".length));
      }
    }
    return "";
  }

  function setStatus(root, kind, text) {
    var box = root.querySelector("[data-ops-webauthn-status]");
    if (!box) {
      return;
    }
    box.hidden = false;
    box.className = "pa-alert";
    if (kind === "error") {
      box.classList.add("pa-alert-error");
      box.setAttribute("role", "alert");
    } else if (kind === "success") {
      box.classList.add("pa-alert-success");
      box.setAttribute("role", "status");
    } else if (kind === "warn") {
      box.classList.add("pa-alert-warn");
      box.setAttribute("role", "status");
    } else {
      box.classList.add("pa-alert-info");
      box.setAttribute("role", "status");
    }
    box.textContent = text;
  }

  function checkWebAuthnPreconditions() {
    if (!window.isSecureContext || window.location.protocol !== "https:") {
      return "احراز هویت مستقل مالک (WebAuthn) منحصراً روی بستر امن HTTPS مجاز است و هیچ جایگزین ناامنی فعال نمی‌شود.";
    }
    if (
      typeof window.PublicKeyCredential === "undefined" ||
      !navigator.credentials ||
      typeof navigator.credentials.get !== "function" ||
      typeof navigator.credentials.create !== "function"
    ) {
      return "مرورگر فعلی از WebAuthn / FIDO2 (Windows Hello یا کلید امنیتی) پشتیبانی نمی‌کند.";
    }
    return "";
  }

  function translateWebAuthnError(err) {
    if (!err) {
      return "خطای ناشناخته در احراز هویت WebAuthn رخ داد.";
    }
    var name = err.name || "";
    if (name === "NotAllowedError") {
      return "احراز هویت توسط مالک لغو شد یا مهلت آن به پایان رسید. برای دریافت چالش جدید می‌توانید دوباره روی دکمه کلیک کنید.";
    }
    if (name === "AbortError") {
      return "فرآیند احراز هویت متوقف شد. برای تلاش مجدد دوباره کلیک کنید.";
    }
    if (name === "InvalidStateError") {
      return "این کلید امنیتی یا Windows Hello قبلاً در سرویس امضای مالک ثبت شده است.";
    }
    if (name === "SecurityError") {
      return "دامنه (Origin) فعلی با شناسه مطمئن مالک (RP ID) منطبق نیست. لطفاً فقط از آدرس رسمی پنل مدیریت پلتفرم با HTTPS استفاده کنید.";
    }
    if (name === "NotSupportedError") {
      return "الگوریتم رمزنگاری کلید امنیتی پشتیبانی نمی‌شود (الگوریتم‌های مجاز: ES256، Ed25519، RS256).";
    }
    return err.message || "خطا در ارتباط با احراز هویت‌گر WebAuthn رخ داد.";
  }

  async function postJson(url, payload, csrfToken) {
    var resp = await window.fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-CSRFToken": csrfToken
      },
      body: JSON.stringify(payload || {})
    });
    var data = {};
    try {
      data = await resp.json();
    } catch (_e) {
      data = {};
    }
    return { resp: resp, data: data };
  }

  function bindEnrollmentRoot(root) {
    var btn = root.querySelector("[data-ops-enroll-submit]");
    var codeInput = root.querySelector("[data-ops-enroll-code]");
    if (!btn || !codeInput) {
      return;
    }
    var beginUrl = root.getAttribute("data-begin-url") || "";
    var completeUrl = root.getAttribute("data-complete-url") || "";
    var inFlight = false;

    btn.addEventListener("click", async function (ev) {
      ev.preventDefault();
      if (inFlight) {
        return;
      }
      var preErr = checkWebAuthnPreconditions();
      if (preErr) {
        setStatus(root, "error", preErr);
        return;
      }
      var code = (codeInput.value || "").trim();
      if (!code) {
        setStatus(root, "error", "ابتدا کد ثبت یک‌بارمصرف تولیدشده توسط مدیر سرور (root) را وارد کنید.");
        return;
      }
      // Immediately clear the one-time code from the DOM input
      codeInput.value = "";

      inFlight = true;
      btn.disabled = true;
      setStatus(root, "info", "در حال دریافت چالش ثبت از سرویس امضای مستقل مالک...");

      try {
        var csrf = getCsrfToken(root);
        var beginRes = await postJson(beginUrl, { code: code }, csrf);
        code = "";
        if (!beginRes.resp.ok || !beginRes.data.ok || !beginRes.data.options) {
          setStatus(root, "error", beginRes.data.error || "شروع ثبت کلید امنیتی مالک توسط سرویس امضا رد شد.");
          return;
        }
        var opts = beginRes.data.options;
        var publicKey = {
          challenge: b64uToBytes(opts.challenge),
          rp: opts.rp || { id: opts.rp_id || opts.rpId, name: "RastiSi Operations Center" },
          user: {
            id: b64uToBytes(opts.user.id),
            name: opts.user.name,
            displayName: opts.user.displayName
          },
          pubKeyCredParams: opts.pubKeyCredParams || [
            { type: "public-key", alg: -7 },
            { type: "public-key", alg: -8 },
            { type: "public-key", alg: -257 }
          ],
          authenticatorSelection: Object.assign(
            { userVerification: "required" },
            opts.authenticatorSelection || {}
          ),
          timeout: opts.timeout || opts.timeout_ms || 300000,
          attestation: opts.attestation || "none",
          excludeCredentials: (opts.excludeCredentials || []).map(function (c) {
            return { type: c.type || "public-key", id: b64uToBytes(c.id) };
          })
        };

        setStatus(root, "info", "لطفاً در پنجره Windows Hello یا کلید امنیتی FIDO2 هویت خود را تأیید کنید...");
        var cred = await navigator.credentials.create({ publicKey: publicKey });
        if (!cred || !cred.response) {
          setStatus(root, "error", "پاسخی از احراز هویت‌گر دریافت نشد.");
          return;
        }

        var credentialPayload = {
          id: cred.id,
          rawId: bytesToB64u(cred.rawId),
          type: cred.type,
          response: {
            clientDataJSON: bytesToB64u(cred.response.clientDataJSON),
            attestationObject: bytesToB64u(cred.response.attestationObject)
          }
        };

        setStatus(root, "info", "در حال ذخیره کلید عمومی در سرویس امضای مستقل...");
        var completeRes = await postJson(
          completeUrl,
          { challenge_id: opts.challenge_id, credential: credentialPayload },
          csrf
        );
        if (!completeRes.resp.ok || !completeRes.data.ok) {
          setStatus(root, "error", completeRes.data.error || "تکمیل ثبت کلید امنیتی مالک ناموفق بود.");
          return;
        }

        setStatus(
          root,
          "success",
          completeRes.data.message || "کلید امنیتی مالک با موفقیت ثبت شد. صفحه به‌روزرسانی می‌شود..."
        );
        window.setTimeout(function () {
          window.location.reload();
        }, 1200);
      } catch (err) {
        setStatus(root, "error", translateWebAuthnError(err));
      } finally {
        inFlight = false;
        btn.disabled = false;
      }
    });
  }

  function bindAuthRoot(root) {
    var btn = root.querySelector("[data-ops-auth-submit]");
    if (!btn) {
      return;
    }
    var operation = root.getAttribute("data-operation") || "activate";
    var beginUrl = root.getAttribute("data-begin-url") || "";
    var completeUrl = root.getAttribute("data-complete-url") || "";
    var targetReleaseId = root.getAttribute("data-target-release-id") || "";
    var inFlight = false;

    btn.addEventListener("click", async function (ev) {
      ev.preventDefault();
      if (inFlight) {
        return;
      }
      var preErr = checkWebAuthnPreconditions();
      if (preErr) {
        setStatus(root, "error", preErr);
        return;
      }

      inFlight = true;
      btn.disabled = true;
      setStatus(root, "info", "در حال بررسی شواهد رسمی و دریافت چالش امضای یک‌بارمصرف...");

      try {
        var csrf = getCsrfToken(root);
        var beginPayload = {};
        if (operation === "rollback") {
          var reasonEl = root.querySelector("[data-ops-rollback-reason]");
          beginPayload = {
            target_release_id: targetReleaseId,
            reason: reasonEl ? (reasonEl.value || "").trim() : ""
          };
        } else {
          var noteEl = root.querySelector("[data-ops-approval-note]");
          beginPayload = {
            approval_note: noteEl ? (noteEl.value || "").trim() : "",
            auto_prepare_backup: true,
            auto_stage: true
          };
        }

        var beginRes = await postJson(beginUrl, beginPayload, csrf);
        if (beginRes.data && beginRes.data.stage_queued) {
          setStatus(
            root,
            beginRes.data.error_category === "worker_unavailable" ? "warn" : "info",
            beginRes.data.error || "مرحله‌بندی بسته در صف اجراکننده قرار گرفت. پس از تکمیل، دوباره احراز هویت مالک را انجام دهید."
          );
          return;
        }
        if (beginRes.data && beginRes.data.backup_prep_queued) {
          setStatus(
            root,
            "warn",
            beginRes.data.error || "آماده‌سازی پشتیبان تازه در صف قرار گرفت. پس از تکمیل، دوباره احراز هویت مالک را انجام دهید."
          );
          return;
        }
        if (!beginRes.resp.ok || !beginRes.data.ok || !beginRes.data.options) {
          var waErr = beginRes.data && beginRes.data.error;
          if (!waErr) {
            if (beginRes.resp.status === 401 || beginRes.resp.status === 403) {
              waErr = "نشست احراز هویت شما منقضی شده یا مجوز لازم را ندارد. لطفاً صفحه را بازنشانی و دوباره وارد شوید.";
            } else if (beginRes.resp.status === 429) {
              waErr = "تعداد درخواست‌ها بیش از حد مجاز است؛ چند لحظه صبر کنید و دوباره تلاش کنید.";
            } else if (beginRes.resp.status === 503) {
              waErr = "سرویس مستقل امضای مالک در دسترس نیست.";
            } else if (beginRes.resp.status >= 500) {
              waErr = "خطای داخلی سرور هنگام شروع احراز هویت مالک رخ داد (کد " + beginRes.resp.status + ").";
            } else {
              waErr = "صدور چالش احراز هویت مالک مسدود شد.";
            }
          }
          setStatus(root, "error", waErr);
          return;
        }

        var opts = beginRes.data.options;
        var allowCredentials = (opts.allowCredentials || opts.allow_credentials || []).map(function (c) {
          return { type: c.type || "public-key", id: b64uToBytes(c.id) };
        });
        var publicKey = {
          challenge: b64uToBytes(opts.challenge),
          rpId: opts.rpId || opts.rp_id,
          timeout: opts.timeout || opts.timeout_ms || 300000,
          userVerification: "required",
          allowCredentials: allowCredentials
        };

        setStatus(
          root,
          "info",
          operation === "rollback"
            ? "لطفاً بازگشت کنترل‌شده را در Windows Hello یا کلید امنیتی FIDO2 تأیید کنید..."
            : "لطفاً فعال‌سازی انتشار تولید را در Windows Hello یا کلید امنیتی FIDO2 تأیید کنید..."
        );

        var cred = await navigator.credentials.get({ publicKey: publicKey });
        if (!cred || !cred.response) {
          setStatus(root, "error", "تأییدیه احراز هویت‌گر دریافت نشد.");
          return;
        }

        var assertionPayload = {
          id: cred.id,
          rawId: bytesToB64u(cred.rawId),
          type: cred.type,
          response: {
            clientDataJSON: bytesToB64u(cred.response.clientDataJSON),
            authenticatorData: bytesToB64u(cred.response.authenticatorData),
            signature: bytesToB64u(cred.response.signature),
            userHandle: cred.response.userHandle ? bytesToB64u(cred.response.userHandle) : null
          }
        };

        setStatus(root, "info", "در حال راستی‌آزمایی امضای مستقل مالک و ثبت عملیات در صف اجرا...");
        var completeRes = await postJson(
          completeUrl,
          { challenge_id: opts.challenge_id, assertion: assertionPayload },
          csrf
        );

        if (!completeRes.resp.ok || !completeRes.data.ok) {
          setStatus(
            root,
            "error",
            completeRes.data.error || "تأیید امضای مالک ناموفق بود یا چالش منقضی شده است. می‌توانید دوباره تلاش کنید."
          );
          return;
        }

        setStatus(
          root,
          "success",
          completeRes.data.message || "مجوز امضاشده مالک ثبت شد و عملیات در صف اجرا قرار گرفت."
        );
        var nextUrl = completeRes.data.job_url || "";
        window.setTimeout(function () {
          if (nextUrl) {
            window.location.assign(nextUrl);
          } else {
            window.location.reload();
          }
        }, 900);
      } catch (err) {
        setStatus(root, "error", translateWebAuthnError(err));
      } finally {
        inFlight = false;
        btn.disabled = false;
      }
    });
  }

  async function getJson(url) {
    var controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timeout = controller ? window.setTimeout(function () { controller.abort(); }, 15000) : null;
    try {
      var resp = await window.fetch(url, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Accept": "application/json" },
        signal: controller ? controller.signal : undefined
      });
      var data = {};
      try { data = await resp.json(); } catch (_e) { data = {}; }
      return { resp: resp, data: data };
    } finally {
      if (timeout !== null) { window.clearTimeout(timeout); }
    }
  }

  function formatCountdown(seconds) {
    var s = Math.max(0, Math.floor(seconds));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return String(m).padStart(2, "0") + ":" + String(r).padStart(2, "0");
  }

  function safeSessionGet(key) {
    try { return window.sessionStorage.getItem(key) || ""; } catch (_e) { return ""; }
  }
  function safeSessionSet(key, val) {
    try {
      if (val) { window.sessionStorage.setItem(key, val); }
      else { window.sessionStorage.removeItem(key); }
    } catch (_e) {}
  }

  function updateWorkflowPipeline(steps) {
    if (!Array.isArray(steps) || !steps.length) { return; }
    var statusLabelMap = {
      verified: ["pa-ok", "تأییدشده"],
      active: ["pa-ok", "تأییدشده"],
      activated: ["pa-ok", "تأییدشده"],
      consumed: ["pa-info", "مصرف‌شده در فعال‌سازی"],
      pending: ["pa-warn", "در انتظار"],
      queued: ["pa-info", "در صف"],
      running: ["pa-info", "در حال اجرا"],
      warning: ["pa-warn", "هشدار"],
      failed: ["pa-err", "ناموفق"],
      blocked: ["pa-err", "مسدودشده"],
      restarting: ["pa-warn", "در حال بازراه‌اندازی"],
      interrupted_recovery: ["pa-warn", "متوقف / نیازمند بازیابی"],
      unknown: ["pa-warn", "نامشخص / ناقص"]
    };
    steps.forEach(function (st) {
      if (!st || !st.num) { return; }
      var el = document.querySelector('[data-ops-step-num="' + String(st.num) + '"]');
      if (!el) { return; }
      el.classList.remove("is-ok", "is-fail", "is-warn");
      if (st.status === "verified" || st.status === "consumed") { el.classList.add("is-ok"); }
      else if (st.status === "failed" || st.status === "blocked") { el.classList.add("is-fail"); }
      else if (st.status === "warning" || st.status === "pending" || st.status === "interrupted_recovery") { el.classList.add("is-warn"); }
      var badgeWrap = el.querySelector("[data-ops-step-badge]");
      if (badgeWrap) {
        var pair = statusLabelMap[st.status] || ["pa-info", "ناموجود"];
        var span = document.createElement("span");
        span.className = "pa-badge " + pair[0];
        span.textContent = pair[1];
        badgeWrap.innerHTML = "";
        badgeWrap.appendChild(span);
      }
      var detailEl = el.querySelector("[data-ops-step-detail]");
      if (detailEl && typeof st.detail === "string") {
        detailEl.textContent = st.detail;
      }
    });
  }

  function syncWorkerBanner(workerHealth) {
    var banner = document.querySelector("[data-ops-worker-banner]");
    if (!banner || !workerHealth) { return; }
    if (workerHealth.available) {
      banner.hidden = true;
    } else {
      banner.hidden = false;
    }
  }

  function bindMethodSwitcher(container) {
    var tabs = container.querySelectorAll("[data-ops-auth-tab]");
    var panels = container.querySelectorAll("[data-ops-auth-panel]");
    if (!tabs.length || !panels.length) {
      return;
    }
    var switcherKey = container.getAttribute("data-ops-switcher-key") || "";
    var availableMethods = [];
    tabs.forEach(function (tab) {
      var m = tab.getAttribute("data-ops-auth-tab");
      if (m) { availableMethods.push(m); }
    });
    function activate(method, persist) {
      if (availableMethods.indexOf(method) === -1 && availableMethods.length) {
        method = availableMethods[0];
      }
      tabs.forEach(function (tab) {
        var active = tab.getAttribute("data-ops-auth-tab") === method;
        tab.setAttribute("aria-selected", active ? "true" : "false");
        tab.classList.toggle("pa-primary", active);
      });
      panels.forEach(function (panel) {
        panel.hidden = panel.getAttribute("data-ops-auth-panel") !== method;
      });
      if (persist && switcherKey) {
        safeSessionSet("ops_auth_tab:" + switcherKey, method);
      }
    }
    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        activate(tab.getAttribute("data-ops-auth-tab") || "ssh", true);
      });
    });
    var saved = switcherKey ? safeSessionGet("ops_auth_tab:" + switcherKey) : "";
    var def = saved || container.getAttribute("data-default-method") || "ssh";
    activate(def, false);
  }

  function bindSshAuthRoot(root) {
    var beginBtn = root.querySelector("[data-ops-ssh-begin]");
    var cancelBtn = root.querySelector("[data-ops-ssh-cancel]");
    var regenBtn = root.querySelector("[data-ops-ssh-regenerate]");
    var retryCompleteBtn = root.querySelector("[data-ops-ssh-retry-complete]");
    var copyBtn = root.querySelector("[data-ops-ssh-copy]");
    var cmdBox = root.querySelector("[data-ops-ssh-command-box]");
    var cmdCode = root.querySelector("[data-ops-ssh-command]");
    var requestIdEl = root.querySelector("[data-ops-ssh-request-id]");
    var codeInput = root.querySelector("[data-ops-ssh-code-input]");
    var submitCodeBtn = root.querySelector("[data-ops-ssh-submit-code]");
    var timerEl = root.querySelector("[data-ops-ssh-countdown]");
    var phaseEl = root.querySelector("[data-ops-ssh-phase]");
    var jobBox = root.querySelector("[data-ops-ssh-job-box]");
    var jobBadge = root.querySelector("[data-ops-ssh-job-badge]");
    var jobPct = root.querySelector("[data-ops-ssh-job-pct]");
    var jobSpinner = root.querySelector("[data-ops-ssh-job-spinner]");
    var jobBarWrap = root.querySelector("[data-ops-ssh-job-bar-wrap]");
    var jobBar = root.querySelector("[data-ops-ssh-job-bar]");
    var jobSummary = root.querySelector("[data-ops-ssh-job-summary]");
    var jobLog = root.querySelector("[data-ops-ssh-job-log]");
    var jobMeta = root.querySelector("[data-ops-ssh-job-meta]");
    var jobLink = root.querySelector("[data-ops-ssh-job-link]");
    if (!beginBtn) {
      return;
    }

    var operation = root.getAttribute("data-operation") || "activate";
    var beginUrl = root.getAttribute("data-begin-url") || "";
    var targetReleaseId = root.getAttribute("data-target-release-id") || "";

    var inFlight = false;
    var completing = false;
    var submittingCode = false;
    var cancelInFlight = false;
    var activeRequestId = "";
    var activeStatusUrl = "";
    var activeSubmitCodeUrl = "";
    var activeCancelUrl = "";
    var activeCompleteUrl = "";
    var expiresAtEpoch = 0;
    var pollHandle = null;
    var countdownHandle = null;
    var jobPollHandle = null;
    var jobPollToken = 0;

    function stopTimers() {
      if (pollHandle) { window.clearInterval(pollHandle); pollHandle = null; }
      if (countdownHandle) { window.clearInterval(countdownHandle); countdownHandle = null; }
    }
    function stopJobPoll() {
      jobPollToken += 1;
      if (jobSpinner) { jobSpinner.hidden = true; }
      if (jobPollHandle) { window.clearTimeout(jobPollHandle); jobPollHandle = null; }
    }
    function setPhase(label) {
      if (phaseEl) {
        phaseEl.hidden = false;
        phaseEl.textContent = label;
      }
    }

    if (copyBtn && cmdCode) {
      copyBtn.addEventListener("click", function () {
        var text = (cmdCode.textContent || "").trim();
        if (!text) { return; }
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () {
            copyBtn.textContent = "کپی شد";
            window.setTimeout(function () { copyBtn.textContent = "کپی دستور"; }, 1800);
          }).catch(function () {});
        }
      });
    }

    async function trackJob(statusUrl, detailUrl, onVerifiedCallback) {
      stopJobPoll();
      if (!statusUrl) { return; }
      var pageCandId = root.getAttribute("data-candidate-id") || "";
      var pollUrl = statusUrl;
      if (pageCandId && pollUrl && pollUrl.indexOf("candidate_id=") === -1) {
        pollUrl = pollUrl + (pollUrl.indexOf("?") === -1 ? "?" : "&") + "candidate_id=" + encodeURIComponent(pageCandId);
      }
      var myToken = jobPollToken;
      var terminalHandled = false;
      var tickBusy = false;
      var lastReceived = "";
      var retryDelay = 3000;
      if (jobBox) { jobBox.hidden = false; }
      if (jobLink && detailUrl) { jobLink.href = detailUrl; }

      async function tickJob() {
        if (terminalHandled || tickBusy || myToken !== jobPollToken) {
          return terminalHandled;
        }
        tickBusy = true;
        try {
          var res = await getJson(pollUrl);
          if (myToken !== jobPollToken || terminalHandled) {
            return terminalHandled;
          }
          if (res.resp.status === 401 || res.resp.status === 403) {
            terminalHandled = true;
            stopJobPoll();
            setPhase("نشست منقضی شد");
            setStatus(root, "error", "نشست احراز هویت منقضی شده یا دسترسی قطع شده است. لطفاً صفحه را بازنشانی و دوباره وارد شوید.");
            beginBtn.disabled = true;
            return true;
          }
          if (res.resp.status === 404) {
            terminalHandled = true;
            stopJobPoll();
            setPhase("عملیات یافت نشد");
            setStatus(root, "error", "رکورد وضعیت عملیات در سرور یافت نشد.");
            beginBtn.disabled = true;
            return true;
          }
          if (res.resp.status === 429) {
            setStatus(root, "warn", "محدودیت موقت نرخ درخواست در دریافت وضعیت؛ پایش به‌طور خودکار ادامه می‌یابد.");
            throw new Error("rate limited");
          }
          if (!res.resp.ok || !res.data.ok) {
            if (res.resp.status >= 500) {
              setStatus(root, "warn", "اختلال موقت سرور در دریافت وضعیت عملیات (کد " + res.resp.status + ")؛ پایش ادامه دارد.");
            }
            throw new Error("status unavailable");
          }
          var d = res.data;
          lastReceived = new Date(d.observed_at || Date.now()).toLocaleString("fa-IR");
          retryDelay = 3000;
          if (jobMeta) {
            var hb = d.worker_health && d.worker_health.last_seen_at;
            var phaseAge = d.phase_at ? Math.max(0, Math.floor((Date.parse(d.observed_at) - Date.parse(d.phase_at)) / 1000)) : null;
            jobMeta.textContent = "صف: " + (d.queue_seconds || 0) + " ثانیه | اجرا: " + (d.running_seconds == null ? "شروع نشده" : d.running_seconds + " ثانیه") + (phaseAge == null || d.is_terminal ? "" : " | از آخرین مشاهده مرحله: " + phaseAge + " ثانیه") + " | دریافت: " + lastReceived + (d.last_update ? " | آخرین ثبت: " + new Date(d.last_update).toLocaleString("fa-IR") : "") + (hb ? " | ضربان: " + new Date(hb).toLocaleString("fa-IR") : "");
          }
          if (d.worker_health) { syncWorkerBanner(d.worker_health); }
          if (d.workflow_steps && (!pageCandId || (d.workflow_candidate_id && String(d.workflow_candidate_id) === String(pageCandId)))) {
            updateWorkflowPipeline(d.workflow_steps);
          }
          var complete = d.status === "verified" && d.progress_percent === 100;
          var isInterrupted = d.queue_state === "interrupted_recovery";
          var indeterminate = !d.is_terminal && !isInterrupted && !d.heartbeat_stale && d.queue_state === "running";
          if (jobSpinner) { jobSpinner.hidden = d.is_terminal || d.heartbeat_stale || (d.queue_state !== "running" && d.queue_state !== "queued_worker_healthy"); }
          if (d.ui_phase) { setPhase(d.ui_phase); }
          if (jobPct) { jobPct.textContent = isInterrupted ? "متوقف" : (complete ? "100%" : (d.is_terminal ? "پایان عملیات" : "درصد نامشخص")); }
          if (jobBarWrap) {
            if (complete) { jobBarWrap.setAttribute("aria-valuenow", "100"); }
            else { jobBarWrap.removeAttribute("aria-valuenow"); }
            jobBarWrap.hidden = !complete && !indeterminate;
          }
          if (jobBar) {
            jobBar.style.width = complete ? "100%" : "";
            jobBar.className = "pa-ops-progress-fill";
            if (complete) { jobBar.classList.add("is-ok"); }
            else if (indeterminate) { jobBar.classList.add("is-indeterminate"); }
          }
          if (jobBadge) {
            jobBadge.textContent = d.ui_phase || d.status_display || "";
            jobBadge.className = "pa-badge";
            if (complete) { jobBadge.classList.add("pa-ok"); }
            else if (d.status === "verified") { jobBadge.classList.add("pa-warn"); }
            else if (d.is_terminal || isInterrupted) { jobBadge.classList.add("pa-err"); }
            else if (d.queue_state === "queued_worker_unavailable") { jobBadge.classList.add("pa-warn"); }
            else { jobBadge.classList.add("pa-info"); }
          }
          if (jobSummary) {
            jobSummary.textContent = isInterrupted
              ? ((d.worker_health && d.worker_health.detail) || "اجراکننده در میانه عملیات متوقف شده و نیازمند بازیابی است.")
              : (d.summary || d.ui_phase || "");
          }
          if (jobLog && d.log_tail) {
            jobLog.hidden = false;
            if (jobLog.textContent !== d.log_tail) {
              var stick = jobLog.scrollHeight - jobLog.scrollTop - jobLog.clientHeight < 24;
              jobLog.textContent = d.log_tail;
              if (stick) { jobLog.scrollTop = jobLog.scrollHeight; }
            }
          }
          if (!d.is_terminal && isInterrupted) {
            var recGuidance = (d.worker_health && d.worker_health.guidance) || "سرویس اجراکننده را روی سرور بررسی و بازیابی کنید.";
            setStatus(root, "error", "عملیات در میانه اجرا متوقف شده و نیازمند بازیابی است — " + recGuidance);
            // A recovered or interrupted job is still running in the DB. Do not enable another operation.
          } else if (!d.is_terminal && d.queue_state === "queued_worker_unavailable") {
            var guidance = (d.worker_health && d.worker_health.guidance) || "اجراکننده صف عملیات روی سرور غیرفعال یا متوقف است.";
            setStatus(root, "warn", "عملیات در صف ثبت شده اما اجراکننده سرور فعال نیست — " + guidance);
          } else if (!d.is_terminal && d.queue_state === "queued_worker_healthy") {
            setStatus(root, "info", (d.ui_phase || "در صف اجراکننده فعال") + (d.summary ? " — " + d.summary : ""));
          } else if (!d.is_terminal && d.queue_state === "running") {
            setStatus(root, "info", (d.ui_phase || "در حال اجرا") + (d.summary ? " — " + d.summary : ""));
          }
          if (d.is_terminal) {
            terminalHandled = true;
            stopJobPoll();
            if (d.status === "verified" && !complete) {
              // Engine exit is not necessarily sufficient release evidence.
              setStatus(root, "warn", d.summary || "عملیات پایان یافته ولی شواهد کامل نیست؛ گزارش را بررسی کنید.");
              beginBtn.disabled = true;
              inFlight = false;
            } else if (complete) {
              if (typeof onVerifiedCallback === "function") {
                onVerifiedCallback(d);
              } else {
                var okPhase = d.ui_phase || (operation === "rollback" ? "بازگشت موفق" : "انتشار موفق");
                setPhase(okPhase);
                setStatus(root, "success", okPhase + " — " + (d.summary || "عملیات با موفقیت تأیید شد."));
              }
            } else {
              var failPhase = d.ui_phase || (operation === "rollback" ? "بازگشت ناموفق" : "انتشار ناموفق");
              setPhase(failPhase);
              setStatus(root, "error", failPhase + " — " + (d.summary || "عملیات متوقف یا مسدود شد."));
              beginBtn.disabled = false;
              inFlight = false;
            }
            return true;
          }
        } catch (_err) {
          if (jobSpinner) { jobSpinner.hidden = true; }
          retryDelay = Math.min(30000, retryDelay * 2);
          if (jobMeta) { jobMeta.textContent = "ارتباط نامطمئن — آخرین دریافت: " + (lastReceived || "هنوز دریافت نشده"); }
        } finally {
          tickBusy = false;
        }
        return terminalHandled;
      }
      async function scheduleTick() {
        var isDone = await tickJob();
        if (!isDone && !terminalHandled && myToken === jobPollToken) {
          jobPollHandle = window.setTimeout(scheduleTick, document.hidden ? Math.max(15000, retryDelay) : retryDelay);
        }
      }
      await scheduleTick();
    }

    async function completeApprovedRequest() {
      if (completing || !activeRequestId || !activeCompleteUrl) {
        return;
      }
      completing = true;
      stopTimers();
      if (retryCompleteBtn) {
        retryCompleteBtn.hidden = true;
        retryCompleteBtn.disabled = true;
      }
      setPhase("مجوز تأیید شد");
      setStatus(root, "success", "مجوز تأیید شد. در حال ثبت عملیات در صف اجراکننده مجاز...");

      try {
        var csrf = getCsrfToken(root);
        var res = await postJson(activeCompleteUrl, { request_id: activeRequestId }, csrf);
        if (!res.resp.ok || !res.data.ok) {
          var transient = res.resp.status === 503 || res.resp.status === 502 || res.resp.status === 504;
          if (!transient) {
            activeRequestId = "";
            activeSubmitCodeUrl = "";
            activeCompleteUrl = "";
            if (cmdBox) { cmdBox.hidden = true; }
            if (retryCompleteBtn) { retryCompleteBtn.hidden = true; }
            if (regenBtn) { regenBtn.hidden = false; }
            beginBtn.disabled = false;
            inFlight = false;
            setPhase("انتشار ناموفق");
          } else {
            if (cmdBox) { cmdBox.hidden = true; }
            if (retryCompleteBtn) {
              retryCompleteBtn.hidden = false;
              retryCompleteBtn.disabled = false;
            }
            setPhase("خطای موقت شبکه");
          }
          setStatus(
            root,
            "error",
            (res.data && res.data.error) || (transient ? "اختلال موقت در ارتباط؛ برای تکمیل بدون ارسال مجدد کد روی «تلاش مجدد برای ثبت نهایی» کلیک کنید." : "ثبت عملیات پس از تأیید SSH مسدود شد.")
          );
          return;
        }
        activeRequestId = "";
        activeSubmitCodeUrl = "";
        activeCompleteUrl = "";
        if (cmdBox) { cmdBox.hidden = true; }
        if (retryCompleteBtn) { retryCompleteBtn.hidden = true; }
        setPhase(operation === "rollback" ? "در صف بازگشت کنترل‌شده" : "در صف فعال‌سازی انتشار");
        setStatus(root, "info", res.data.message || "مجوز مالک ثبت شد و عملیات در صف اجراکننده مجاز قرار گرفت؛ در انتظار تأیید نهایی موتور انتشار...");
        if (res.data.job_status_url) {
          await trackJob(res.data.job_status_url, res.data.job_url, null);
        } else if (res.data.job_url) {
          window.location.href = res.data.job_url;
        }
      } catch (_err) {
        if (cmdBox) { cmdBox.hidden = true; }
        if (retryCompleteBtn) {
          retryCompleteBtn.hidden = false;
          retryCompleteBtn.disabled = false;
        }
        setPhase("خطای موقت شبکه");
        setStatus(root, "error", "خطای شبکه هنگام ارسال درخواست نهایی؛ بدون نیاز به ارسال مجدد کد، روی «تلاش مجدد برای ثبت نهایی» کلیک کنید.");
      } finally {
        completing = false;
      }
    }

    var pollBusy = false;
    async function pollSshStatus() {
      if (pollBusy || submittingCode || completing || !activeRequestId || !activeStatusUrl) {
        return;
      }
      pollBusy = true;
      try {
        var res = await getJson(activeStatusUrl);
        if (res.resp.status === 401 || res.resp.status === 403) {
          stopTimers();
          activeRequestId = "";
          setPhase("نشست منقضی شد");
          setStatus(root, "error", "نشست احراز هویت شما منقضی شده است. لطفاً صفحه را بازنشانی و دوباره وارد شوید.");
          if (cmdBox) { cmdBox.hidden = true; }
          beginBtn.disabled = false;
          inFlight = false;
          return;
        }
        if (res.resp.status === 429) {
          return;
        }
        var st = res.data && res.data.status ? res.data.status : "";
        if (st === "approved") {
          await completeApprovedRequest();
          return;
        }
        if (st === "expired" || res.resp.status === 404) {
          stopTimers();
          activeRequestId = "";
          setPhase("درخواست منقضی شد");
          setStatus(root, "warn", "درخواست منقضی شد. برای صدور مجوز جدید روی «تولید درخواست جدید» کلیک کنید.");
          if (cmdBox) { cmdBox.hidden = true; }
          if (regenBtn) { regenBtn.hidden = false; }
          beginBtn.disabled = false;
          inFlight = false;
          return;
        }
        if (st === "rejected") {
          stopTimers();
          activeRequestId = "";
          setPhase("انتشار ناموفق");
          setStatus(root, "error", "درخواست تأیید از طریق سرور (SSH) رد شد: " + (res.data.reject_reason || ""));
          if (cmdBox) { cmdBox.hidden = true; }
          if (regenBtn) { regenBtn.hidden = false; }
          beginBtn.disabled = false;
          inFlight = false;
          return;
        }
        if (st === "cancelled") {
          stopTimers();
          activeRequestId = "";
          setStatus(root, "warn", "درخواست تأیید SSH لغو شد.");
          if (cmdBox) { cmdBox.hidden = true; }
          if (regenBtn) { regenBtn.hidden = false; }
          beginBtn.disabled = false;
          inFlight = false;
        }
      } catch (_err) {
        // transient network error; continue polling until expiry
      } finally {
        pollBusy = false;
      }
    }

    async function startSshFlow() {
      if (inFlight) { return; }
      inFlight = true;
      completing = false;
      beginBtn.disabled = true;
      if (regenBtn) { regenBtn.hidden = true; }
      if (retryCompleteBtn) { retryCompleteBtn.hidden = true; }
      stopTimers();
      stopJobPoll();

      setPhase("در حال بررسی پیش‌نیازها");
      setStatus(root, "info", "در حال بررسی پیش‌نیازها و تهیه درخواست تغییرناپذیر تأیید SSH...");

      try {
        var csrf = getCsrfToken(root);
        var payload = {};
        if (operation === "rollback") {
          var reasonEl = root.querySelector("[data-ops-ssh-rollback-reason]");
          payload = {
            target_release_id: targetReleaseId,
            reason: reasonEl ? (reasonEl.value || "").trim() : ""
          };
        } else {
          var noteEl = root.querySelector("[data-ops-ssh-approval-note]");
          payload = {
            approval_note: noteEl ? (noteEl.value || "").trim() : "",
            auto_prepare_backup: true,
            auto_stage: true
          };
        }

        var beginRes = await postJson(beginUrl, payload, csrf);
        if (beginRes.data && beginRes.data.stage_queued) {
          var stageWorkerDown = beginRes.data.error_category === "worker_unavailable";
          setPhase(stageWorkerDown ? "در صف — اجراکننده سرور غیرفعال است" : "در صف مرحله‌بندی بسته");
          setStatus(root, stageWorkerDown ? "warn" : "info", beginRes.data.error || "مرحله‌بندی بسته در صف اجراکننده قرار گرفت؛ پس از تکمیل، درخواست تأیید به‌طور خودکار ادامه می‌یابد.");
          if (beginRes.data.job_status_url) {
            var stageContinued = false;
            await trackJob(beginRes.data.job_status_url, beginRes.data.job_url, function () {
              if (stageContinued || activeRequestId) { return; }
              stageContinued = true;
              inFlight = false;
              beginBtn.disabled = false;
              startSshFlow();
            });
          } else {
            inFlight = false;
            beginBtn.disabled = false;
          }
          return;
        }
        if (beginRes.data && beginRes.data.backup_prep_queued) {
          var bkWorkerDown = beginRes.data.error_category === "worker_unavailable";
          setPhase(bkWorkerDown ? "در صف — اجراکننده سرور غیرفعال است" : "در صف تهیه پشتیبان تازه");
          setStatus(root, "warn", beginRes.data.error || "پشتیبان تازه و آزمایش بازیابی در صف قرار گرفت؛ پس از تکمیل، درخواست تأیید به‌طور خودکار آماده می‌شود.");
          if (beginRes.data.job_status_url) {
            var backupContinued = false;
            await trackJob(beginRes.data.job_status_url, beginRes.data.job_url, function () {
              if (backupContinued || activeRequestId) { return; }
              backupContinued = true;
              inFlight = false;
              beginBtn.disabled = false;
              startSshFlow();
            });
          } else {
            inFlight = false;
            beginBtn.disabled = false;
          }
          return;
        }
        if (!beginRes.resp.ok || !beginRes.data.ok || !beginRes.data.request_id) {
          var cat = (beginRes.data && beginRes.data.error_category) || "";
          var errMsg = beginRes.data && beginRes.data.error;
          var failPhase = "عملیات متوقف شد";
          if (beginRes.resp.status === 503 || cat === "signer_unavailable") {
            failPhase = "سرویس امضا در دسترس نیست";
            errMsg = errMsg || "سرویس مستقل امضای مالک (SSH) در دسترس نیست.";
          } else if (beginRes.resp.status >= 500 || cat === "server_error") {
            failPhase = "خطای سرور";
            errMsg = errMsg || ("خطای داخلی سرور هنگام پردازش درخواست رخ داد (کد " + beginRes.resp.status + "). این خطا به معنای رد امنیتی SSH نیست.");
          } else if (cat === "stage_failed" || cat === "stage_required" || cat === "artifact_acquisition_failed") {
            failPhase = "مرحله‌بندی ناموفق";
            errMsg = errMsg || "مرحله‌بندی بسته انتشار ناموفق یا مسدود شد.";
          } else if (cat === "backup_failed" || cat === "backup_required") {
            failPhase = "پیش‌نیاز پشتیبان برقرار نیست";
            errMsg = errMsg || "آماده‌سازی یا بررسی شواهد پشتیبان ناموفق بود.";
          } else if (cat === "ci_or_artifact_rejected" || cat === "source_sha_mismatch") {
            failPhase = "گیت امنیتی مسدود است";
            errMsg = errMsg || "پیش‌نیازهای CI، اثرانگشت بسته یا تطابق کد مبدأ برقرار نیستند.";
          } else {
            failPhase = "تأیید مالک مسدود شد";
            errMsg = errMsg || "ایجاد درخواست تأیید SSH مسدود شد.";
          }
          setPhase(failPhase);
          setStatus(root, "error", errMsg);
          if (beginRes.data && beginRes.data.job_url && jobBox && jobLink) {
            jobBox.hidden = false;
            jobLink.href = beginRes.data.job_url;
            if (jobSummary) { jobSummary.textContent = errMsg; }
          }
          inFlight = false;
          beginBtn.disabled = false;
          return;
        }

        activeRequestId = beginRes.data.request_id;
        activeStatusUrl = beginRes.data.status_url;
        activeSubmitCodeUrl = beginRes.data.submit_code_url || "";
        activeCancelUrl = beginRes.data.cancel_url;
        activeCompleteUrl = beginRes.data.complete_url;
        expiresAtEpoch = Number(beginRes.data.expires_at || 0);
        submittingCode = false;

        if (requestIdEl) { requestIdEl.textContent = activeRequestId; }
        if (codeInput) { codeInput.value = ""; }
        if (submitCodeBtn) { submitCodeBtn.disabled = false; }
        if (cmdCode) { cmdCode.textContent = beginRes.data.command || ("sudo rastisi-ops issue-code " + activeRequestId); }
        if (cmdBox) { cmdBox.hidden = false; }
        setPhase("منتظر دریافت و ثبت کد تأیید یک‌بارمصرف");
        setStatus(root, "info", "دستور زیر را با دسترسی root روی سرور اجرا کنید و کد عددی ۸ رقمی نمایش‌داده‌شده را در کادر زیر وارد نمایید.");

        countdownHandle = window.setInterval(function () {
          var rem = Math.max(0, expiresAtEpoch - Math.floor(Date.now() / 1000));
          if (timerEl) { timerEl.textContent = formatCountdown(rem); }
          if (rem <= 0 && activeRequestId && !completing) {
            stopTimers();
            activeRequestId = "";
            setPhase("درخواست منقضی شد");
            setStatus(root, "warn", "درخواست منقضی شد. برای صدور مجوز جدید روی «تولید درخواست جدید» کلیک کنید.");
            if (cmdBox) { cmdBox.hidden = true; }
            if (regenBtn) { regenBtn.hidden = false; }
            beginBtn.disabled = false;
            inFlight = false;
          }
        }, 1000);
        if (timerEl) {
          timerEl.textContent = formatCountdown(Math.max(0, expiresAtEpoch - Math.floor(Date.now() / 1000)));
        }
        pollHandle = window.setInterval(pollSshStatus, 2500);
      } catch (_err) {
        setPhase("انتشار ناموفق");
        setStatus(root, "error", "خطا در برقراری ارتباط با سرور برای ایجاد درخواست تأیید SSH.");
        inFlight = false;
        beginBtn.disabled = false;
      }
    }

    beginBtn.addEventListener("click", function (ev) {
      ev.preventDefault();
      startSshFlow();
    });

    if (regenBtn) {
      regenBtn.addEventListener("click", function (ev) {
        ev.preventDefault();
        inFlight = false;
        startSshFlow();
      });
    }

    if (retryCompleteBtn) {
      retryCompleteBtn.addEventListener("click", function (ev) {
        ev.preventDefault();
        completeApprovedRequest();
      });
    }

    if (cancelBtn) {
      cancelBtn.addEventListener("click", async function (ev) {
        ev.preventDefault();
        if (cancelInFlight || !activeRequestId || !activeCancelUrl) { return; }
        cancelInFlight = true;
        cancelBtn.disabled = true;
        var url = activeCancelUrl;
        try {
          var cancelRes = await postJson(url, {}, getCsrfToken(root));
          if (!cancelRes.resp.ok || !cancelRes.data.ok) {
            setStatus(
              root,
              "error",
              (cancelRes.data && cancelRes.data.error) || "لغو درخواست تأیید SSH با خطا مواجه شد؛ می‌توانید دوباره تلاش کنید یا وضعیت را بررسی کنید."
            );
            return;
          }
          stopTimers();
          activeRequestId = "";
          activeStatusUrl = "";
          activeSubmitCodeUrl = "";
          activeCancelUrl = "";
          activeCompleteUrl = "";
          if (codeInput) { codeInput.value = ""; }
          if (cmdBox) { cmdBox.hidden = true; }
          if (regenBtn) { regenBtn.hidden = false; }
          setPhase("درخواست لغو شد");
          setStatus(root, "warn", cancelRes.data.message || "درخواست تأیید SSH لغو شد.");
          beginBtn.disabled = false;
          inFlight = false;
        } catch (_e) {
          setStatus(root, "error", "خطای شبکه هنگام لغو درخواست تأیید SSH؛ درخواست همچنان فعال است و می‌توانید دوباره تلاش کنید.");
        } finally {
          cancelInFlight = false;
          cancelBtn.disabled = false;
        }
      });
    }

    async function submitOtpCode() {
      if (submittingCode || completing || !activeRequestId || !activeSubmitCodeUrl) {
        return;
      }
      var code = codeInput ? (codeInput.value || "").replace(/\s+/g, "").trim() : "";
      if (!/^[0-9]{8}$/.test(code)) {
        setStatus(root, "error", "لطفاً کد عددی ۸ رقمی معتبر صادرشده در ترمینال را وارد کنید.");
        return;
      }
      if (codeInput) { codeInput.value = ""; }
      submittingCode = true;
      if (submitCodeBtn) { submitCodeBtn.disabled = true; }
      setPhase("در حال راستی‌آزمایی کد تأیید");
      setStatus(root, "info", "در حال بررسی مستقل کد تأیید یک‌بارمصرف...");

      try {
        var res = await postJson(activeSubmitCodeUrl, { code: code }, getCsrfToken(root));
        code = "";
        if (!res.resp.ok || !res.data.ok || !res.data.approved) {
          var st = (res.data && res.data.status) || "";
          var terminalErr = res.resp.status === 410 || (res.data && res.data.locked) || st === "expired" || st === "cancelled" || st === "rejected";
          if (terminalErr) {
            stopTimers();
            activeRequestId = "";
            activeSubmitCodeUrl = "";
            if (cmdBox) { cmdBox.hidden = true; }
            if (regenBtn) { regenBtn.hidden = false; }
            beginBtn.disabled = false;
            inFlight = false;
            setPhase("انتشار ناموفق");
          } else {
            setPhase("منتظر ثبت کد تأیید معتبر");
          }
          setStatus(root, "error", (res.data && res.data.error) || "کد تأیید نامعتبر است یا پذیرفته نشد.");
          return;
        }
        await completeApprovedRequest();
      } catch (_err) {
        setPhase("منتظر ثبت کد تأیید معتبر");
        setStatus(root, "error", "خطای شبکه هنگام ارسال کد تأیید؛ درخواست همچنان فعال است و می‌توانید دوباره تلاش کنید.");
      } finally {
        submittingCode = false;
        if (submitCodeBtn) { submitCodeBtn.disabled = false; }
      }
    }

    // Persist non-sensitive UI note/reason across reload (never OTP/secrets/grants)
    var scopeKey = operation === "rollback"
      ? ("rollback:" + targetReleaseId)
      : ("activate:" + (root.getAttribute("data-candidate-id") || beginUrl));
    var noteField = operation === "rollback"
      ? root.querySelector("[data-ops-ssh-rollback-reason]")
      : root.querySelector("[data-ops-ssh-approval-note]");
    if (noteField) {
      var savedNote = safeSessionGet("ops_auth_note:" + scopeKey);
      if (savedNote && !noteField.value) { noteField.value = savedNote; }
      noteField.addEventListener("input", function () {
        safeSessionSet("ops_auth_note:" + scopeKey, (noteField.value || "").slice(0, 500));
      });
    }

    function startCountdownTimer() {
      if (countdownHandle) { window.clearInterval(countdownHandle); countdownHandle = null; }
      countdownHandle = window.setInterval(function () {
        var rem = Math.max(0, expiresAtEpoch - Math.floor(Date.now() / 1000));
        if (timerEl) { timerEl.textContent = formatCountdown(rem); }
        if (rem <= 0 && activeRequestId && !completing) {
          stopTimers();
          activeRequestId = "";
          setPhase("درخواست منقضی شد");
          setStatus(root, "warn", "درخواست منقضی شد. برای صدور مجوز جدید روی «تولید درخواست جدید» کلیک کنید.");
          if (cmdBox) { cmdBox.hidden = true; }
          if (regenBtn) { regenBtn.hidden = false; }
          beginBtn.disabled = false;
          inFlight = false;
        }
      }, 1000);
      if (timerEl) {
        timerEl.textContent = formatCountdown(Math.max(0, expiresAtEpoch - Math.floor(Date.now() / 1000)));
      }
    }

    // Server-authoritative reload recovery: NEVER auto-create a new SSH request on page load
    var activeJobStatusUrl = root.getAttribute("data-active-job-status-url") || "";
    var activeJobUrl = root.getAttribute("data-active-job-url") || "";
    var activeJobType = root.getAttribute("data-active-job-type") || "";
    var recoverableSshRaw = root.getAttribute("data-recoverable-ssh") || "";
    var recoveredSsh = null;
    if (recoverableSshRaw) {
      try { recoveredSsh = JSON.parse(recoverableSshRaw); } catch (_e) { recoveredSsh = null; }
    }

    if (activeJobStatusUrl) {
      inFlight = true;
      beginBtn.disabled = true;
      var resumeCallback = null;
      if (activeJobType === "release_stage" || activeJobType === "backup_run") {
        resumeCallback = function (doneData) {
          inFlight = false;
          beginBtn.disabled = false;
          var donePhase = (doneData && doneData.ui_phase) || "پیش‌نیاز تأیید شد";
          setPhase(donePhase);
          setStatus(
            root,
            "success",
            donePhase + " — اکنون می‌توانید برای شروع تأیید مالک و ادامه انتشار روی دکمه بالا کلیک کنید."
          );
        };
      }
      trackJob(activeJobStatusUrl, activeJobUrl, resumeCallback);
    } else if (recoveredSsh && recoveredSsh.request_id) {
      var rStatus = recoveredSsh.status || "";
      var nowEpoch = Math.floor(Date.now() / 1000);
      var rExp = Number(recoveredSsh.expires_at || 0);
      if (rStatus === "pending" && rExp > nowEpoch) {
        inFlight = true;
        beginBtn.disabled = true;
        activeRequestId = recoveredSsh.request_id;
        activeStatusUrl = recoveredSsh.status_url || "";
        activeSubmitCodeUrl = recoveredSsh.submit_code_url || "";
        activeCancelUrl = recoveredSsh.cancel_url || "";
        activeCompleteUrl = recoveredSsh.complete_url || "";
        expiresAtEpoch = rExp;
        if (requestIdEl) { requestIdEl.textContent = activeRequestId; }
        if (cmdCode) { cmdCode.textContent = recoveredSsh.command || ("sudo rastisi-ops issue-code " + activeRequestId); }
        if (codeInput) { codeInput.value = ""; }
        if (submitCodeBtn) { submitCodeBtn.disabled = false; }
        if (cmdBox) { cmdBox.hidden = false; }
        setPhase("منتظر دریافت و ثبت کد تأیید یک‌بارمصرف");
        setStatus(root, "info", "درخواست تأیید SSH فعال شما از سرور بازیابی شد. کد عددی ۸ رقمی را وارد کنید یا درخواست را لغو نمایید.");
        startCountdownTimer();
        pollHandle = window.setInterval(pollSshStatus, 2500);
      } else if (rStatus === "approved") {
        activeRequestId = recoveredSsh.request_id;
        activeCompleteUrl = recoveredSsh.complete_url || "";
        if (retryCompleteBtn) {
          retryCompleteBtn.hidden = false;
          retryCompleteBtn.disabled = false;
        }
        setPhase("مجوز تأیید شد — آماده ثبت نهایی");
        setStatus(root, "success", "مجوز SSH شما قبلاً تأیید شده است. برای ثبت نهایی عملیات بدون نیاز به کد جدید روی دکمه تکمیل کلیک کنید.");
      } else if (rStatus === "expired" || (rStatus === "pending" && rExp <= nowEpoch)) {
        if (regenBtn) { regenBtn.hidden = false; }
        setPhase("درخواست منقضی شد");
        setStatus(root, "warn", "درخواست تأیید SSH قبلی منقضی شده است. برای صدور درخواست جدید روی «تولید درخواست جدید» کلیک کنید.");
      } else if (recoveredSsh.locked || rStatus === "rejected") {
        if (regenBtn) { regenBtn.hidden = false; }
        setPhase("درخواست قفل یا رد شد");
        setStatus(root, "error", "درخواست تأیید SSH قبلی به دلیل محدودیت تلاش یا رد شدن بسته شده است. می‌توانید درخواست جدیدی ایجاد کنید.");
      } else if (rStatus === "cancelled") {
        if (regenBtn) { regenBtn.hidden = false; }
        setPhase("درخواست لغو شد");
        setStatus(root, "warn", "درخواست تأیید SSH قبلی لغو شده است.");
      } else if (rStatus === "unavailable") {
        setPhase("سرویس امضا در دسترس نیست");
        setStatus(root, "warn", "سرویس امضای مستقل مالک در حال حاضر در دسترس نیست.");
      }
    }

    if (submitCodeBtn) {
      submitCodeBtn.addEventListener("click", function (ev) {
        ev.preventDefault();
        submitOtpCode();
      });
    }
    if (codeInput) {
      codeInput.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") {
          ev.preventDefault();
          submitOtpCode();
        }
      });
    }
  }

  function init() {
    document.querySelectorAll("[data-ops-auth-switcher]").forEach(bindMethodSwitcher);
    document.querySelectorAll("[data-ops-owner-enroll-root]").forEach(bindEnrollmentRoot);
    document.querySelectorAll("[data-ops-owner-auth-root]").forEach(bindAuthRoot);
    document.querySelectorAll("[data-ops-ssh-auth-root]").forEach(bindSshAuthRoot);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
