(function () {
  'use strict';

  var hasUnsavedInput = false;

  function announce(msg) {
    var live = document.getElementById('dmLiveStatus');
    if (live) live.textContent = msg;
  }

  function isFormControl(el) {
    if (!el || !el.tagName) return false;
    return /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);
  }

  function markDirtyFromEvent(e) {
    var target = e && e.target;
    if (!isFormControl(target)) return;
    if (!target.closest || !target.closest('.dm-scope')) return;
    if (target.hasAttribute('data-dm-mode-radio')) return;
    hasUnsavedInput = true;
  }

  document.addEventListener('input', markDirtyFromEvent, true);
  document.addEventListener('change', markDirtyFromEvent, true);

  function userHasUnsavedOrActiveInput() {
    if (hasUnsavedInput) return true;
    var ae = document.activeElement;
    if (isFormControl(ae) && !ae.hasAttribute('data-dm-mode-radio') && ae.closest && ae.closest('.dm-scope')) {
      return true;
    }
    var controls = document.querySelectorAll('.dm-scope input, .dm-scope textarea, .dm-scope select');
    for (var i = 0; i < controls.length; i++) {
      var c = controls[i];
      if (c.hasAttribute('data-dm-mode-radio')) continue;
      if (c.type === 'hidden' || c.type === 'submit' || c.type === 'button') continue;
      if (c.type === 'checkbox' || c.type === 'radio') {
        if (c.checked !== c.defaultChecked) return true;
      } else if (c.tagName === 'SELECT') {
        for (var j = 0; j < c.options.length; j++) {
          if (c.options[j].selected !== c.options[j].defaultSelected) return true;
        }
      } else {
        if (c.value !== c.defaultValue) return true;
      }
    }
    return false;
  }

  function showReloadNotice(container) {
    if (!container || container.querySelector('[data-testid="dm-poll-notice"]')) return;
    var notice = document.createElement('div');
    notice.className = 'dm-helper dm-poll-notice';
    notice.setAttribute('role', 'status');
    notice.setAttribute('data-testid', 'dm-poll-notice');
    notice.innerHTML = '<span>وضعیت دامنه به‌روزرسانی شد. برای دیدن آخرین وضعیت (بدون از دست رفتن اطلاعات واردشده) پس از ذخیره صفحه را تازه‌سازی کنید.</span>' +
      '<button type="button" class="dm-btn dm-btn--sm dm-btn--primary" data-dm-reload>تازه‌سازی صفحه</button>';
    container.insertBefore(notice, container.firstChild);
    var reloadBtn = notice.querySelector('[data-dm-reload]');
    if (reloadBtn) {
      reloadBtn.addEventListener('click', function () { window.location.reload(); });
    }
    announce('وضعیت دامنه به‌روزرسانی شد.');
  }

  function handleStateChanged() {
    if (userHasUnsavedOrActiveInput()) {
      showReloadNotice(document.querySelector('[data-testid="domain-settings"]'));
    } else {
      window.location.reload();
    }
  }

  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    var ok = false;
    try {
      ok = document.execCommand('copy') === true;
    } catch (err) {
      ok = false;
    }
    ta.remove();
    return ok;
  }

  // 1. Copy button: raw value & "کپی شد" ONLY after verified copy success
  document.addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('[data-copy]') : null;
    if (!btn) return;
    var text = btn.getAttribute('data-copy');
    if (text === null) return;

    var onSuccess = function () {
      var prev = btn.getAttribute('data-copy-prev') || btn.textContent;
      btn.setAttribute('data-copy-prev', prev);
      btn.textContent = 'کپی شد';
      btn.classList.add('dm-btn--copied');
      announce('مقدار در کلیپ‌بورد کپی شد.');
      setTimeout(function () {
        btn.textContent = prev;
        btn.classList.remove('dm-btn--copied');
      }, 1500);
    };

    var onFailure = function () {
      announce('کپی خودکار انجام نشد؛ لطفاً مقدار را به‌صورت دستی کپی کنید.');
    };

    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(text).then(onSuccess, function () {
        if (fallbackCopy(text)) onSuccess();
        else onFailure();
      });
    } else {
      if (fallbackCopy(text)) onSuccess();
      else onFailure();
    }
  });

  // 2. Safe background re-check across all autorefresh domains (bounded total budget)
  (function () {
    var rows = Array.prototype.slice.call(document.querySelectorAll('[data-autorefresh]'));
    var items = [];
    for (var i = 0; i < rows.length; i++) {
      var form = rows[i].querySelector('form[data-refresh-form]');
      if (form) {
        items.push({ form: form, expected: rows[i].getAttribute('data-expected') });
      }
    }
    if (!items.length || !window.fetch) return;
    var count = 0, MAX = 6, DELAY = 45000, idx = 0;
    function tick() {
      if (count >= MAX) return;
      if (document.visibilityState !== 'visible') { setTimeout(tick, DELAY); return; }
      var item = items[idx % items.length];
      idx++;
      count++;
      fetch(item.form.action, {
        method: 'POST',
        body: new FormData(item.form),
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'fetch' }
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && d.ok && d.outcome !== item.expected) {
            handleStateChanged();
          } else {
            setTimeout(tick, DELAY);
          }
        })
        .catch(function () {});
    }
    setTimeout(tick, DELAY);
  })();

  // 3. Silent DB status polling across all active wizards (bounded total budget, zero DNS lookup)
  (function () {
    var wizards = Array.prototype.slice.call(document.querySelectorAll('[data-testid="domain-wizard"][data-status-url]'));
    if (!wizards.length || !window.fetch) return;
    var items = wizards.map(function (el) {
      return {
        url: el.getAttribute('data-status-url'),
        initial: el.getAttribute('data-state')
      };
    });
    var count = 0, MAX = 40, DELAY = 20000, idx = 0;
    function tick() {
      if (count >= MAX) return;
      if (document.visibilityState !== 'visible') { setTimeout(tick, DELAY); return; }
      var item = items[idx % items.length];
      idx++;
      count++;
      fetch(item.url, {
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'fetch' },
        cache: 'no-store'
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && d.state && d.state !== item.initial) {
            handleStateChanged();
          } else {
            setTimeout(tick, DELAY);
          }
        })
        .catch(function () { setTimeout(tick, DELAY * 3); });
    }
    setTimeout(tick, DELAY);
  })();

  // 4. OTP input normalization (preserves leading zeros & normalizes Persian/Arabic digits)
  (function () {
    var otp = document.getElementById('id_code');
    if (!otp) return;
    var map = {
      '۰': '0', '۱': '1', '۲': '2', '۳': '3', '۴': '4',
      '۵': '5', '۶': '6', '۷': '7', '۸': '8', '۹': '9',
      '٠': '0', '١': '1', '٢': '2', '٣': '3', '٤': '4',
      '٥': '5', '٦': '6', '٧': '7', '٨': '8', '٩': '9'
    };
    otp.addEventListener('input', function () {
      var normalized = otp.value.replace(/[۰-۹٠-٩]/g, function (ch) { return map[ch] || ch; }).replace(/[^0-9]/g, '').slice(0, 6);
      if (otp.value !== normalized) otp.value = normalized;
    });
  })();

  // 5. V4 Interactive Stage UX: Support strip visibility, Method Chooser (Assist vs Manual), Multi-Domain Switcher
  function syncSupportStrip() {
    var strip = document.querySelector('[data-testid="domain-support-strip"]');
    if (!strip) return;
    var visibleRow = document.querySelector('[data-testid="custom-domain-row"]:not([hidden])');
    if (!visibleRow) {
      strip.hidden = false;
      return;
    }
    var code = visibleRow.getAttribute('data-wiz-code') || '';
    var hasAssist = visibleRow.getAttribute('data-has-assist') === '1';
    strip.hidden = (code === 'active' || code === 'ready_for_confirmation' || hasAssist || visibleRow.dataset.dmFlow === 'method' || visibleRow.dataset.dmFlow === 'assist');
  }

  // The chosen prototype has a distinct provider screen, method screen and action screen.
  // Session storage is UI-only; real forms, authority and phase transitions remain server-owned.
  var domainFlows = {};
  function remember(flow, mode) {
    try { sessionStorage.setItem(flow.key, mode); } catch (e) {}
  }
  function applyDomainMode(domainId, mode, focus) {
    var flow = domainFlows[domainId];
    if (!flow) return;
    if (mode === 'provider' && !flow.providerForm) mode = 'method';
    var choosing = mode === 'method' || mode === 'provider';
    var manual = mode === 'manual';
    var assist = mode === 'assist';
    flow.row.dataset.dmFlow = mode;
    flow.chooser.hidden = mode !== 'method';
    flow.providerScreen.hidden = mode !== 'provider';
    flow.state.hidden = choosing || assist;
    if (flow.manual) flow.manual.hidden = !manual;
    if (flow.assist) flow.assist.hidden = !assist;
    if (flow.actions) flow.actions.hidden = !manual;
    if (flow.tech) flow.tech.hidden = !manual;
    flow.back.hidden = choosing;
    if (flow.providerForm) {
      if (mode === 'provider') flow.providerSlot.appendChild(flow.providerForm);
      else flow.providerHome.parentNode.insertBefore(flow.providerForm, flow.providerHome);
      var providerSubmit = flow.providerForm.querySelector('button[type="submit"]');
      if (providerSubmit) {
        providerSubmit.classList.toggle('dm-btn--primary', mode === 'provider');
        providerSubmit.textContent = mode === 'provider' ? 'ادامه' : 'نمایش راهنمای این سرویس';
      }
    }
    var providerBack = flow.chooser.querySelector('[data-dm-provider-back]');
    providerBack.hidden = !flow.providerForm;
    var heading = flow.progress.querySelector('[data-dm-progress-label]');
    var number = flow.progress.querySelector('[data-dm-progress-number]');
    heading.textContent = mode === 'provider' ? 'شرکت ارائه‌دهنده' : mode === 'method' ? 'روش اتصال' : assist ? 'درخواست کمک' : flow.realLabel;
    number.textContent = mode === 'provider' ? '۲ از ۴' : '۳ از ۴';
    flow.progress.dataset.uiStep = mode === 'provider' ? '2' : '3';
    if (assist && flow.assist) {
      var reqDetails = flow.assist.querySelector('[data-testid="assist-request"]');
      if (reqDetails) reqDetails.open = true;
    }
    if (manual || assist) {
      var selected = flow.chooser.querySelector('input[value="' + mode + '"]');
      if (selected) selected.checked = true;
    }
    remember(flow, mode);
    syncSupportStrip();
    if (focus) {
      var screen = mode === 'provider' ? flow.providerScreen : mode === 'method' ? flow.chooser : assist ? flow.assist : flow.state;
      var h = screen && (screen.querySelector('h2') || screen.querySelector('summary'));
      if (h) { h.setAttribute('tabindex', '-1'); h.focus({preventScroll: true}); }
    }
  }

  document.querySelectorAll('[data-testid="domain-method-chooser"]').forEach(function (chooser) {
    var row = chooser.closest('[data-testid="custom-domain-row"]');
    var id = row.dataset.domainId;
    var providerForm = row.querySelector('[data-testid="provider-chooser"]');
    var home = document.createComment('provider form home');
    if (providerForm) providerForm.parentNode.insertBefore(home, providerForm);
    var progress = row.querySelector('[data-dm-progress-head]');
    var f = domainFlows[id] = {
      row: row, chooser: chooser, providerForm: providerForm, providerHome: home,
      providerScreen: row.querySelector('[data-dm-provider-screen]'),
      providerSlot: row.querySelector('[data-dm-provider-slot]'),
      state: row.querySelector('[data-testid="wizard-state"]'),
      manual: row.querySelector('[data-dm-manual-panel]'),
      assist: row.querySelector('[data-dm-assist-panel]'),
      actions: row.querySelector('[data-dm-primary-actions]'),
      tech: row.querySelector('[data-testid="wizard-tech-details"]'),
      back: row.querySelector('[data-dm-method-back]'),
      progress: progress,
      realLabel: progress.querySelector('[data-dm-progress-label]').textContent,
      realNumber: progress.querySelector('[data-dm-progress-number]').textContent,
      key: 'rastisi-domain-v41:' + id + ':' + row.querySelector('.dm-domain-context').textContent.trim()
    };
    var saved = '';
    try { saved = sessionStorage.getItem(f.key) || ''; } catch (e) {}
    var first = providerForm && providerForm.dataset.providerChosen !== '1' ? 'provider' : 'method';
    if (saved === 'manual' || saved === 'assist' || saved === 'method') first = saved;
    if (chooser.dataset.assistClosed === '1' && saved === 'assist') first = 'method';
    if (providerForm) {
      providerForm.addEventListener('submit', function () {
        if (f.row.dataset.dmFlow === 'provider') remember(f, 'method');
      });
    }
    applyDomainMode(id, first, false);
  });

  document.addEventListener('click', function (e) {
    var b = e.target && e.target.closest ? e.target.closest('[data-dm-method-next],[data-dm-provider-skip],[data-dm-provider-back],[data-dm-back-to-method]') : null;
    if (!b) return;
    var row = b.closest('[data-testid="custom-domain-row"]');
    if (!row) return;
    var id = row.dataset.domainId;
    var f = domainFlows[id];
    if (!f) return;
    if (b.hasAttribute('data-dm-provider-back')) applyDomainMode(id, 'provider', true);
    else if (b.hasAttribute('data-dm-provider-skip') || b.hasAttribute('data-dm-back-to-method')) applyDomainMode(id, 'method', true);
    else {
      var selected = f.chooser.querySelector('input:checked');
      if (selected) applyDomainMode(id, selected.value, true);
    }
  });

  // Multi-domain tab switcher
  document.addEventListener('click', function (e) {
    var tab = e.target && e.target.closest ? e.target.closest('[data-dm-switch-domain]') : null;
    if (!tab) return;
    var targetId = tab.getAttribute('data-dm-switch-domain');
    var tabs = document.querySelectorAll('[data-dm-switch-domain]');
    for (var i = 0; i < tabs.length; i++) {
      tabs[i].setAttribute('aria-selected', tabs[i].getAttribute('data-dm-switch-domain') === targetId ? 'true' : 'false');
    }
    var rows = document.querySelectorAll('[data-testid="custom-domain-row"]');
    for (var j = 0; j < rows.length; j++) {
      rows[j].hidden = (rows[j].getAttribute('data-domain-id') !== targetId);
    }
    syncSupportStrip();
  });

  // Toggle manual DNS records while assist request is active
  document.addEventListener('click', function (e) {
    var toggle = e.target && e.target.closest ? e.target.closest('[data-dm-toggle-manual]') : null;
    if (!toggle) return;
    var domainId = toggle.getAttribute('data-dm-toggle-manual');
    var manualPanel = document.querySelector('[data-dm-manual-panel="' + domainId + '"]');
    if (manualPanel) {
      manualPanel.hidden = !manualPanel.hidden;
      toggle.textContent = manualPanel.hidden ? 'مشاهده رکوردهای دستی' : 'پنهان کردن رکوردهای دستی';
    }
  });

  // Open "Add another domain" inside advanced section from Active state
  document.addEventListener('click', function (e) {
    var addBtn = e.target && e.target.closest ? e.target.closest('[data-dm-open-add-more]') : null;
    if (!addBtn) return;
    var outer = document.querySelector('[data-testid="domain-advanced-outer"]');
    if (outer) outer.open = true;
    var addMore = document.querySelector('[data-testid="domain-add-more"]');
    if (addMore) addMore.open = true;
    var hostInput = document.getElementById('domainHostname');
    if (hostInput) {
      hostInput.scrollIntoView({ behavior: 'smooth', block: 'center' });
      hostInput.focus();
    }
  });

  // Direct Help CTA -> switch to Specialist Assist mode or focus domain input on first visit
  document.addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('[data-dm-open-assist]') : null;
    if (!btn) return;
    var visibleRow = document.querySelector('[data-testid="custom-domain-row"]:not([hidden])');
    if (visibleRow) {
      var domainId = visibleRow.getAttribute('data-domain-id');
      var assistRadio = visibleRow.querySelector('[data-dm-mode-radio="' + domainId + '"][value="assist"]');
      if (assistRadio) {
        applyDomainMode(domainId, 'assist');
      }
      var assist = visibleRow.querySelector('[data-testid="domain-assist"]');
      if (assist) {
        var p = assist.parentElement;
        while (p) {
          if (p.tagName === 'DETAILS') p.open = true;
          p = p.parentElement;
        }
        var reqDetails = assist.querySelector('[data-testid="assist-request"]');
        if (reqDetails) reqDetails.open = true;
        if (typeof assist.scrollIntoView === 'function') {
          assist.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        var targetControl = assist.querySelector('textarea, input[type="radio"]:not(:disabled), input:not([type="hidden"]), button[type="submit"], summary');
        if (targetControl && typeof targetControl.focus === 'function') {
          targetControl.focus();
        }
        announce('بخش درخواست کمک کارشناس باز شد.');
        return;
      }
    }
    var prereq = document.querySelector('[data-testid="assist-prereq-note"]');
    if (prereq) prereq.hidden = false;
    var hostInput = document.getElementById('domainHostname');
    if (hostInput) {
      if (typeof hostInput.scrollIntoView === 'function') {
        hostInput.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
      hostInput.focus();
    }
    announce('ابتدا نام دامنه خود را وارد کنید تا درخواست کمک کارشناس فعال شود.');
  });

  syncSupportStrip();
})();
