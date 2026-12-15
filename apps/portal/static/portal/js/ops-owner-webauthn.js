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
            auto_prepare_backup: true
          };
        }

        var beginRes = await postJson(beginUrl, beginPayload, csrf);
        if (beginRes.data && beginRes.data.backup_prep_queued) {
          setStatus(
            root,
            "warn",
            beginRes.data.error || "آماده‌سازی پشتیبان تازه در صف قرار گرفت. پس از تکمیل، دوباره احراز هویت مالک را انجام دهید."
          );
          return;
        }
        if (!beginRes.resp.ok || !beginRes.data.ok || !beginRes.data.options) {
          setStatus(root, "error", beginRes.data.error || "صدور چالش احراز هویت مالک مسدود شد.");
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
    var resp = await window.fetch(url, {
      method: "GET",
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    });
    var data = {};
    try {
      data = await resp.json();
    } catch (_e) {
      data = {};
    }
    return { resp: resp, data: data };
  }

  function formatCountdown(seconds) {
    var s = Math.max(0, Math.floor(seconds));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return String(m).padStart(2, "0") + ":" + String(r).padStart(2, "0");
  }

  function bindMethodSwitcher(container) {
    var tabs = container.querySelectorAll("[data-ops-auth-tab]");
    var panels = container.querySelectorAll("[data-ops-auth-panel]");
    if (!tabs.length || !panels.length) {
      return;
    }
    function activate(method) {
      tabs.forEach(function (tab) {
        var active = tab.getAttribute("data-ops-auth-tab") === method;
        tab.setAttribute("aria-selected", active ? "true" : "false");
        tab.classList.toggle("pa-primary", active);
      });
      panels.forEach(function (panel) {
        panel.hidden = panel.getAttribute("data-ops-auth-panel") !== method;
      });
    }
    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        activate(tab.getAttribute("data-ops-auth-tab") || "ssh");
      });
    });
    var def = container.getAttribute("data-default-method") || "ssh";
    activate(def);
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
    var jobSummary = root.querySelector("[data-ops-ssh-job-summary]");
    var jobLog = root.querySelector("[data-ops-ssh-job-log]");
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
      if (jobPollHandle) { window.clearInterval(jobPollHandle); jobPollHandle = null; }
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
      var myToken = jobPollToken;
      var terminalHandled = false;
      var tickBusy = false;
      if (jobBox) { jobBox.hidden = false; }
      if (jobLink && detailUrl) { jobLink.href = detailUrl; }

      async function tickJob() {
        if (terminalHandled || tickBusy || myToken !== jobPollToken) {
          return terminalHandled;
        }
        tickBusy = true;
        try {
          var res = await getJson(statusUrl);
          if (myToken !== jobPollToken || terminalHandled) {
            return terminalHandled;
          }
          if (!res.resp.ok || !res.data.ok) { return false; }
          var d = res.data;
          if (d.ui_phase) { setPhase(d.ui_phase); }
          if (jobSummary) {
            jobSummary.textContent = (d.ui_phase || d.status_display || "") + " — پیشرفت: " + (d.progress_percent || 0) + "% (" + (d.summary || "") + ")";
          }
          if (jobLog && d.log_tail) {
            jobLog.hidden = false;
            jobLog.textContent = d.log_tail;
          }
          if (d.is_terminal) {
            terminalHandled = true;
            stopJobPoll();
            if (d.status === "verified") {
              if (typeof onVerifiedCallback === "function") {
                onVerifiedCallback(d);
              } else {
                setPhase("انتشار موفق");
                setStatus(root, "success", "انتشار موفق — " + (d.summary || "عملیات با موفقیت تأیید شد."));
              }
            } else {
              setPhase("انتشار ناموفق");
              setStatus(root, "error", "انتشار ناموفق — " + (d.summary || "عملیات متوقف یا مسدود شد."));
              beginBtn.disabled = false;
              inFlight = false;
            }
            return true;
          }
        } catch (_err) {
          // transient polling error; keep retrying
        } finally {
          tickBusy = false;
        }
        return terminalHandled;
      }
      var isDone = await tickJob();
      if (!isDone && !terminalHandled && myToken === jobPollToken) {
        jobPollHandle = window.setInterval(tickJob, 3000);
      }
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
        setPhase("در حال انتشار");
        setStatus(root, "info", res.data.message || "عملیات در صف اجراکننده قرار گرفت؛ در حال پایش اجرای زنده...");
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
          setPhase("در حال آماده‌سازی بسته");
          setStatus(root, "info", beginRes.data.error || "مرحله‌بندی بسته در صف اجراکننده قرار گرفت؛ پس از تکمیل، درخواست تأیید به‌طور خودکار ادامه می‌یابد.");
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
          setPhase("در حال تهیه پشتیبان");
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
          setPhase("انتشار ناموفق");
          setStatus(root, "error", beginRes.data.error || "ایجاد درخواست تأیید SSH مسدود شد.");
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
