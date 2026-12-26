/* RastiSi admin — shared design layer behaviour (WP-03 V2, see admin_ui.css).
 *
 *   data-au-open="#id"      open the <dialog id> (modal) with topmost-aware focus trap & focus restore
 *   data-au-close           close the enclosing <dialog>
 *   data-au-confirm="text"  ask before an irreversible action: the click/submit goes ahead only after the person confirms in a modal
 *                           (works on <button>, <a> and <form>); no text means the generic Persian prompt below.
 *   .au-switch [data-au-autosubmit]  submits the enclosing form when the switch flips.
 *   .au-acc  accordion: the trigger button (aria-expanded/aria-controls) shows or hides its panel; nothing is saved by opening it.
 *   #admin-modal-content    generic HTMX modal host: scoped lifecycle, background inert isolation,
 *                           topmost-aware focus trap, Escape coordination, and resilient focus restoration.
 *   details.products-more   close row action dropdown on Escape or outside click.
 */
(function () {
  'use strict';
  var GENERIC = 'این عمل قابل بازگشت نیست. ادامه می‌دهید؟';
  var FOCUSABLE = 'a[href],button:not([disabled]),input:not([type="hidden"]):not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])';
  var dialogOpeners = new WeakMap();
  var wiredDialogs = new WeakSet();
  var overlayHost = null;
  var overlayOpener = null;
  var overlayOpenerHint = null;
  var appInertOwned = false;

  function getGenericOverlayHost() {
    var content = document.getElementById('admin-modal-content');
    if (!content) return null;
    var host = content.closest('.overlay');
    return host || null;
  }

  /* Strict visual top-layer order:
   * 1) Last open native <dialog open> (top-layer: #au-confirm-dialog / management_modal / au-modal)
   * 2) #adminV2CommandPalette.open (z-index: 150)
   * 3) Generic HTMX modal host containing #admin-modal-content (.overlay.open, z-index: 100)
   * 4) #adminMobileDrawer.open (z-index: 60)
   */
  function getTopmostModal() {
    var openDialogs = document.querySelectorAll('dialog[open]');
    if (openDialogs.length) return openDialogs[openDialogs.length - 1];
    var palette = document.getElementById('adminV2CommandPalette');
    if (palette && palette.classList.contains('open')) return palette;
    var host = overlayHost || getGenericOverlayHost();
    if (host && host.classList.contains('open')) return host;
    var drawer = document.getElementById('adminMobileDrawer');
    if (drawer && drawer.classList.contains('open')) return drawer;
    return null;
  }

  function visibleFocusables(container) {
    if (!container) return [];
    return Array.prototype.slice.call(container.querySelectorAll(FOCUSABLE)).filter(function (el) {
      if (el.hasAttribute('disabled') || el.getAttribute('aria-hidden') === 'true') return false;
      if (el.closest('[hidden]') || el.closest('[inert]')) return false;
      if (el.tabIndex < 0) return false;
      var style = window.getComputedStyle(el);
      if (style.display === 'none' || style.visibility === 'hidden') return false;
      return el.getClientRects().length > 0;
    });
  }

  function trapTab(e, container) {
    if (e.key !== 'Tab') return;
    var items = visibleFocusables(container);
    if (!items.length) {
      e.preventDefault();
      if (container && container.focus) {
        if (!container.hasAttribute('tabindex')) container.setAttribute('tabindex', '-1');
        container.focus();
      }
      return;
    }
    var first = items[0];
    var last = items[items.length - 1];
    var active = document.activeElement;
    if (e.shiftKey) {
      if (active === first || !container.contains(active)) {
        e.preventDefault();
        last.focus();
      }
    } else if (active === last || !container.contains(active)) {
      e.preventDefault();
      first.focus();
    }
  }

  function captureOpenerHint(el) {
    if (!el || el.nodeType !== 1) return null;
    return {
      id: el.id || '',
      hxGet: el.getAttribute('hx-get') || '',
      testid: el.getAttribute('data-testid') || '',
    };
  }

  function resolveFallbackFocusTarget(hint) {
    if (hint) {
      if (hint.id) {
        var byId = document.getElementById(hint.id);
        if (byId && byId.getClientRects().length > 0) return byId;
      }
      if (hint.hxGet) {
        var triggers = document.querySelectorAll('[hx-get]');
        for (var i = 0; i < triggers.length; i++) {
          if (triggers[i].getAttribute('hx-get') === hint.hxGet && triggers[i].getClientRects().length > 0) {
            return triggers[i];
          }
        }
      }
      if (hint.testid) {
        var byTest = document.querySelector('[data-testid="' + hint.testid.replace(/"/g, '') + '"]');
        if (byTest && byTest.getClientRects().length > 0) return byTest;
      }
    }
    var main = document.querySelector('main.content');
    if (main) {
      var primaryBtn = main.querySelector('.btn-primary, button:not([disabled]), a[href]');
      if (primaryBtn && primaryBtn.getClientRects().length > 0) return primaryBtn;
      if (!main.hasAttribute('tabindex')) main.setAttribute('tabindex', '-1');
      return main;
    }
    return null;
  }

  function restoreFocus(el, hint) {
    var target = (el && el.isConnected && el.getClientRects && el.getClientRects().length > 0)
      ? el
      : resolveFallbackFocusTarget(hint);
    if (target && typeof target.focus === 'function') {
      try { target.focus({ preventScroll: true }); } catch (e) { try { target.focus(); } catch (err) {} }
    }
  }

  function setBackgroundInertForGenericModal(locked) {
    var app = document.querySelector('.app');
    if (!app) return;
    if (locked) {
      if (!app.hasAttribute('inert')) {
        app.setAttribute('inert', '');
        app.setAttribute('aria-hidden', 'true');
        appInertOwned = true;
      }
    } else if (appInertOwned) {
      app.removeAttribute('inert');
      app.removeAttribute('aria-hidden');
      appInertOwned = false;
    }
  }

  function wireDialog(dlg) {
    if (!dlg || wiredDialogs.has(dlg) || dlg.hasAttribute('data-management-modal')) return;
    wiredDialogs.add(dlg);
    dlg.addEventListener('keydown', function (e) {
      if (getTopmostModal() !== dlg) return;
      trapTab(e, dlg);
    });
    dlg.addEventListener('close', function () {
      var entry = dialogOpeners.get(dlg);
      dialogOpeners.delete(dlg);
      if (entry) restoreFocus(entry.el, entry.hint);
    });
  }

  function openDialog(dlg, opener) {
    if (!dlg) return;
    if (dlg.hasAttribute('data-management-modal')) {
      return window.RastiManagementModal && window.RastiManagementModal.open(dlg, opener);
    }
    wireDialog(dlg);
    var openerEl = opener || document.activeElement;
    dialogOpeners.set(dlg, { el: openerEl, hint: captureOpenerHint(openerEl) });
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal();
    } else {
      dlg.setAttribute('open', '');
    }
    var items = visibleFocusables(dlg);
    if (items.length) {
      items[0].focus();
    } else if (dlg.focus) {
      if (!dlg.hasAttribute('tabindex')) dlg.setAttribute('tabindex', '-1');
      dlg.focus();
    }
  }

  function closeDialog(dlg) {
    if (!dlg) return;
    if (dlg.hasAttribute('data-management-modal')) {
      return window.RastiManagementModal && window.RastiManagementModal.close(dlg);
    }
    if (typeof dlg.close === 'function') {
      if (dlg.open) dlg.close();
    } else {
      dlg.removeAttribute('open');
      var entry = dialogOpeners.get(dlg);
      dialogOpeners.delete(dlg);
      if (entry) restoreFocus(entry.el, entry.hint);
    }
  }

  function confirmDialog() {
    var dlg = document.getElementById('au-confirm-dialog');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = 'au-confirm-dialog';
    dlg.className = 'au-modal';
    dlg.setAttribute('aria-labelledby', 'au-confirm-title');
    dlg.setAttribute('aria-describedby', 'au-confirm-text');
    dlg.innerHTML = '<div class="au-modal__head"><h3 id="au-confirm-title">تأیید عملیات</h3><button type="button" class="au-x" data-au-close aria-label="بستن">×</button></div>' +
      '<div class="au-modal__body"><p id="au-confirm-text" style="margin:0"></p></div>' +
      '<div class="au-modal__foot"><button type="button" class="au-btn au-btn--primary" id="au-confirm-yes">تأیید و ادامه</button>' +
      '<button type="button" class="au-btn au-btn--ghost" data-au-close>انصراف</button></div>';
    document.body.appendChild(dlg);
    wireDialog(dlg);
    return dlg;
  }

  function askConfirm(text, proceed, opener) {
    var dlg = confirmDialog();
    dlg.querySelector('#au-confirm-text').textContent = text || GENERIC;
    var yes = dlg.querySelector('#au-confirm-yes');
    var fresh = yes.cloneNode(true);
    yes.parentNode.replaceChild(fresh, yes);
    fresh.addEventListener('click', function () { closeDialog(dlg); proceed(); });
    openDialog(dlg, opener);
  }

  function setAccordion(acc, open) {
    var trigger = acc.querySelector('.au-acc__trigger');
    var panel = acc.querySelector('.au-acc__panel');
    if (!trigger || !panel) return;
    acc.classList.toggle('is-open', open);
    trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) panel.removeAttribute('hidden'); else panel.setAttribute('hidden', '');
  }
  window.auSetAccordion = setAccordion;

  /* ---- Generic HTMX modal host (#admin-modal-content) lifecycle & coordination (R02) ---- */
  function focusOverlayModal(host) {
    if (!host || !host.classList.contains('open')) return;
    if (getTopmostModal() !== host) return;
    var modal = document.getElementById('admin-modal-content') || host;
    var items = visibleFocusables(modal);
    if (items.length) {
      items[0].focus({ preventScroll: true });
    } else {
      if (!modal.hasAttribute('tabindex')) modal.setAttribute('tabindex', '-1');
      modal.focus({ preventScroll: true });
    }
  }

  function initGenericModalHost() {
    overlayHost = getGenericOverlayHost();
    if (!overlayHost) return;
    var wasOpen = overlayHost.classList.contains('open');
    if (wasOpen) setBackgroundInertForGenericModal(true);

    var observer = new MutationObserver(function () {
      var isOpen = overlayHost.classList.contains('open');
      if (isOpen && !wasOpen) {
        if (!overlayOpener) {
          overlayOpener = document.activeElement;
          overlayOpenerHint = captureOpenerHint(overlayOpener);
        }
        setBackgroundInertForGenericModal(true);
        window.setTimeout(function () { focusOverlayModal(overlayHost); }, 30);
      } else if (!isOpen && wasOpen) {
        setBackgroundInertForGenericModal(false);
        var opener = overlayOpener;
        var hint = overlayOpenerHint;
        overlayOpener = null;
        overlayOpenerHint = null;
        // Only restore focus if no higher modal (e.g., Ctrl+K or native dialog) took over.
        if (!getTopmostModal()) {
          window.setTimeout(function () {
            if (!getTopmostModal()) restoreFocus(opener, hint);
          }, 0);
        }
      }
      wasOpen = isOpen;
    });
    observer.observe(overlayHost, { attributes: true, attributeFilter: ['class'] });

    window.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      if (!overlayHost || !overlayHost.classList.contains('open')) return;
      var top = getTopmostModal();
      if (top && top !== overlayHost) {
        overlayHost.dataset.auEscBlocked = '1';
        window.setTimeout(function () {
          if (overlayHost) delete overlayHost.dataset.auEscBlocked;
        }, 0);
      }
    }, true);

    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab') return;
      if (!overlayHost || !overlayHost.classList.contains('open')) return;
      if (getTopmostModal() !== overlayHost) return;
      var modal = document.getElementById('admin-modal-content') || overlayHost;
      trapTab(e, modal);
    });

    document.body.addEventListener('htmx:afterSwap', function (e) {
      if (!overlayHost) return;
      if (e.target && e.target.id === 'admin-modal-content' && overlayHost.classList.contains('open')) {
        focusOverlayModal(overlayHost);
      }
    });
  }

  document.addEventListener('click', function (e) {
    var t = e.target;
    /* Capture exact opener before Alpine/HTMX opens #admin-modal-content */
    var modalTrigger = t.closest && t.closest('[hx-target="#admin-modal-content"]');
    if (modalTrigger && (!overlayHost || !overlayHost.contains(modalTrigger))) {
      overlayOpener = modalTrigger;
      overlayOpenerHint = captureOpenerHint(modalTrigger);
    }

    var accTrigger = t.closest && t.closest('.au-acc__trigger');
    if (accTrigger) {
      var acc = accTrigger.closest('.au-acc');
      if (acc) setAccordion(acc, accTrigger.getAttribute('aria-expanded') !== 'true');
      return;
    }
    var opener = t.closest && t.closest('[data-au-open]');
    if (opener) { e.preventDefault(); openDialog(document.querySelector(opener.getAttribute('data-au-open')), opener); return; }
    var closer = t.closest && t.closest('[data-au-close]');
    if (closer) { e.preventDefault(); closeDialog(closer.closest('dialog')); return; }
    if (t.tagName === 'DIALOG' && t.classList.contains('au-modal') && !t.hasAttribute('data-management-modal')) {
      var r = t.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) closeDialog(t);
      return;
    }
    var guarded = t.closest && t.closest('button[data-au-confirm], a[data-au-confirm], input[data-au-confirm]');
    if (guarded && guarded.dataset.auConfirmed !== '1') {
      e.preventDefault();
      askConfirm(guarded.getAttribute('data-au-confirm'), function () {
        guarded.dataset.auConfirmed = '1';
        guarded.click();
        delete guarded.dataset.auConfirmed;
      }, guarded);
      return;
    }
    /* Close open row-action <details class="products-more"> on outside click */
    if (!t.closest || !t.closest('details.products-more')) {
      document.querySelectorAll('details.products-more[open]').forEach(function (d) { d.removeAttribute('open'); });
    }
  }, true);

  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (form && form.matches && form.matches('form[data-au-confirm]') && form.dataset.auConfirmed !== '1') {
      e.preventDefault();
      askConfirm(form.getAttribute('data-au-confirm'), function () {
        form.dataset.auConfirmed = '1';
        if (form.requestSubmit) form.requestSubmit(); else form.submit();
      }, document.activeElement);
    }
  }, true);

  // settings search: filters the server-rendered, permission-filtered list of real destinations (no data of its own)
  function normalize(t) { return (t || '').toString().toLowerCase().replace(/\u200c/g, ' ').replace(/ي/g, 'ی').replace(/ك/g, 'ک').trim(); }
  document.addEventListener('input', function (e) {
    var input = e.target;
    if (!input.matches || !input.matches('[data-au-search-input]')) return;
    var box = input.closest('[data-au-search]');
    var list = box.querySelector('[data-au-search-results]');
    var q = normalize(input.value);
    var shown = 0;
    box.querySelectorAll('[data-au-search-item]').forEach(function (li) {
      var hit = q && normalize(li.getAttribute('data-keywords')).indexOf(q) !== -1;
      li.hidden = !hit; if (hit) shown++;
    });
    box.querySelector('[data-au-search-empty]').hidden = !(q && shown === 0);
    list.hidden = !q;
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      if (getTopmostModal()) return;
      document.querySelectorAll('[data-au-search-results]').forEach(function (l) { l.hidden = true; });
      document.querySelectorAll('details.products-more[open]').forEach(function (d) {
        d.removeAttribute('open');
        var sum = d.querySelector('summary');
        if (sum) restoreFocus(sum, null);
      });
    }
  });

  document.addEventListener('change', function (e) {
    var sw = e.target;
    if (sw && sw.matches && sw.matches('.au-switch input[data-au-autosubmit]') && sw.form) {
      if (sw.form.requestSubmit) sw.form.requestSubmit(); else sw.form.submit();
    }
  });

  /* Presentation-only busy indicator sync for HTMX buttons */
  document.addEventListener('htmx:beforeRequest', function (e) {
    var el = e.detail && e.detail.elt;
    if (el && el.matches && el.matches('.btn, .au-btn')) el.setAttribute('aria-busy', 'true');
  });
  document.addEventListener('htmx:afterRequest', function (e) {
    var el = e.detail && e.detail.elt;
    if (el && el.matches && el.matches('.btn, .au-btn')) el.removeAttribute('aria-busy');
  });

  window.RastiAdminUI = Object.freeze({
    getTopmostModal: getTopmostModal,
    getGenericOverlayHost: getGenericOverlayHost,
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initGenericModalHost, { once: true });
  } else {
    initGenericModalHost();
  }
})();
