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

  function init() {
    document.querySelectorAll("[data-ops-owner-enroll-root]").forEach(bindEnrollmentRoot);
    document.querySelectorAll("[data-ops-owner-auth-root]").forEach(bindAuthRoot);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
