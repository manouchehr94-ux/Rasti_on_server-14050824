window.RastiSiR4 = {
  selected: null,
  revision: Number(document.querySelector('[data-r4-shell]')?.dataset.editRevision || 0),
  inspectorOpen: false,
  saveState: 'saved',
  conflict: false,
  queue: null,
  resourcePicker: null,
};

(function () {
  var R4 = window.RastiSiR4;
  var shell = document.querySelector('[data-r4-shell]');
  var inspector = document.getElementById('r4Inspector');
  var previewFrame = document.getElementById('r4PreviewFrame');
  var saveStateEl = document.getElementById('r4SaveState');
  var sidebarToggle = document.getElementById('r4SidebarToggle');
  var structurePanel = document.getElementById('r4Structure');
  // R4 Task 10 — the shared Resource Picker overlay root is created here
  // (never added to editor.html's own markup, which Task 10 leaves
  // untouched) so it always exists as a direct child of the R4 shell.
  var pickerRoot = document.getElementById('r4ResourcePicker');
  if (!pickerRoot && shell) {
    pickerRoot = document.createElement('div');
    pickerRoot.id = 'r4ResourcePicker';
    pickerRoot.hidden = true;
    shell.appendChild(pickerRoot);
  }
  var pickerSearchTimer = null;
  // R4 Task 11 — Global Design + Undo/Redo + Publish topbar controls.
  var globalDesignToggle = document.getElementById('r4GlobalDesignToggle');
  var globalDesignPanel = document.getElementById('r4GlobalDesign');
  // Phase 5 Task 4C — device preview switcher + the canvas the SAME
  // #r4PreviewFrame iframe is scaled within. UI-only state, never persisted.
  var deviceSwitcher = document.querySelector('[data-r4-device-switcher]');
  var previewCanvas = document.querySelector('.r4-preview-canvas');
  var undoButton = document.getElementById('r4InheritedUndoButton') || document.getElementById('r4UndoButton');
  var redoButton = document.getElementById('r4InheritedRedoButton') || document.getElementById('r4RedoButton');
  var publishButton = document.getElementById('r4PublishButton');

  // ---- Admin sidebar: R4-page-only, defaults to collapsed on every fresh
  // load (nothing persisted between page loads) — driven purely by a data
  // attribute on the R4 shell root that r4_editor.css's :has() selectors
  // key off of.
  if (sidebarToggle && shell) {
    sidebarToggle.addEventListener('click', function () {
      var r4SidebarExpanded = shell.dataset.r4SidebarExpanded === 'true';
      r4SidebarExpanded = !r4SidebarExpanded;
      shell.dataset.r4SidebarExpanded = r4SidebarExpanded ? 'true' : 'false';
      sidebarToggle.setAttribute('aria-expanded', r4SidebarExpanded ? 'true' : 'false');
    });
  }

  var SAVE_STATE_LABELS = {
    saved: 'پیش‌نویس ذخیره شد',
    saving: 'در حال ذخیره…',
    error: 'ذخیره ناموفق',
    conflict: 'تعارض نسخه',
  };

  // Design Studio — R4 announces its own state changes as DOM events on the
  // shell so the UI-only presentation layer (r4_studio.js) can follow them
  // without ever owning or duplicating business state.
  R4.emit = function (name, detail) {
    if (!shell) return;
    shell.dispatchEvent(new CustomEvent(name, { detail: detail || {} }));
  };

  // Lifecycle confirmations (reset page/storefront, discard) go through ONE
  // hook the presentation layer may replace with the workspace dialog; the
  // default stays the browser confirm so R4 works without the Studio layer.
  R4.confirm = function (message) {
    return Promise.resolve(window.confirm(message));
  };

  function setSaveState(state) {
    R4.saveState = state;
    if (saveStateEl) saveStateEl.textContent = SAVE_STATE_LABELS[state] || '';
    R4.emit('r4:savestate', { state: state });
  }

  function showConflictBanner() {
    if (!shell || document.getElementById('r4ConflictBanner')) return;
    var banner = document.createElement('div');
    banner.id = 'r4ConflictBanner';
    banner.setAttribute('role', 'alert');
    banner.textContent = SAVE_STATE_LABELS.conflict + ' — ';
    var reloadButton = document.createElement('button');
    reloadButton.type = 'button';
    reloadButton.textContent = 'بارگذاری دوباره';
    reloadButton.addEventListener('click', function () {
      window.location.reload();
    });
    banner.appendChild(reloadButton);
    shell.prepend(banner);
  }

  // Mutation types whose result is visible in the Preview and that have no dedicated read-side refresh of their own.
  var PREVIEW_REFRESH_MUTATIONS = {
    'section.update_settings': true,
    'container.update_settings': true,
    'section.reset_setting_to_baseline': true,
  };

  // Partial refresh: these mutation types return the canonical server-rendered fragment of the affected section /
  // container (``fragment: true`` in the request); the Studio swaps ONLY that region inside the Preview iframe. The
  // server renderer stays the single authority — no storefront rendering lives in JavaScript. Anything that cannot be
  // applied faithfully falls back to the atomic full-frame refresh below.
  var FRAGMENT_MUTATIONS = { 'section.update_settings': 'section_id', 'container.update_settings': 'container_id' };
  R4.metrics = [];

  function canPartialRefresh() {
    if (!previewFrame || !previewFrame.contentWindow || previewRefresh.busy) return false;
    var state = previewFrame.getAttribute('data-rastisi-state');
    var src = previewFrame.getAttribute('src') || '';
    return (!state || state === 'draft') && src.indexOf('design_lab=') === -1 && src.indexOf('preview_template=') === -1;
  }

  // Replace one section/container inside a Preview document with its canonical HTML, re-initialising Alpine on the
  // swapped subtree (the old subtree is destroyed first so timers/observers of a replaced carousel never leak).
  function swapFragmentIn(frame, fragment) {
    var doc = frame.contentDocument;
    var win = frame.contentWindow;
    if (!doc || !win) return false;
    var selector = fragment.kind === 'container'
      ? '.rcontainer[data-container-id="' + fragment.id + '"]'
      : '.rsec[data-section-id="' + fragment.id + '"]';
    var current = doc.querySelector(selector);
    if (!current) return false;
    // V5 Groups: a Group that carries a title / look is rendered inside its own frame (.rgroup) — the fragment is that whole frame, so it
    // replaces the frame, never just the row inside it (which would nest a second frame inside the first one on every edit)
    if (fragment.kind === 'container' && current.parentElement && current.parentElement.classList.contains('rgroup')
        && current.parentElement.getAttribute('data-group-id') === String(fragment.id)) current = current.parentElement;
    var holder = doc.createElement('template');
    holder.innerHTML = fragment.html;
    var next = holder.content.firstElementChild;
    if (!next) return false;
    var alpine = win.Alpine;
    if (alpine && alpine.destroyTree) alpine.destroyTree(current);
    current.replaceWith(next);
    if (alpine && alpine.initTree) alpine.initTree(next);
    return true;
  }

  function applyPreviewFragment(fragment) {
    try {
      if (!fragment || !fragment.html || !canPartialRefresh()) return false;
      if (/<script[\s>]/i.test(fragment.html)) return false; // scripts do not run when inserted: use the full refresh
      if (!swapFragmentIn(previewFrame, fragment)) return false;
      try { syncPreviewSelection(); } catch (err) { /* selection sync is best effort */ }
      mirrorFragmentToLive(fragment);
      return true;
    } catch (err) {
      return false;
    }
  }

  // ---- Settings-workspace live view of the SAME section ---------------------------------------------------------
  // Not a second renderer: a second frame of the very same server-rendered draft page, isolated (CSS, in that frame
  // only) to the open section, scaled to fit, and swapped with the exact fragment the main Preview just received. A full
  // refresh of the main Preview reloads it too. The main Preview behind the overlay is never touched by any of this.
  var live = { frame: null, sizer: null, stage: null, aside: null, sectionId: null, ro: null, timers: [] };
  var LIVE_MIN_WIDTH = 1101; // below this the workspace is full-screen and has no room for a second column

  function liveRoot() { return document.querySelector('[data-r4-ws-live]'); }

  function fitLive() {
    if (!live.frame || !live.stage) return;
    try {
      var doc = live.frame.contentDocument;
      if (!doc || !doc.body) return;
      var logicalWidth = parseInt(previewFrame && previewFrame.style.width, 10) || 1440;
      var avail = live.stage.clientWidth;
      if (!avail) return;
      var scale = Math.min(1, avail / logicalWidth);
      var mainEl = doc.querySelector('main');
      var contentHeight = Math.max(80, Math.ceil(mainEl ? mainEl.getBoundingClientRect().bottom + (doc.defaultView.scrollY || 0) : doc.documentElement.scrollHeight));
      live.frame.style.width = logicalWidth + 'px';
      live.frame.style.height = contentHeight + 'px';
      live.frame.style.transform = 'scale(' + scale + ')';
      live.sizer.style.height = Math.ceil(contentHeight * scale) + 'px';
    } catch (err) { /* same-origin frame still loading */ }
  }

  function focusLive() {
    try {
      var doc = live.frame.contentDocument;
      if (!doc || !doc.head || !doc.querySelector('.rsec[data-section-id="' + live.sectionId + '"]')) return;
      var style = doc.getElementById('r4-ws-focus');
      if (!style) { style = doc.createElement('style'); style.id = 'r4-ws-focus'; doc.head.appendChild(style); }
      style.textContent =
        'html,body{overflow:hidden!important}' +
        'body>:not(main):not(script):not(style):not(link){display:none!important}' +
        '.sfb-preview-sections>.rcontainer:not(:has(.rsec[data-section-id="' + live.sectionId + '"])){display:none!important}' +
        '.sfb-storefront-canvas{margin:0!important;padding-top:0!important}' +
        // a display-only copy: no edit chrome of any kind, never interactive; the open section is only subtly ringed
        '.sfb-rsec-toolbar,.sfb-rsec-drag-handle,.sfb-rcontainer-toolbar,.sfb-rcontainer-select,.sfb-rcontainer-remove,.sfb-cell-add-more,.sfb-empty-cell-add{display:none!important}' +
        'body{pointer-events:none!important}' +
        '.rsec[data-section-id="' + live.sectionId + '"]{outline:2px solid rgba(44,98,81,.34)!important;outline-offset:3px!important;border-radius:10px}';
      var loading = live.aside.querySelector('[data-r4-ws-live-loading]');
      if (loading) loading.hidden = true;
    } catch (err) { /* best effort: the live view is an aid, never a dependency */ }
    fitLive();
    live.timers.push(setTimeout(fitLive, 450), setTimeout(fitLive, 1600));
  }

  function closeLive() {
    live.timers.forEach(clearTimeout);
    live.timers = [];
    if (live.ro) { live.ro.disconnect(); live.ro = null; }
    if (live.frame) { try { live.frame.removeAttribute('src'); live.frame.src = 'about:blank'; } catch (err) { /* ignore */ } }
    if (live.aside) live.aside.hidden = true;
    live = { frame: null, sizer: null, stage: null, aside: null, sectionId: null, ro: null, timers: [] };
  }

  function openLive(sectionId) {
    var aside = liveRoot();
    if (!aside || !previewFrame) return;
    if (live.frame && live.sectionId === sectionId) { live.aside.hidden = false; return; } // Inspector re-render: keep the frame
    closeLive();
    var draft = previewFrame.getAttribute('data-rastisi-state');
    if ((draft && draft !== 'draft') || !window.matchMedia('(min-width:' + LIVE_MIN_WIDTH + 'px)').matches) return;
    var src = previewFrame.getAttribute('data-rs-draft-src') || previewFrame.getAttribute('src');
    var stage = aside.querySelector('[data-r4-ws-live-stage]');
    var sizer = aside.querySelector('[data-r4-ws-live-sizer]');
    var frame = aside.querySelector('[data-r4-ws-live-frame]');
    if (!src || !stage || !sizer || !frame) return;
    var loading = aside.querySelector('[data-r4-ws-live-loading]');
    if (loading) loading.hidden = false;
    sizer.style.height = '';
    frame.style.transform = '';
    frame.onload = function () { if (live.frame === frame && frame.getAttribute('src') && frame.getAttribute('src') !== 'about:blank') focusLive(); };
    aside.hidden = false;
    live = { frame: frame, sizer: sizer, stage: stage, aside: aside, sectionId: sectionId, ro: null, timers: [] };
    if (window.ResizeObserver) { live.ro = new ResizeObserver(fitLive); live.ro.observe(stage); }
    // The same canonical draft preview page the main Preview shows. Started a beat after the Inspector fetch/hydration
    // so the second page render never competes with the controls becoming interactive.
    live.timers.push(setTimeout(function () { if (live.frame === frame) frame.setAttribute('src', src); }, 300));
  }

  function mirrorFragmentToLive(fragment) {
    if (!live.frame) return;
    try {
      if (swapFragmentIn(live.frame, fragment)) { fitLive(); live.timers.push(setTimeout(fitLive, 350)); }
      else if (live.frame.contentWindow) live.frame.contentWindow.location.reload();
    } catch (err) { /* ignore */ }
  }

  function reloadLive() {
    if (!live.frame || !live.frame.contentWindow) return;
    try { live.frame.contentWindow.location.reload(); } catch (err) { /* ignore */ }
  }
  R4.liveFrame = function () { return live.frame; };

  // ---- Task 5's single mutate endpoint: one serialized queue, one sender.
  R4.sendMutation = function (mutation) {
    var resourceKey = shell && shell.dataset.r4ResourceKey;
    if (resourceKey && mutation.page_type && !mutation.resource_key) {
      mutation = Object.assign({}, mutation, { resource_key: resourceKey });
    }
    if (R4.conflict) return Promise.resolve();
    setSaveState('saving');
    var url = new URL('mutate/', window.location.href);
    var wantFragment = !!FRAGMENT_MUTATIONS[mutation.type] && canPartialRefresh();
    var startedAt = performance.now();
    return fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCookie('csrftoken'),
      },
      body: JSON.stringify({ base_revision: R4.revision, mutation: mutation, fragment: wantFragment }),
    })
      .then(function (response) {
        return response.json().then(function (body) {
          return { status: response.status, body: body };
        });
      })
      .then(function (result) {
        if (result.status === 200 && result.body && result.body.ok) {
          R4.revision = result.body.new_revision;
          if (shell) shell.dataset.editRevision = String(R4.revision);
          setSaveState('saved');
          // Every accepted Inspector write is shown in the Preview straight away: first as a canonical fragment swap
          // of just the affected region; otherwise the atomic twin-iframe refresh (no blank/half-built document).
          var path = 'none';
          if (PREVIEW_REFRESH_MUTATIONS[mutation.type]) {
            if (wantFragment && applyPreviewFragment(result.body.fragment)) {
              path = 'fragment';
            } else {
              reloadPreviewFrame();
              path = 'full';
            }
          }
          R4.metrics.push({ type: mutation.type, path: path, roundTripMs: Math.round(performance.now() - startedAt) });
          if (R4.metrics.length > 200) R4.metrics.shift();
          return result.body;
        }
        if (result.status === 409) {
          // Explicit conflict state — stop the automatic queue for good;
          // never silently replay the stale mutation, never auto-reload.
          R4.conflict = true;
          setSaveState('conflict');
          showConflictBanner();
          return result.body;
        }
        // Controlled non-409 rejection — surfaced, revision untouched,
        // never treated as success, never silently retried. A refusal that
        // names its cause gets the precise Persian reason, not the generic one.
        if (result.status === 400 && result.body && result.body.code && result.body.message) {
          reportKnownRefusal(result.body);
          lastSent = {};
          return result.body;
        }
        setSaveState('error');
        lastSent = {};
        return result.body;
      })
      .catch(function () {
        setSaveState('error');
        lastSent = {};
      });
  };

  // ---- Coalescing. Section/container settings writes for the same target merge into ONE mutation whose patch holds
  // the LATEST value of every key; continuous controls (colour drag, range, typing) pass ``debounce`` so a burst of
  // input events becomes a single persisted write + a single canonical server render. A key whose value was already
  // sent is not sent again. Anything else flushes pending edits first, so the order of writes is preserved.
  var COALESCE_DELAY_MS = 110;
  var pendingMutations = {};
  var lastSent = {};

  R4.pendingWrites = 0;

  function enqueueNow(mutation) {
    R4.pendingWrites += 1;
    R4.queue = (R4.queue || Promise.resolve()).then(function () {
      return R4.sendMutation(mutation);
    }).then(function (result) {
      R4.pendingWrites -= 1;
      return result;
    }, function (err) {
      R4.pendingWrites -= 1;
      throw err;
    });
    return R4.queue;
  }

  function flushPendingSlot(slotKey) {
    var slot = pendingMutations[slotKey];
    if (!slot) return Promise.resolve();
    delete pendingMutations[slotKey];
    clearTimeout(slot.timer);
    var patch = slot.mutation.patch;
    Object.keys(patch).forEach(function (key) {
      if (lastSent[slotKey + '|' + key] === JSON.stringify(patch[key])) delete patch[key];
    });
    if (!Object.keys(patch).length) {
      slot.waiters.forEach(function (resolve) { resolve({ ok: true, skipped: true }); });
      return Promise.resolve();
    }
    Object.keys(patch).forEach(function (key) { lastSent[slotKey + '|' + key] = JSON.stringify(patch[key]); });
    var sent = enqueueNow(slot.mutation);
    sent.then(function (result) { slot.waiters.forEach(function (resolve) { resolve(result); }); });
    return sent;
  }

  var compositionButton = shell && shell.querySelector('[data-r4-composition-action]');
  if (compositionButton) {
    compositionButton.addEventListener('click', function () {
      var action = compositionButton.dataset.r4CompositionAction;
      R4.enqueueMutation({
        type: 'page.composition.' + action,
        page_type: shell.dataset.r4PageType,
        resource_key: shell.dataset.r4ResourceKey
      }).then(function (result) {
        if (result && result.ok) window.location.reload();
      });
    });
  }

  R4.flushPending = function () {
    return Promise.all(Object.keys(pendingMutations).map(flushPendingSlot));
  };

  R4.enqueueMutation = function (mutation, options) {
    if (R4.conflict) return Promise.resolve();
    var idKey = FRAGMENT_MUTATIONS[mutation.type];
    if (!idKey || !mutation.patch) {
      R4.flushPending();
      lastSent = {};
      return enqueueNow(mutation);
    }
    var slotKey = mutation.type + ':' + mutation[idKey];
    var slot = pendingMutations[slotKey];
    if (!slot) {
      var base = { type: mutation.type };
      base[idKey] = mutation[idKey];
      base.patch = {};
      slot = pendingMutations[slotKey] = { mutation: base, waiters: [], timer: null };
    }
    Object.keys(mutation.patch).forEach(function (key) { slot.mutation.patch[key] = mutation.patch[key]; });
    var promise = new Promise(function (resolve) { slot.waiters.push(resolve); });
    clearTimeout(slot.timer);
    if ((options && options.debounce) || R4.inputPhase) {
      slot.timer = setTimeout(function () { flushPendingSlot(slotKey); }, COALESCE_DELAY_MS);
    } else {
      flushPendingSlot(slotKey);
    }
    return promise;
  };

  // ---- Atomic preview refresh. A mutation used to call iframe.contentWindow.location.reload(), which tears
  // the visible document down and shows the half-parsed new one (sections streaming in, height growing from
  // ~5.6k to ~8.6k px) — the "jump". The refresh now builds the next canonical preview in a hidden twin
  // iframe, waits until it is complete (load + fonts + images near the viewport), restores the scroll position
  // by STABLE SECTION ID + the section's own viewport offset (never an absolute pixel position, because section
  // geometry may have changed), and only then swaps it in. The visible iframe is never blank or half-built.
  var previewRefresh = { busy: false, again: false, promise: null };
  var PREVIEW_READY_TIMEOUT_MS = 2500;
  var PREVIEW_HARD_TIMEOUT_MS = 20000;

  function capturePreviewAnchor(win) {
    try {
      var doc = win.document;
      var scrollY = win.scrollY || 0;
      if (!scrollY) return null;
      var sections = doc.querySelectorAll('[data-section-id]');
      for (var i = 0; i < sections.length; i += 1) {
        var rect = sections[i].getBoundingClientRect();
        if (rect.bottom > 1) {
          return { id: sections[i].getAttribute('data-section-id'), top: rect.top, scrollY: scrollY };
        }
      }
      return { id: null, top: 0, scrollY: scrollY };
    } catch (err) {
      return null;
    }
  }

  function restorePreviewAnchor(win, anchor) {
    if (!anchor) return;
    try {
      var el = anchor.id ? win.document.querySelector('[data-section-id="' + anchor.id + '"]') : null;
      if (el) {
        win.scrollTo(0, el.getBoundingClientRect().top + win.scrollY - anchor.top);
      } else {
        win.scrollTo(0, anchor.scrollY);
      }
    } catch (err) { /* cross-document access failed: leave the new document at the top */ }
  }

  // Resolves when fonts are ready and every image in (or within one screen of) the restored viewport has
  // loaded or failed. Far-away lazy images are deliberately not awaited (they would never complete before
  // being scrolled to). Bounded by PREVIEW_READY_TIMEOUT_MS so a slow asset can never block the swap forever.
  function waitForPreviewReady(win, anchor) {
    return new Promise(function (resolve) {
      var finished = false;
      function done() { if (!finished) { finished = true; resolve(); } }
      setTimeout(done, PREVIEW_READY_TIMEOUT_MS);
      try {
        var doc = win.document;
        var fontsReady = doc.fonts && doc.fonts.ready ? doc.fonts.ready : Promise.resolve();
        fontsReady.then(function () {
          restorePreviewAnchor(win, anchor);
          win.requestAnimationFrame(function () {
            var viewport = win.innerHeight || 900;
            var tasks = [];
            Array.prototype.forEach.call(doc.images || [], function (img) {
              if (img.complete) return;
              var rect = img.getBoundingClientRect();
              if (!rect.width && !rect.height) return; // not laid out (e.g. inside a closed dialog)
              if (rect.bottom < -viewport || rect.top > viewport * 2) return;
              tasks.push(new Promise(function (ok) {
                img.addEventListener('load', ok, { once: true });
                img.addEventListener('error', ok, { once: true });
              }));
            });
            Promise.all(tasks).then(done, done);
          });
        }, done);
      } catch (err) { done(); }
    });
  }

  function runPreviewRefresh(nextSrc) {
    var old = previewFrame;
    var anchor = capturePreviewAnchor(old.contentWindow);
    var twin = old.cloneNode(false);
    twin.removeAttribute('id');
    twin.setAttribute('aria-hidden', 'true');
    twin.setAttribute('tabindex', '-1');
    // opacity (not visibility:hidden): a transparent frame is still "rendered", so its lazy images load.
    twin.style.opacity = '0';
    twin.style.pointerEvents = 'none';
    if (nextSrc) twin.setAttribute('src', nextSrc);
    return new Promise(function (resolve) {
      var settled = false;
      function abandon() {
        if (settled) return;
        settled = true;
        if (twin.parentNode) twin.parentNode.removeChild(twin);
        resolve(false);
      }
      var hardTimer = setTimeout(abandon, PREVIEW_HARD_TIMEOUT_MS);
      twin.addEventListener('load', function () {
        if (settled) return;
        waitForPreviewReady(twin.contentWindow, anchor).then(function () {
          if (settled) return;
          settled = true;
          clearTimeout(hardTimer);
          restorePreviewAnchor(twin.contentWindow, anchor);
          twin.style.opacity = '';
          twin.style.pointerEvents = '';
          twin.removeAttribute('aria-hidden');
          twin.removeAttribute('tabindex');
          twin.id = old.id;
          old.removeAttribute('id');
          previewFrame = twin;
          if (old.parentNode) old.parentNode.removeChild(old);
          try { syncPreviewSelection(); } catch (err) { /* selection sync is best effort */ }
          reloadLive();
          resolve(true);
        });
      }, { once: true });
      old.parentNode.insertBefore(twin, old.nextSibling);
    });
  }

  // The ONE preview-refresh entry point. Calls made while a refresh is running coalesce into exactly one
  // follow-up refresh, so a burst of mutations never stacks twin iframes.
  function reloadPreviewFrame(nextSrc) {
    if (!previewFrame || !previewFrame.contentWindow || !previewFrame.parentNode) return Promise.resolve(false);
    if (previewRefresh.busy) {
      previewRefresh.again = true;
      return previewRefresh.promise;
    }
    previewRefresh.busy = true;
    previewRefresh.promise = runPreviewRefresh(nextSrc).then(function (ok) {
      previewRefresh.busy = false;
      if (previewRefresh.again) {
        previewRefresh.again = false;
        return reloadPreviewFrame();
      }
      return ok;
    });
    return previewRefresh.promise;
  }
  R4.reloadPreview = reloadPreviewFrame;
  // read-only: true while a twin-frame refresh is running or queued (the Studio's layout layer and the browser tests wait for it to go quiet)
  R4.previewRefreshBusy = function () { return Boolean(previewRefresh.busy || previewRefresh.again); };

  // ---- R4 Task 8 — structural mutations (add/remove/duplicate/move) go
  // through the SAME single queue/endpoint as every other mutation; this
  // wrapper only adds the read-side refresh a successful structural change
  // needs (existing Preview iframe reload + Structure panel re-fetch), per
  // instruction Section 31. No new write endpoint, no fake client DOM
  // renderer, no second renderer.
  function refreshStructureAndPreview(options) {
    // ``skipPreview``: the write already refreshed the Preview itself (fragment swap or full refresh in sendMutation).
    if (!(options && options.skipPreview)) reloadPreviewFrame();
    if (!structurePanel) return Promise.resolve();
    return fetch(window.location.href, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) { return response.text(); })
      .then(function (html) {
        var freshDoc = new DOMParser().parseFromString(html, 'text/html');
        var freshStructure = freshDoc.getElementById('r4Structure');
        // never swap in an empty / error shell: the structure list must stay available for the drawer
        if (freshStructure && freshStructure.querySelector('[data-rs-structure-scroll]')) structurePanel.innerHTML = freshStructure.innerHTML;
        R4.emit('r4:structure-refreshed');
      })
      .catch(function () {
        // The mutation itself already succeeded and the server-authoritative
        // revision already advanced — a failed read-side refresh just means
        // the merchant sees the stale list until their next action.
      });
  }

  // Re-read the structure list (the drawer's content) without any write: used by the Studio/QA to prove the list survives a refresh.
  R4.refreshStructure = function () { return refreshStructureAndPreview({ skipPreview: true }); };

  R4.enqueueStructuralMutation = function (mutation) {
    return R4.enqueueMutation(mutation).then(function (result) {
      if (result && result.ok) {
        if (mutation.type === 'section.remove' && R4.selected === mutation.section_id) {
          closeInspector();
        }
        // Awaited: callers (and this session's own QA) must be able to
        // trust that once this promise resolves, the Structure panel/
        // Preview iframe reflect the just-applied mutation — not just that
        // the server accepted it.
        return refreshStructureAndPreview({ skipPreview: !!PREVIEW_REFRESH_MUTATIONS[mutation.type] }).then(function () {
          return result;
        });
      }
      return result;
    });
  };

  // One section-level structural command entry point (Studio inspector
  // actions + the preview toolbar bridge). Each command maps to exactly one
  // existing canonical mutation type through the SAME structural queue.
  var SECTION_COMMAND_TYPES = {
    up: 'section.move',
    down: 'section.move',
    duplicate: 'section.duplicate',
    remove: 'section.remove',
    toggle_active: 'section.toggle_active',
    toggle_locked: 'section.toggle_locked',
    reset_to_baseline: 'section.reset_to_baseline',
    move_to_cell: 'section.move_to_cell',
  };
  R4.sectionCommand = function (sectionId, command, extra) {
    var type = SECTION_COMMAND_TYPES[command];
    if (!type || !sectionId) return Promise.resolve();
    var mutation = { type: type, section_id: Number(sectionId) };
    if (command === 'up' || command === 'down') mutation.direction = command;
    if (command === 'move_to_cell') mutation.cell_id = Number(extra && extra.cellId);
    return R4.enqueueStructuralMutation(mutation);
  };
  R4.addSection = function (sectionKey, cellId) {
    if (!sectionKey) return Promise.resolve();
    if (cellId) {
      return R4.enqueueStructuralMutation({ type: 'cell.add_section', section_key: sectionKey, cell_id: Number(cellId) });
    }
    return R4.enqueueStructuralMutation({
      type: 'section.add',
      section_key: sectionKey,
      page_type: shell ? shell.dataset.r4PageType : 'home',
    });
  };

  // FOLLOWUP-12 — guided "two-column row": the owner picks a 2-cell layout and one
  // section per column; this only CHAINS the three existing canonical mutations
  // (section.add -> container.change_layout -> cell.add_section) through the same
  // structural queue. No new mutation type, no second sender, no publish.
  function allStructureIds(selector, attr) {
    var out = [];
    if (!structurePanel) return out;
    structurePanel.querySelectorAll(selector).forEach(function (node) { out.push(Number(node.getAttribute(attr))); });
    return out;
  }
  R4.addTwoColumnRow = function (layoutKey, firstKey, secondKey) {
    if (!layoutKey || !firstKey) return Promise.resolve({ ok: false, error: 'missing_choice' });
    var fail = function (result) { return result || { ok: false }; };
    return R4.enqueueStructuralMutation({
      type: 'section.add',
      section_key: firstKey,
      page_type: shell ? shell.dataset.r4PageType : 'home',
    }).then(function (added) {
      if (!added || !added.ok) return fail(added);
      var containerIds = allStructureIds('[data-r4-structure-container-id]', 'data-r4-structure-container-id');
      var containerId = containerIds[containerIds.length - 1];
      var emptyBefore = allStructureIds('[data-r4-structure-empty-cell]', 'data-r4-structure-cell-id');
      if (!containerId) return { ok: false, error: 'container_not_found', partial: true };
      return R4.enqueueStructuralMutation({ type: 'container.change_layout', container_id: containerId, layout_key: layoutKey }).then(function (changed) {
        if (!changed || !changed.ok) { changed = fail(changed); changed.partial = true; return changed; }
        if (!secondKey) return changed;
        var emptyAfter = allStructureIds('[data-r4-structure-empty-cell]', 'data-r4-structure-cell-id');
        var fresh = emptyAfter.filter(function (id) { return emptyBefore.indexOf(id) === -1; });
        if (!fresh.length) return { ok: false, error: 'cell_not_found', partial: true };
        return R4.enqueueStructuralMutation({ type: 'cell.add_section', section_key: secondKey, cell_id: fresh[0] }).then(function (filled) {
          if (!filled || !filled.ok) { filled = fail(filled); filled.partial = true; }
          return filled;
        });
      });
    });
  };

  // ---- Inspector: schema-driven, two tabs, current-value hydration.
  // The primary workspace tab (content | design | advanced) the owner last used: opening another section lands on the
  // same tab, so editing "design" across several sections does not restart at "content" every time.
  var lastWorkspaceTab = 'content';

  function activateTab(name) {
    if (!inspector) return;
    if (!inspector.querySelector('[data-r4-tab="' + name + '"]')) name = 'content';
    lastWorkspaceTab = name;
    inspector.querySelectorAll('[data-r4-tab]').forEach(function (tabButton) {
      var isActive = tabButton.getAttribute('data-r4-tab') === name;
      tabButton.setAttribute('aria-selected', isActive ? 'true' : 'false');
    });
    inspector.querySelectorAll('[data-r4-tab-panel]').forEach(function (panel) {
      var isActive = panel.getAttribute('data-r4-tab-panel') === name;
      if (isActive) panel.removeAttribute('hidden');
      else panel.setAttribute('hidden', '');
    });
  }

  // R4-10 — the Design tab's sub-sections (پس‌زمینه / رنگ‌ها و دکمه‌ها / کارت‌ها و جلوه‌ها / چیدمان و فاصله‌ها / تصاویر و
  // نمایش در دستگاه‌ها). Pure display state: hidden panels keep every control (and its value) in the DOM, so switching
  // sub-sections can never lose an edit, and the mutation patches are built from ALL controls exactly as before.
  var lastDesignSub = '';
  var subSearching = false;

  function subnav() { return inspector ? inspector.querySelector('[data-r4-subnav]') : null; }

  function activateSub(name, remember) {
    var nav = subnav();
    if (!nav) return;
    var buttons = Array.prototype.slice.call(nav.querySelectorAll('[data-r4-sub]'));
    var target = buttons.filter(function (b) { return b.getAttribute('data-r4-sub') === name && !b.hidden; })[0]
      || buttons.filter(function (b) { return !b.hidden; })[0];
    if (!target) return;
    name = target.getAttribute('data-r4-sub');
    if (remember) lastDesignSub = name;
    buttons.forEach(function (b) {
      var active = b === target;
      b.setAttribute('aria-selected', active ? 'true' : 'false');
      b.tabIndex = active ? 0 : -1;
    });
    inspector.querySelectorAll('[data-r4-sub-panel]').forEach(function (panel) {
      // while the merchant is searching, every panel that has a hit stays on screen (the sub bar is hidden then)
      panel.hidden = subSearching ? false : panel.getAttribute('data-r4-sub-panel') !== name;
    });
    if (target.scrollIntoView && remember) {
      try { target.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch (err) { /* older engines */ }
    }
  }

  // Which sub-sections have something to show right now (a card whose every control is dormant disappears, and so does a
  // sub-section left empty); the bar itself is only worth showing when there are at least two.
  function syncSubsections() {
    var nav = subnav();
    if (!nav) return;
    var visibleKeys = [];
    nav.querySelectorAll('[data-r4-sub]').forEach(function (button) {
      var panel = inspector.querySelector('[data-r4-sub-panel="' + button.getAttribute('data-r4-sub') + '"]');
      var any = false;
      if (panel) panel.querySelectorAll('[data-r4-ws-card]').forEach(function (card) { if (!card.hidden) any = true; });
      button.hidden = !any;
      if (any) visibleKeys.push(button.getAttribute('data-r4-sub'));
    });
    nav.hidden = subSearching || visibleKeys.length < 2;
    var current = nav.querySelector('[data-r4-sub][aria-selected="true"]');
    var currentKey = current && !current.hidden ? current.getAttribute('data-r4-sub') : '';
    var wanted = lastDesignSub && visibleKeys.indexOf(lastDesignSub) !== -1 ? lastDesignSub : (currentKey || visibleKeys[0] || '');
    activateSub(wanted, false);
  }

  R4.setSubsectionSearch = function (active) {
    subSearching = !!active;
    syncSubsections();
  };

  // ---- appearance_override: a compound field (one schema key, an object
  // value) — hydrated from BOTH the persisted/current value and the
  // inherited-global fallback (shown while disabled, per instruction
  // Section 14), never from a second ad-hoc allowlist.
  function hydrateAppearanceOverrideFields(values) {
    if (!inspector) return;
    var inheritedScript = document.getElementById('r4InspectorInheritedAppearance');
    var inherited = {};
    if (inheritedScript) {
      try {
        inherited = JSON.parse(inheritedScript.textContent) || {};
      } catch (err) {
        inherited = {};
      }
    }
    inspector.querySelectorAll('[data-r4-field-type="appearance_override"]').forEach(function (wrapper) {
      var key = wrapper.getAttribute('data-r4-field-key');
      var stored = Object.prototype.hasOwnProperty.call(values, key) ? values[key] : null;
      var typography = (stored && stored.typography) || {};
      var enabled = Boolean(typography.enabled);
      var fallback = inherited[key] || {};
      var font = typography.font != null ? typography.font : fallback.font;
      var typeScale = typography.type_scale != null ? typography.type_scale : fallback.type_scale;

      var enabledInput = wrapper.querySelector('[data-r4-appearance-enabled]');
      var fontSelect = wrapper.querySelector('[data-r4-appearance-font]');
      var scaleSelect = wrapper.querySelector('[data-r4-appearance-type-scale]');
      if (enabledInput) enabledInput.checked = enabled;
      if (fontSelect) {
        if (font != null) fontSelect.value = font;
        fontSelect.disabled = !enabled;
      }
      if (scaleSelect) {
        if (typeScale != null) scaleSelect.value = typeScale;
        scaleSelect.disabled = !enabled;
      }
    });
  }

  // Semantic colour control (palette role | custom hex | automatic) — shared by the Inspector and the
  // Global Design panel. "" = automatic, "token:<role>" = palette role, "#RRGGBB" = custom.
  function readSemanticColorControl(control) {
    var tokenSelect = control.querySelector('[data-r4-color-token]');
    var customInput = control.querySelector('[data-r4-color-custom]');
    var token = tokenSelect ? tokenSelect.value : '';
    if (customInput) customInput.hidden = token !== 'custom';
    if (token === 'custom') return customInput ? customInput.value.toUpperCase() : '';
    return token;
  }

  // The whole background widget as ONE compound value (mode / colour / palette / pattern / media / bleed / image look).
  function readBackgroundWidget(wrapper) {
    function el(name) { return wrapper.querySelector('[data-r4-background-' + name + ']'); }
    var mode = el('mode'), color = el('color'), palette = el('palette-role'), pattern = el('pattern'), media = el('media');
    var background = { mode: mode ? mode.value : 'theme' };
    if (color) background.color = color.value;
    if (palette) background.palette_role = palette.value;
    if (pattern) background.pattern_slug = pattern.value;
    background.media_asset_id = media && media.value ? Number(media.value) : null;
    if (el('bleed') && el('bleed').checked) background.bleed = true;
    if (el('image-fit')) background.image_fit = el('image-fit').value;
    if (el('position-x')) background.image_position_x = el('position-x').value;
    if (el('position-y')) background.image_position_y = el('position-y').value;
    var overlay = wrapper.querySelector('[data-r4-background-overlay-color] [data-r4-color-control]');
    if (overlay) background.overlay_color = readSemanticColorControl(overlay);
    if (el('overlay-opacity')) background.overlay_opacity = Number(el('overlay-opacity').value) || 0;
    return background;
  }

  // Box styling (radius / border / shadow) only makes sense when the section's fill is its own box, i.e. not an
  // edge-to-edge (bleed) background; mirrors the server-rendered ``hidden`` of ``data-r4-design-box`` rows.
  function applyDesignBoxVisibility(bleed) {
    if (!inspector) return;
    inspector.querySelectorAll('[data-r4-design-box]').forEach(function (row) { row.hidden = !!bleed; });
    inspector.querySelectorAll('[data-r4-design-group]').forEach(function (group) {
      var rows = group.querySelectorAll('[data-r4-design-prop]');
      var anyVisible = false;
      rows.forEach(function (row) { if (!row.hidden) anyVisible = true; });
      group.hidden = !anyVisible;
    });
    syncWorkspaceCards();
  }

  function applyBackgroundGroupVisibility(wrapper, mode) {
    wrapper.querySelectorAll('[data-r4-bg-modes]').forEach(function (group) {
      group.hidden = group.getAttribute('data-r4-bg-modes').split(' ').indexOf(mode) === -1;
    });
  }

  // Context-sensitive Inspector: ``data-r4-visible-when`` ({controlKey: [allowed values]}, AND across keys) is
  // re-evaluated live from the controls' CURRENT values, in document order; a hidden controlling field is dormant.
  // Mirrors settings_schema.compute_field_visibility (the server renders the initial ``hidden``).
  function fieldControlValue(row) {
    var control = row.querySelector('select[data-r4-field-key],input[data-r4-field-key],textarea[data-r4-field-key]');
    if (!control) return '';
    if (control.getAttribute('data-r4-field-type') === 'boolean') return control.checked ? 'true' : 'false';
    return String(control.value);
  }

  function applyFieldVisibility() {
    if (!inspector) return;
    var rows = {};
    inspector.querySelectorAll('[data-r4-field-row]').forEach(function (row) { rows[row.getAttribute('data-r4-field-key')] = row; });
    var effective = {};
    var done = {};
    function resolve(key, trail) {
      if (done[key]) return;
      var row = rows[key];
      if (!row || trail.indexOf(key) !== -1) { effective[key] = ''; return; }
      var parsed = {};
      var rule = row.getAttribute('data-r4-visible-when');
      if (rule) { try { parsed = JSON.parse(rule) || {}; } catch (err) { parsed = {}; } }
      Object.keys(parsed).forEach(function (controlKey) { resolve(controlKey, trail.concat([key])); });
      var visible = true;
      Object.keys(parsed).forEach(function (controlKey) {
        var current = Object.prototype.hasOwnProperty.call(effective, controlKey) ? effective[controlKey] : '';
        if (parsed[controlKey].indexOf(current) === -1) visible = false;
      });
      row.hidden = !visible;
      effective[key] = visible ? fieldControlValue(row) : '';
      done[key] = true;
    }
    Object.keys(rows).forEach(function (key) { resolve(key, []); });
    // design properties that only exist for certain display types (e.g. carousel item width)
    var displayRow = rows['display_mode'];
    var displayMode = displayRow ? fieldControlValue(displayRow) : '';
    inspector.querySelectorAll('[data-r4-design-modes]').forEach(function (row) {
      row.hidden = displayRow ? row.getAttribute('data-r4-design-modes').split(' ').indexOf(displayMode) === -1 : false;
    });
    syncWorkspaceCards();
  }

  // A workspace card whose every control is currently dormant (visible_when) is hidden, so the owner never sees an
  // empty titled box; a tab left with no card says so instead of showing a blank page. Cards that hold more than
  // schema rows (the inline media manager, section management) always stay.
  function syncWorkspaceCards() {
    if (!inspector) return;
    // the compound design block: a group with no visible property hides itself, and a design slice with no visible group is
    // a dormant row (e.g. the box properties while the background bleeds to the page edge)
    inspector.querySelectorAll('[data-r4-design-group]').forEach(function (group) {
      var anyProp = false;
      group.querySelectorAll('[data-r4-design-prop]').forEach(function (propRow) { if (!propRow.hidden) anyProp = true; });
      group.hidden = !anyProp;
    });
    inspector.querySelectorAll('[data-r4-ws-card]').forEach(function (card) {
      if (card.hasAttribute('data-r4-ws-manage') || card.querySelector('[data-r4-media-manager]')) return;
      var rows = card.querySelectorAll('[data-r4-field-row]');
      var anyVisible = false;
      rows.forEach(function (row) {
        if (row.hidden) return;
        if (row.getAttribute('data-r4-field-type') === 'design') {
          var anyGroup = false;
          row.querySelectorAll('[data-r4-design-group]').forEach(function (group) { if (!group.hidden) anyGroup = true; });
          if (!anyGroup) return;
        }
        anyVisible = true;
      });
      card.hidden = !anyVisible;
    });
    inspector.querySelectorAll('.r4-ws-cols').forEach(function (cols) {
      var shown = 0;
      cols.querySelectorAll('.r4-ws-col').forEach(function (col) {
        var any = false;
        col.querySelectorAll('[data-r4-ws-card]').forEach(function (card) { if (!card.hidden) any = true; });
        col.hidden = !any;
        if (any) shown += 1;
      });
      cols.classList.toggle('r4-ws-cols--single', shown <= 1);
    });
    inspector.querySelectorAll('[data-r4-tab-panel]').forEach(function (panel) {
      var empty = panel.querySelector('[data-r4-ws-tab-empty]');
      if (!empty) return;
      var anyCard = false;
      panel.querySelectorAll('[data-r4-ws-card]').forEach(function (card) { if (!card.hidden) anyCard = true; });
      empty.hidden = anyCard;
    });
    syncSubsections();
  }

  function hydrateFieldValues() {
    if (!inspector) return;
    var script = document.getElementById('r4InspectorFieldValues');
    if (!script) return;
    var values;
    try {
      values = JSON.parse(script.textContent);
    } catch (err) {
      return;
    }
    inspector.querySelectorAll('[data-r4-field-key]').forEach(function (control) {
      var fieldType = control.getAttribute('data-r4-field-type');
      // Compound fields are hydrated separately below — this loop only
      // handles scalar controls. resource_source (R4 Task 9) is a
      // server-rendered READ-ONLY summary with no editable control at
      // all — nothing to hydrate client-side. repeater (R4 Task 6 Group D)
      // is entirely server-rendered from the current value too (see
      // section_inspector.html's current_field_value) — its wrapper carries
      // data-r4-field-key for the compound patch listener below, but has no
      // .value of its own to hydrate.
      // Phase 5 Task 4B — background is a compound widget too, entirely
      // server-rendered from the current value (its nested controls carry
      // their own selected/value already), so it is excluded from this
      // scalar loop exactly like the other compound field types.
      if (fieldType === 'appearance_override' || fieldType === 'resource_source' || fieldType === 'repeater' || fieldType === 'background' || fieldType === 'design' || fieldType === 'color') return;
      var key = control.getAttribute('data-r4-field-key');
      if (!Object.prototype.hasOwnProperty.call(values, key)) return;
      var value = values[key];
      if (fieldType === 'boolean') {
        control.checked = Boolean(value);
      } else {
        control.value = value == null ? '' : value;
        control.setAttribute('data-r4-last', control.value);
      }
    });
    hydrateAppearanceOverrideFields(values);
  }

  // R4 Task 6 (Group D) — repeater: reads every remaining row's declared
  // sub-fields straight from the DOM (never from a second in-memory copy —
  // the server-rendered rows plus whatever add/remove/reorder has done to
  // them ARE the source of truth) into a plain array of objects, matching
  // exactly the shape settings_schema._clean_repeater_value expects.
  function collectRepeaterRows(wrapper) {
    var rows = [];
    wrapper.querySelectorAll('[data-r4-repeater-rows] > [data-r4-repeater-row]').forEach(function (rowEl) {
      var row = {};
      rowEl.querySelectorAll('[data-r4-repeater-subfield]').forEach(function (subInput) {
        var subKey = subInput.getAttribute('data-r4-repeater-subfield');
        row[subKey] = subInput.type === 'checkbox' ? subInput.checked : subInput.value;
      });
      rows.push(row);
    });
    return rows;
  }

  function patchRepeaterField(wrapper) {
    if (R4.selected == null) return;
    var key = wrapper.getAttribute('data-r4-field-key');
    var patch = {};
    patch[key] = collectRepeaterRows(wrapper);
    R4.enqueueMutation({
      type: 'section.update_settings',
      section_id: R4.selected,
      patch: patch,
    });
  }

  function addRepeaterRow(wrapper) {
    var maxItems = Number(wrapper.getAttribute('data-r4-repeater-max-items') || '0');
    var rowsContainer = wrapper.querySelector('[data-r4-repeater-rows]');
    var rowTemplate = wrapper.querySelector('[data-r4-repeater-row-template]');
    if (!rowsContainer || !rowTemplate) return;
    if (maxItems > 0 && rowsContainer.querySelectorAll('[data-r4-repeater-row]').length >= maxItems) return;
    var clone = rowTemplate.content.cloneNode(true);
    rowsContainer.appendChild(clone);
    // Deliberately no patchRepeaterField() here, unlike remove/move: a
    // freshly added row is blank and has nothing meaningful to persist
    // yet — for families with a required sub-field (e.g. trust_features'
    // title), eagerly saving it would predictably fail on every single
    // "add" click, before the merchant has typed anything. The row is
    // saved naturally once its own change listener fires from an actual
    // edit; if the merchant never fills it in and navigates away, it is
    // simply never persisted, which is the correct outcome for a blank
    // template row.
  }

  // Pre-Task-10 final remediation (Gap 1) — the Global Design panel's own
  // repeater patch sender: same collectRepeaterRows()/addRepeaterRow() the
  // Section Inspector's repeater field type already uses above (R4 Task 6
  // Group D) — only the mutation destination differs (header.update/
  // footer.update instead of section.update_settings, and no section_id),
  // so header announcement_links/extra_blocks and footer extra_blocks are
  // the SAME compound repeater concept, never a second implementation.
  function patchGlobalRepeaterField(wrapper) {
    var group = wrapper.closest('[data-r4-global-mutation]');
    if (!group) return;
    var key = wrapper.getAttribute('data-r4-global-repeater-field');
    var patch = {};
    patch[key] = collectRepeaterRows(wrapper);
    R4.enqueueMutation({
      type: group.getAttribute('data-r4-global-mutation'),
      patch: patch,
    }).then(function (result) {
      if (result && result.ok) refreshGlobalDesignAndPreview();
    });
  }

  // Phase 5 Task 4D — post the current R4 selection into the EXISTING
  // preview iframe so the same Section highlights there. Never a second
  // selection authority (reads R4.selected only) and never a reimplementation
  // of the highlight — the preview template already owns applying it. The
  // message shape/type mirror the legacy editor's own outbound selection
  // sync exactly; origin-targeted, never "*".
  function syncPreviewSelection() {
    // The highlight follows the open section, else the last selected one (it stays after the workspace closes).
    if (!previewFrame || !previewFrame.contentWindow) return;
    previewFrame.contentWindow.postMessage({
      type: 'sfb:setSelection',
      sectionId: R4.selected != null ? R4.selected : (R4.previewSelected || null),
    }, window.location.origin);
  }

  // Selection WITHOUT settings (single click / tap in the Preview). One selection id, announced to the Studio chrome.
  function selectPreviewSection(sectionId) {
    R4.previewSelected = sectionId;
    R4.emit('r4:section-selected', { sectionId: sectionId });
  }

  // Highlight one section in the Preview (and bring it into view) WITHOUT opening its settings — the structure drawer's
  // "select". Presentation only: it never touches R4.selected (the settings workspace's authority).
  R4.previewSelect = function (sectionId) {
    R4.previewSelected = sectionId;
    if (!previewFrame || !previewFrame.contentWindow) return;
    previewFrame.contentWindow.postMessage({ type: 'sfb:setSelection', sectionId: sectionId }, window.location.origin);
    try {
      var target = previewFrame.contentDocument.querySelector('[data-section-id="' + sectionId + '"]');
      if (target) {
        // scroll the PREVIEW document only (scrollIntoView could also scroll the Studio shell around the frame)
        var win = previewFrame.contentWindow;
        var box = target.getBoundingClientRect();
        win.scrollTo({ top: Math.max(0, box.top + win.scrollY - (win.innerHeight - box.height) / 2) });
      }
    } catch (err) { /* cross-document access is best effort */ }
  };

  // A refused / failed Inspector request is never silent: the seller gets a clear Persian message (the Studio's own notification) and the
  // technical detail (status + path only — no ids of other stores, no response body) goes to the console for troubleshooting.
  function reportInspectorFailure(url, status, detail) {
    var message = status === 404 ? 'تنظیمات این بخش باز نشد: بخش در پیش‌نویس فعلی پیدا نشد یا هنوز ویرایشگر ندارد. صفحه را تازه کنید و اگر تکرار شد، گزارش دهید.'
      : status === 403 ? 'اجازهٔ ویرایش این بخش را ندارید.'
      : status >= 500 ? 'خطای سرور هنگام باز کردن تنظیمات این بخش؛ کمی بعد دوباره تلاش کنید.'
      : 'ارتباط با سرور برقرار نشد؛ تنظیمات این بخش باز نشد.';
    try { console.warn('R4 openSection failed', { status: status, path: url.pathname, detail: detail || '' }); } catch (e) { /* console unavailable */ }
    if (typeof R4.notify === 'function') R4.notify(message);
  }

  R4.openSection = function (sectionId) {
    if (!inspector || !sectionId) return Promise.resolve();
    lastSent = {}; // the control values are re-read from the server below: nothing "already sent" survives
    // Opening a Section Inspector always closes Global Design — the two
    // never show at once (Task 11 Section 22).
    closeGlobalDesign();
    var url = new URL('sections/' + sectionId + '/inspector/', window.location.href);
    return fetch(url, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) {
        if (!response.ok) { reportInspectorFailure(url, response.status); return null; }
        return response.text();
      }, function (e) { reportInspectorFailure(url, 0, String(e)); return null; })
      .then(function (html) {
        if (html == null) return;
        inspector.innerHTML = html;
        inspector.hidden = false;
        // Phase 5 Task 4 (remediation R1a) — the Inspector body can embed the
        // canonical media manager, whose add/edit/toggle/delete/reorder
        // controls are htmx-driven. htmx does NOT auto-bind content injected
        // via innerHTML, so process the injected subtree once here to activate
        // those existing endpoints inline (reuses the htmx already loaded by
        // base_admin.html — never a second binding mechanism). Guarded so a
        // build without htmx simply no-ops.
        if (window.htmx && typeof window.htmx.process === 'function') {
          window.htmx.process(inspector);
        }
        if (shell) shell.dataset.r4InspectorOpen = 'true';
        R4.selected = sectionId;
        R4.previewSelected = sectionId;
        R4.inspectorOpen = true;
        // Phase 5 Task 4D — sidebar/structure -> preview selection sync.
        // openSection is the single selection entry point (a sidebar row
        // click, and the preview-originated sfb:selectSection/
        // sfb:openSectionSettings, all route through here), so posting the
        // canonical selection into the EXISTING preview iframe once here
        // covers every path without a second selected-section state. The
        // preview template already applies this as its highlight — R4 never
        // reimplements that logic. Uses the existing section identity;
        // targeted to this window's origin.
        syncPreviewSelection();
        activateTab(lastWorkspaceTab);
        R4.emit('r4:inspector-opened', { sectionId: sectionId });
        openLive(sectionId);
        // Hydrate the raw backing values (incl. the rich_text textarea)
        // BEFORE Alpine mounts CKEditor, so it initializes from the real
        // current body_html rather than an empty source element.
        hydrateFieldValues();
        applyFieldVisibility();
        (function () { var bleedBox = inspector.querySelector('[data-r4-background-bleed]'); if (bleedBox) applyDesignBoxVisibility(bleedBox.checked && !bleedBox.closest('[hidden]')); })();
        // Alpine 3's own MutationObserver auto-initializes x-data elements
        // added anywhere in the document (verified against this build) —
        // it already mounts storefrontRichTextEditor()'s CKEditor here.
        // Do NOT also call Alpine.initTree(): doing so double-mounts.
      })
      .catch(function (err) {
        // A failure while building the Inspector view (after a successful response): no R3 fallback, no popup — but not silent either.
        try { console.error('R4 openSection render failed', err); } catch (e) { /* console unavailable */ }
        if (typeof R4.notify === 'function') R4.notify('تنظیمات این بخش درست نمایش داده نشد؛ صفحه را تازه کنید.');
      });
  };

  function closeInspector() {
    if (!inspector) return;
    inspector.hidden = true;
    inspector.innerHTML = '';
    if (shell) shell.dataset.r4InspectorOpen = 'false';
    R4.selected = null;
    R4.inspectorOpen = false;
    closeLive();
    syncPreviewSelection();
    R4.emit('r4:inspector-closed');
  }
  R4.closeInspector = closeInspector;

  if (inspector) {
    // Context-sensitive controls follow the values the merchant just changed (display type, autoplay, overflow...).
    inspector.addEventListener('change', function () { applyFieldVisibility(); });
    // Continuous controls (colour drag, range, typing) give immediate Preview feedback without queueing a write per
    // event: each ``input`` runs the control's normal change path in "input phase", which debounces/coalesces the
    // mutation (the latest value always wins) — one persisted write and one canonical server render for the burst.
    inspector.addEventListener('input', function (evt) {
      var control = evt.target;
      if (!control || !control.matches || !control.closest('[data-r4-field-row]')) return;
      if (control.getAttribute('data-r4-field-type') === 'integer') return; // numbers commit on change (no half-typed values)
      if (!control.matches('input[type="color"], input[type="range"], input[type="text"]')) return;
      R4.inputPhase = true;
      try { control.dispatchEvent(new Event('change', { bubbles: true })); } finally { R4.inputPhase = false; }
    });
    // R4-10 — keyboard on the Design sub-section bar (roving tabindex; arrows follow the visual order, which is
    // mirrored in RTL; Home/End jump to the ends). Selecting is automatic on focus move.
    inspector.addEventListener('keydown', function (evt) {
      var current = evt.target.closest && evt.target.closest('[data-r4-sub]');
      if (!current) return;
      var nav = current.closest('[data-r4-subnav]');
      var buttons = Array.prototype.slice.call(nav.querySelectorAll('[data-r4-sub]')).filter(function (b) { return !b.hidden; });
      var index = buttons.indexOf(current);
      var rtl = window.getComputedStyle(nav).direction === 'rtl';
      var next = -1;
      if (evt.key === 'ArrowLeft') next = index + (rtl ? 1 : -1);
      else if (evt.key === 'ArrowRight') next = index + (rtl ? -1 : 1);
      else if (evt.key === 'Home') next = 0;
      else if (evt.key === 'End') next = buttons.length - 1;
      else return;
      evt.preventDefault();
      if (next < 0 || next >= buttons.length) return;
      activateSub(buttons[next].getAttribute('data-r4-sub'), true);
      buttons[next].focus();
    });
    // One delegated field-change path — no per-section save handler.
    inspector.addEventListener('click', function (evt) {
      var tabButton = evt.target.closest('[data-r4-tab]');
      if (tabButton) {
        activateTab(tabButton.getAttribute('data-r4-tab'));
        return;
      }
      var subButton = evt.target.closest('[data-r4-sub]');
      if (subButton) {
        activateSub(subButton.getAttribute('data-r4-sub'), true);
        var body = inspector.querySelector('.r4-ws-body');
        if (body) body.scrollTop = 0;
        return;
      }
      var closeButton = evt.target.closest('[data-r4-inspector-close]');
      if (closeButton) { closeInspector(); return; }
      // R4 Task 10 — the ONE generic open control on a resource_source
      // field row; identical for product_section and brand_carousel, no
      // Product/Brand-specific handler.
      var pickerOpenButton = evt.target.closest('[data-r4-resource-picker-open]');
      if (pickerOpenButton) {
        var pickerFieldWrapper = pickerOpenButton.closest('[data-r4-field-key]');
        R4.openResourcePicker(pickerFieldWrapper);
      }
      // R4 Task 6 (Group D) — repeater row add/remove/reorder: plain DOM
      // operations (clone the hidden <template> row, remove a row element,
      // swap two adjacent row elements), never Alpine reactive state — see
      // the comment in settings_field.html's repeater branch. Each action
      // immediately re-collects and patches (no native 'change' event fires
      // for a removed/reordered/cloned row on its own).
      var repeaterAddButton = evt.target.closest('[data-r4-repeater-add]');
      if (repeaterAddButton) {
        var addWrapper = repeaterAddButton.closest('[data-r4-field-type="repeater"]');
        if (addWrapper) addRepeaterRow(addWrapper);
        return;
      }
      var repeaterRemoveButton = evt.target.closest('[data-r4-repeater-remove]');
      if (repeaterRemoveButton) {
        var removeWrapper = repeaterRemoveButton.closest('[data-r4-field-type="repeater"]');
        var removeRow = repeaterRemoveButton.closest('[data-r4-repeater-row]');
        if (removeWrapper && removeRow) {
          removeRow.remove();
          patchRepeaterField(removeWrapper);
        }
        return;
      }
      var repeaterMoveUpButton = evt.target.closest('[data-r4-repeater-move-up]');
      if (repeaterMoveUpButton) {
        var moveUpWrapper = repeaterMoveUpButton.closest('[data-r4-field-type="repeater"]');
        var moveUpRow = repeaterMoveUpButton.closest('[data-r4-repeater-row]');
        var prevRow = moveUpRow && moveUpRow.previousElementSibling;
        if (moveUpWrapper && moveUpRow && prevRow) {
          moveUpRow.parentNode.insertBefore(moveUpRow, prevRow);
          patchRepeaterField(moveUpWrapper);
        }
        return;
      }
      var repeaterMoveDownButton = evt.target.closest('[data-r4-repeater-move-down]');
      if (repeaterMoveDownButton) {
        var moveDownWrapper = repeaterMoveDownButton.closest('[data-r4-field-type="repeater"]');
        var moveDownRow = repeaterMoveDownButton.closest('[data-r4-repeater-row]');
        var nextRow = moveDownRow && moveDownRow.nextElementSibling;
        if (moveDownWrapper && moveDownRow && nextRow) {
          moveDownRow.parentNode.insertBefore(nextRow, moveDownRow);
          patchRepeaterField(moveDownWrapper);
        }
        return;
      }
    });

    inspector.addEventListener('change', function (evt) {
      var control = evt.target.closest('[data-r4-field-key]');
      if (!control || R4.selected == null) return;
      var fieldType = control.getAttribute('data-r4-field-type');
      // repeater (R4 Task 6 Group D): a row's sub-input has no
      // data-r4-field-key of its own, but `.closest()` still reaches the
      // repeater wrapper div, which does carry one — without this
      // exclusion every row edit would ALSO fire here with a bogus
      // `undefined`-valued patch racing the real one from the dedicated
      // repeater listener below.
      // CKEditor mounts over the rich_text textarea (aria-hidden, no
      // direct user interaction) — its save path is the dedicated
      // focusout handler below, not this native 'change' listener.
      // appearance_override is a compound field with its own dedicated
      // listener below too.
      // 'background' (Task 4B) is compound too — handled by its own listener.
      if (fieldType === 'rich_text' || fieldType === 'appearance_override' || fieldType === 'repeater' || fieldType === 'background' || fieldType === 'design' || fieldType === 'color') return;
      var key = control.getAttribute('data-r4-field-key');
      var value = fieldType === 'boolean' ? control.checked : control.value;
      if (fieldType === 'integer') {
        // R4-08 — numbers: Persian digits are read, a value outside the declared limits is brought INTO them (and the
        // control shows what is saved), an empty control means "back to the default" and unreadable text restores the
        // last saved value; the server enforces the very same rule.
        var normalized = String(control.value).replace(/[\u06F0-\u06F9]/g, function (d) { return d.charCodeAt(0) - 0x06F0; })
          .replace(/[\u0660-\u0669]/g, function (d) { return d.charCodeAt(0) - 0x0660; }).trim();
        var lo = control.getAttribute('data-r4-min'), hi = control.getAttribute('data-r4-max'), dflt = control.getAttribute('data-r4-default');
        if (normalized === '') {
          value = dflt === null ? '' : dflt;
        } else if (!/^-?\d+$/.test(normalized)) {
          control.value = control.getAttribute('data-r4-last') || '';
          if (typeof R4.notify === 'function') R4.notify('این مقدار باید یک عدد باشد.');
          return;
        } else {
          var n = parseInt(normalized, 10);
          if (lo !== null && n < parseInt(lo, 10)) n = parseInt(lo, 10);
          if (hi !== null && n > parseInt(hi, 10)) n = parseInt(hi, 10);
          value = String(n);
        }
        control.value = value;
        control.setAttribute('data-r4-last', value);
      }
      var patch = {};
      patch[key] = value;
      var sectionId = R4.selected;
      var isVariantChange = key === 'display_mode';
      var promise = R4.enqueueMutation({
        type: 'section.update_settings',
        section_id: sectionId,
        patch: patch,
      });
      // Phase 3 (V02) — re-open the Inspector after a successful variant
      // change so server-authoritative control visibility (e.g. brand_carousel
      // "مشاهده همه", offered only for grid/carousel) reflects the new state;
      // dormant stored values stay untouched (read-side refresh only).
      if (isVariantChange) {
        promise.then(function (result) {
          // Only the LAST of a quick series of display-type changes re-reads the Inspector: an older response must
          // never overwrite the controls of a newer choice (the control still holds what this write sent, and no
          // further write is pending or pending-to-flush).
          var stillCurrent = control.isConnected && control.value === value
            && R4.pendingWrites === 0 && Object.keys(pendingMutations).length === 0;
          if (result && result.ok && stillCurrent) R4.openSection(sectionId);
        });
      }
    });

    // appearance_override: one compound patch per change, built from the
    // widget's three nested controls — never a raw JSON/CSS input, never a
    // new endpoint.
    inspector.addEventListener('change', function (evt) {
      var wrapper = evt.target.closest('[data-r4-field-type="appearance_override"]');
      if (!wrapper || R4.selected == null) return;
      if (!evt.target.closest('[data-r4-appearance-enabled],[data-r4-appearance-font],[data-r4-appearance-type-scale]')) return;
      var key = wrapper.getAttribute('data-r4-field-key');
      var enabledInput = wrapper.querySelector('[data-r4-appearance-enabled]');
      var fontSelect = wrapper.querySelector('[data-r4-appearance-font]');
      var scaleSelect = wrapper.querySelector('[data-r4-appearance-type-scale]');
      var enabled = Boolean(enabledInput && enabledInput.checked);
      if (fontSelect) fontSelect.disabled = !enabled;
      if (scaleSelect) scaleSelect.disabled = !enabled;

      var typography = { enabled: enabled };
      if (enabled) {
        if (fontSelect) typography.font = fontSelect.value;
        if (scaleSelect) typography.type_scale = scaleSelect.value;
      }
      var patch = {};
      patch[key] = { typography: typography };
      R4.enqueueMutation({
        type: 'section.update_settings',
        section_id: R4.selected,
        patch: patch,
      });
    });

    // R4 Task 6 (Group D) — repeater: any edit inside an existing row
    // (typing into a text input, toggling a checkbox, picking a choice)
    // re-collects every row and sends ONE compound patch, exactly like
    // appearance_override's own dedicated listener above.
    inspector.addEventListener('change', function (evt) {
      var wrapper = evt.target.closest('[data-r4-field-type="repeater"]');
      if (!wrapper || R4.selected == null) return;
      if (!evt.target.closest('[data-r4-repeater-subfield]')) return;
      patchRepeaterField(wrapper);
    });

    // Rich text: enqueue one patch only when focus genuinely LEAVES the
    // whole CKEditor wrapper (not on every keystroke, not when focus just
    // moves between the toolbar and the editable area within it).
    inspector.addEventListener('focusout', function (evt) {
      var richEditorWrapper = evt.target.closest('.sfb-rich-editor');
      if (!richEditorWrapper || R4.selected == null) return;
      if (evt.relatedTarget && richEditorWrapper.contains(evt.relatedTarget)) return;
      var textarea = richEditorWrapper.querySelector('[data-r4-field-key]');
      if (!textarea) return;
      var key = textarea.getAttribute('data-r4-field-key');
      var patch = {};
      patch[key] = textarea.value;
      R4.enqueueMutation({
        type: 'section.update_settings',
        section_id: R4.selected,
        patch: patch,
      });
    });

    // Phase 5 Task 4B — background: a compound widget like
    // appearance_override above. Any change to any of its nested controls
    // (mode/color/palette-role/pattern/media) re-reads ALL of them and sends
    // ONE compound {background:{...}} patch through the SAME enqueueMutation
    // queue and the SAME section.update_settings mutation every other section
    // edit uses — never a second save path and never a new endpoint. The
    // media options come from the shared Store-scoped Media Library; ownership
    // of a chosen media_asset_id stays enforced at render time
    // (content.services.resolve_background_media_url), so the client only ever
    // sends an id, never a raw URL.
    inspector.addEventListener('change', function (evt) {
      var wrapper = evt.target.closest('[data-r4-field-type="background"]');
      if (!wrapper || R4.selected == null) return;
      if (!evt.target.closest('[data-r4-background-mode],[data-r4-background-color],[data-r4-background-palette-role],[data-r4-background-pattern],[data-r4-background-media],[data-r4-background-bleed],[data-r4-background-image-fit],[data-r4-background-position-x],[data-r4-background-position-y],[data-r4-background-overlay-color],[data-r4-background-overlay-opacity]')) return;
      var key = wrapper.getAttribute('data-r4-field-key');
      var background = readBackgroundWidget(wrapper);
      applyBackgroundGroupVisibility(wrapper, background.mode);
      applyDesignBoxVisibility(!!background.bleed);
      // "Image" without a chosen asset is not storable (falls back to theme): wait for the Media Library pick.
      if (background.mode === 'image' && !background.media_asset_id) return;

      var patch = {};
      patch[key] = background;
      R4.enqueueMutation({
        type: 'section.update_settings',
        section_id: R4.selected,
        patch: patch,
      });
    });

    // Semantic colour (standalone ``color`` field and every colour property of the
    // ``design`` block): "" = automatic, "token:<role>" = palette role, "#RRGGBB" = custom.
    inspector.addEventListener('change', function (evt) {
      var wrapper = evt.target.closest('[data-r4-field-type="color"]');
      if (!wrapper || R4.selected == null) return;
      var control = evt.target.closest('[data-r4-color-control]');
      if (!control) return;
      var patch = {};
      patch[wrapper.getAttribute('data-r4-field-key')] = readSemanticColorControl(control);
      R4.enqueueMutation({ type: 'section.update_settings', section_id: R4.selected, patch: patch });
    });

    // design block: ONE compound {design:{...}} patch built from every property control;
    // empty controls are omitted so the server resets them to the engine default.
    inspector.addEventListener('change', function (evt) {
      var wrapper = evt.target.closest('[data-r4-field-type="design"]');
      if (!wrapper || R4.selected == null) return;
      var design = {};
      // R4-10: the Design tab shows this ONE field as several slices (one wrapper per sub-section, same field key).
      // The patch is still the WHOLE block, so every slice is read — values of a sub-section the merchant is not
      // looking at are sent unchanged and never reset.
      var blockKey = wrapper.getAttribute('data-r4-field-key');
      var slices = inspector.querySelectorAll('.r4-design-block[data-r4-field-key="' + blockKey + '"]');
      if (!slices.length) slices = [wrapper];
      Array.prototype.forEach.call(slices, function (slice) {
      slice.querySelectorAll('[data-r4-design-prop]').forEach(function (row) {
        var key = row.getAttribute('data-r4-design-prop');
        var kind = row.getAttribute('data-r4-design-kind');
        var value = '';
        if (kind === 'color') {
          var control = row.querySelector('[data-r4-color-control]');
          value = control ? readSemanticColorControl(control) : '';
        } else {
          var input = row.querySelector('[data-r4-design-input]');
          value = input ? String(input.value).trim() : '';
        }
        if (value !== '') design[key] = kind === 'int' ? Number(value) : value;
      });
      });
      var patch = {};
      patch[blockKey] = design;
      R4.enqueueMutation({ type: 'section.update_settings', section_id: R4.selected, patch: patch });
    });
  }

  // ---- R4 Task 8 — Structure panel: one delegated click handler for
  // select/move/duplicate/remove/add, bound to the stable container so it
  // keeps working after refreshStructureAndPreview() replaces the panel's
  // innerHTML (delegation, never re-bound per row).
  if (structurePanel) {
    structurePanel.addEventListener('click', function (evt) {
      var moveBtn = evt.target.closest('[data-r4-structure-move]');
      if (moveBtn) {
        if (moveBtn.disabled) return;
        var moveRow = moveBtn.closest('[data-r4-structure-row]');
        if (!moveRow) return;
        R4.enqueueStructuralMutation({
          type: 'section.move',
          section_id: Number(moveRow.getAttribute('data-r4-structure-section-id')),
          direction: moveBtn.getAttribute('data-r4-structure-move'),
        });
        return;
      }
      var duplicateBtn = evt.target.closest('[data-r4-structure-duplicate]');
      if (duplicateBtn) {
        var duplicateRow = duplicateBtn.closest('[data-r4-structure-row]');
        if (!duplicateRow) return;
        R4.enqueueStructuralMutation({
          type: 'section.duplicate',
          section_id: Number(duplicateRow.getAttribute('data-r4-structure-section-id')),
        });
        return;
      }
      var removeBtn = evt.target.closest('[data-r4-structure-remove]');
      if (removeBtn) {
        if (removeBtn.disabled) return;
        var removeRow = removeBtn.closest('[data-r4-structure-row]');
        if (!removeRow) return;
        R4.enqueueStructuralMutation({
          type: 'section.remove',
          section_id: Number(removeRow.getAttribute('data-r4-structure-section-id')),
        });
        return;
      }
      var toggleActiveBtn = evt.target.closest('[data-r4-structure-toggle-active]');
      if (toggleActiveBtn) {
        var toggleActiveRow = toggleActiveBtn.closest('[data-r4-structure-row]');
        if (!toggleActiveRow) return;
        R4.enqueueStructuralMutation({
          type: 'section.toggle_active',
          section_id: Number(toggleActiveRow.getAttribute('data-r4-structure-section-id')),
        });
        return;
      }
      var toggleLockedBtn = evt.target.closest('[data-r4-structure-toggle-locked]');
      if (toggleLockedBtn) {
        var toggleLockedRow = toggleLockedBtn.closest('[data-r4-structure-row]');
        if (!toggleLockedRow) return;
        R4.enqueueStructuralMutation({
          type: 'section.toggle_locked',
          section_id: Number(toggleLockedRow.getAttribute('data-r4-structure-section-id')),
        });
        return;
      }
      var resetToBaselineBtn = evt.target.closest('[data-r4-structure-reset-to-baseline]');
      if (resetToBaselineBtn) {
        if (resetToBaselineBtn.disabled) return;
        var resetRow = resetToBaselineBtn.closest('[data-r4-structure-row]');
        if (!resetRow) return;
        R4.enqueueStructuralMutation({
          type: 'section.reset_to_baseline',
          section_id: Number(resetRow.getAttribute('data-r4-structure-section-id')),
        });
        return;
      }
      var resetPageBtn = evt.target.closest('#r4ResetPageButton');
      if (resetPageBtn) {
        R4.confirm('این صفحه به ترکیبِ اولیه‌یِ قالب بازنشانی می‌شود — بخش‌هایِ دستیِ همین صفحه هم از بین می‌روند. ادامه می‌دهید؟').then(function (confirmed) {
          if (!confirmed) return;
          R4.queue = (R4.queue || Promise.resolve()).then(function () {
            return sendReplaceDraftAction('reset-page/', { page_type: shell ? shell.dataset.r4PageType : 'home' });
          });
          R4.queue.then(function (result) {
            if (result && result.ok) window.location.reload();
          });
        });
        return;
      }
      // R4 Task 7 (final-review fix, IMPORTANT-2) — one "add section" row
      // per EMPTY Cell (see editor.html), so a Cell created by
      // container.change_layout's grow branch is never a permanent dead
      // end. Same delegated-click shape as #r4StructureAddButton above.
      var emptyCellAddBtn = evt.target.closest('[data-r4-structure-empty-cell-add]');
      if (emptyCellAddBtn) {
        var emptyCellRow = emptyCellAddBtn.closest('[data-r4-structure-empty-cell]');
        if (!emptyCellRow) return;
        var emptyCellSelect = emptyCellRow.querySelector('[data-r4-structure-empty-cell-select]');
        var emptyCellSectionKey = emptyCellSelect ? emptyCellSelect.value : '';
        if (!emptyCellSectionKey) return;
        R4.enqueueStructuralMutation({
          type: 'cell.add_section',
          section_key: emptyCellSectionKey,
          cell_id: Number(emptyCellRow.getAttribute('data-r4-structure-cell-id')),
        });
        if (emptyCellSelect) emptyCellSelect.value = '';
        return;
      }
      // Pre-Task-10 remediation (composition parity closure) — move an
      // EXISTING section into any empty Cell (not just an adjacent swap),
      // same delegated-click shape as the empty-cell "add" button above.
      var moveToCellBtn = evt.target.closest('[data-r4-structure-move-to-cell]');
      if (moveToCellBtn) {
        var moveRow = moveToCellBtn.closest('[data-r4-structure-row]');
        if (!moveRow) return;
        var moveSelect = moveRow.querySelector('[data-r4-structure-move-to-cell-select]');
        var targetCellId = moveSelect ? moveSelect.value : '';
        if (!targetCellId) return;
        R4.enqueueStructuralMutation({
          type: 'section.move_to_cell',
          section_id: Number(moveRow.getAttribute('data-r4-structure-section-id')),
          cell_id: Number(targetCellId),
        });
        if (moveSelect) moveSelect.value = '';
        return;
      }
      var label = evt.target.closest('.r4-structure-label');
      if (label) {
        var labelRow = label.closest('[data-r4-structure-row]');
        if (!labelRow) return;
        R4.openSection(Number(labelRow.getAttribute('data-r4-structure-section-id')));
      }
    });

    // R4 Task 7 (Batch 1) — multi-column composition: one <select> per
    // Container (rendered once per distinct container_id — see editor.html)
    // choosing among the SAME LAYOUT_PRESETS keys the legacy layout-preset
    // picker already offers. Delegated the same way as every other
    // Structure panel control, so it keeps working after
    // refreshStructureAndPreview() replaces the panel's innerHTML.
    structurePanel.addEventListener('change', function (evt) {
      var layoutSelect = evt.target.closest('[data-r4-structure-layout-select]');
      if (layoutSelect) {
        var containerRow = layoutSelect.closest('[data-r4-structure-container-row]');
        if (!containerRow) return;
        R4.enqueueStructuralMutation({
          type: 'container.change_layout',
          container_id: Number(containerRow.getAttribute('data-r4-structure-container-id')),
          layout_key: layoutSelect.value,
        });
        return;
      }
      // Pre-Task-10 remediation (composition parity closure) — one Container
      // settings field change posts ONE key, same shape as the Global
      // Design panel's per-field change handler above.
      var settingsField = evt.target.closest('[data-r4-container-settings-field]');
      if (settingsField) {
        var settingsRow = settingsField.closest('[data-r4-structure-container-row]');
        if (!settingsRow) return;
        var settingsKey = settingsField.getAttribute('data-r4-container-settings-field');
        var settingsPatch = {};
        settingsPatch[settingsKey] = settingsKey === 'second_cell_weight'
          ? (settingsField.value === '' ? null : Number(settingsField.value))
          : (settingsKey === 'overlay_header' ? settingsField.value === 'true' : settingsField.value);
        R4.enqueueStructuralMutation({
          type: 'container.update_settings',
          container_id: Number(settingsRow.getAttribute('data-r4-structure-container-id')),
          patch: settingsPatch,
        });
        return;
      }
      // Pre-Task-10 final remediation (independent review finding) —
      // Container background: mode + color are sent TOGETHER on any change
      // to either (not the single-key patch the generic handler above
      // sends), because the server partial-merges a patch onto the CURRENT
      // saved settings and effective_container_settings() rejects
      // mode="color" with no color yet set (or a color with mode still
      // "transparent") by silently reverting to "transparent" — see the
      // comment in r4/editor.html's own background markup. background_pattern
      // is always sent as the same single fixed value the legacy form's own
      // hidden field uses (never a merchant-facing pattern choice, never a
      // new pattern registry UI); harmless when mode isn't "pattern" since
      // the server only reads it in that case.
      var backgroundField = evt.target.closest('[data-r4-container-background-field]');
      if (backgroundField) {
        var backgroundWrapper = backgroundField.closest('[data-r4-container-background]');
        var backgroundRow = backgroundField.closest('[data-r4-structure-container-row]');
        if (!backgroundWrapper || !backgroundRow) return;
        var modeField = backgroundWrapper.querySelector('[data-r4-container-background-field="background_mode"]');
        var colorField = backgroundWrapper.querySelector('[data-r4-container-background-field="background_color"]');
        R4.enqueueStructuralMutation({
          type: 'container.update_settings',
          container_id: Number(backgroundRow.getAttribute('data-r4-structure-container-id')),
          patch: {
            background_mode: modeField ? modeField.value : 'transparent',
            background_color: colorField ? colorField.value : '',
            background_pattern: 'commerce-doodle',
          },
        });
      }
    });
  }

  // ---- Add section. The chooser (full page-legal library + the Phase 5
  // Task 6 Showcase facade) is rendered by the server into the Structure
  // panel and presented by the Studio as a workspace dialog, so this ONE
  // delegated listener is bound on the shell (it survives both the dialog
  // and refreshStructureAndPreview() replacing the panel's innerHTML).
  if (shell) {
    shell.addEventListener('click', function (evt) {
      var addBtn = evt.target.closest('#r4StructureAddButton');
      if (addBtn) {
        var addScope = addBtn.closest('[data-r4-add-section]') || structurePanel;
        var addSelect = addScope ? addScope.querySelector('#r4StructureAddSelect') : null;
        var sectionKey = addSelect ? addSelect.value : '';
        if (!sectionKey) return;
        // Phase 4 (Task 3B) — every section.add mutation must name its
        // target page explicitly; read from the shell's own data attribute
        // (server-rendered from the SAME validated page_type the current
        // editor load resolved — never re-derived/guessed client-side).
        R4.enqueueStructuralMutation({
          type: 'section.add',
          section_key: sectionKey,
          page_type: shell.dataset.r4PageType || 'home',
        });
        if (addSelect) addSelect.value = '';
        return;
      }
      // Phase 5 Task 6 — Storefront Showcase creation FACADE. A Showcase choice
      // carries ONLY a canonical section_key (data-section-key); it reuses the
      // exact same section.add path as #r4StructureAddButton above — no new
      // mutation type, no direct fetch, no pseudo Showcase section key.
      var showcaseChoice = evt.target.closest('[data-r4-showcase-choice]');
      if (showcaseChoice) {
        var showcaseKey = showcaseChoice.getAttribute('data-section-key');
        if (!showcaseKey) return;
        R4.enqueueStructuralMutation({
          type: 'section.add',
          section_key: showcaseKey,
          page_type: shell.dataset.r4PageType || 'home',
        });
      }
    });
  }

  // ---- R4 Task 10 — the ONE shared Resource Picker lifecycle for both
  // Product and Brand. One state object (R4.resourcePicker), one fetch
  // endpoint (resources/picker/), one apply path (the existing Task 5
  // R4.enqueueMutation queue) — never a per-kind picker/component/endpoint.
  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function pickerFetchUrl(kind, query, selectedIds) {
    var url = new URL('resources/picker/', window.location.href);
    url.searchParams.set('kind', kind);
    if (query) url.searchParams.set('q', query);
    selectedIds.forEach(function (id) { url.searchParams.append('selected', String(id)); });
    return url;
  }

  function pickerAllowedAutoRules() {
    var rules = [];
    if (!pickerRoot) return rules;
    pickerRoot.querySelectorAll('[data-r4-picker-auto-rule]').forEach(function (button) {
      rules.push(button.getAttribute('data-r4-picker-auto-rule'));
    });
    return rules;
  }

  function pickerHasValidSelection() {
    var state = R4.resourcePicker;
    if (!state) return false;
    if (state.mode === 'manual') return state.selectedIds.length > 0;
    if (state.mode === 'collection') return !!state.collectionId;
    if (state.mode === 'auto') return pickerAllowedAutoRules().indexOf(state.autoRule) !== -1;
    return false;
  }

  function updatePickerApplyEnabled() {
    if (!pickerRoot) return;
    var applyButton = pickerRoot.querySelector('[data-r4-picker-apply]');
    if (applyButton) applyButton.disabled = !pickerHasValidSelection();
  }

  function buildPickerSelectedRowHTML(item) {
    var studio = R4.studio;
    function pickerIcon(name, fallback) {
      return studio && typeof studio.icon === 'function' ? studio.icon(name) : fallback;
    }
    return (
      '<div class="r4-picker-row r4-picker-row--selected" data-r4-picker-selected-item '
      + 'data-r4-picker-item-id="' + item.id + '" '
      + 'data-r4-picker-item-label="' + escapeHtml(item.label) + '" '
      + 'data-r4-picker-item-sublabel="' + escapeHtml(item.sublabel || '') + '">'
      + '<span class="r4-picker-row-label">' + escapeHtml(item.label) + '</span>'
      + '<span class="r4-picker-row-sublabel">' + escapeHtml(item.sublabel || '') + '</span>'
      + '<span class="r4-picker-row-actions">'
      + '<button type="button" data-r4-picker-move="up" aria-label="جابه‌جایی به بالا">' + pickerIcon('up', '↑') + '</button>'
      + '<button type="button" data-r4-picker-move="down" aria-label="جابه‌جایی به پایین">' + pickerIcon('down', '↓') + '</button>'
      + '<button type="button" data-r4-picker-remove aria-label="حذف">' + pickerIcon('close', '✕') + '</button>'
      + '</span></div>'
    );
  }

  function renderPickerSelectedList() {
    var state = R4.resourcePicker;
    if (!state || !pickerRoot) return;
    var listEl = pickerRoot.querySelector('#r4PickerSelectedList');
    if (!listEl) return;
    if (state.selectedIds.length === 0) {
      listEl.innerHTML = '<p class="r4-picker-empty" data-r4-picker-selected-empty-hint>هنوز چیزی انتخاب نشده است.</p>';
    } else {
      listEl.innerHTML = state.selectedIds.map(function (id) {
        var item = state.itemCache[id] || { id: id, label: String(id), sublabel: '' };
        return buildPickerSelectedRowHTML(item);
      }).join('');
    }
    var countEl = pickerRoot.querySelector('[data-r4-picker-selected-count]');
    if (countEl) countEl.textContent = String(state.selectedIds.length);
    updatePickerApplyEnabled();
  }

  function syncPickerModeUI() {
    var state = R4.resourcePicker;
    if (!state || !pickerRoot) return;
    var activeTabName = state.mode === 'manual' ? 'manual' : (state.mode === 'auto' ? 'auto' : null);
    pickerRoot.querySelectorAll('[data-r4-picker-mode]').forEach(function (tabButton) {
      var isActive = tabButton.getAttribute('data-r4-picker-mode') === activeTabName;
      tabButton.setAttribute('aria-selected', isActive ? 'true' : 'false');
    });
    pickerRoot.querySelectorAll('[data-r4-picker-panel]').forEach(function (panel) {
      var name = panel.getAttribute('data-r4-picker-panel');
      var show = name === state.mode;
      if (show) panel.removeAttribute('hidden'); else panel.setAttribute('hidden', '');
    });
    pickerRoot.querySelectorAll('[data-r4-picker-collection]').forEach(function (collectionButton) {
      var isChosen = Number(collectionButton.getAttribute('data-r4-picker-collection')) === state.collectionId;
      collectionButton.classList.toggle('r4-picker-auto-rule--active', isChosen);
      collectionButton.setAttribute('aria-pressed', isChosen ? 'true' : 'false');
      collectionButton.setAttribute('aria-checked', isChosen ? 'true' : 'false');
      collectionButton.tabIndex = isChosen || (!state.collectionId && collectionButton === pickerRoot.querySelector('[data-r4-picker-collection]')) ? 0 : -1;
    });
    var allowedRules = pickerAllowedAutoRules();
    pickerRoot.querySelectorAll('[data-r4-picker-auto-rule]').forEach(function (ruleButton) {
      var isActive = state.mode === 'auto' && ruleButton.getAttribute('data-r4-picker-auto-rule') === state.autoRule;
      ruleButton.classList.toggle('r4-picker-auto-rule--active', isActive);
      ruleButton.setAttribute('aria-pressed', isActive ? 'true' : 'false');
    });
    // Task 9's typed Product auto rules (by_category/by_brand/by_collection)
    // are preserved but not directly editable here (Section 17) — surfaced
    // as read-only info, never silently replaced by opening/closing.
    var currentNote = pickerRoot.querySelector('[data-r4-picker-auto-current]');
    if (currentNote) {
      if (state.mode === 'auto' && state.autoRule && allowedRules.indexOf(state.autoRule) === -1 && state.autoRule !== 'by_collection') {
        currentNote.hidden = false;
        currentNote.textContent = 'این بخش هم‌اکنون از یک قانون خودکار دیگر استفاده می‌کند که در این پنجره قابل تغییر مستقیم نیست. برای تغییر، حالت دستی یا یکی از گزینه‌های بالا را انتخاب کنید.';
      } else {
        currentNote.hidden = true;
      }
    }
    updatePickerApplyEnabled();
  }

  function closeResourcePicker() {
    if (!pickerRoot) return;
    pickerRoot.hidden = true;
    pickerRoot.innerHTML = '';
    R4.resourcePicker = null;
  }

  function refreshPickerResults() {
    var state = R4.resourcePicker;
    if (!state || !pickerRoot) return Promise.resolve();
    var url = pickerFetchUrl(state.kind, state.query, state.selectedIds);
    return fetch(url, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) { return response.text(); })
      .then(function (html) {
        var freshDoc = new DOMParser().parseFromString(html, 'text/html');
        var freshResults = freshDoc.getElementById('r4PickerResults');
        var currentResults = pickerRoot.querySelector('#r4PickerResults');
        if (freshResults && currentResults) {
          currentResults.innerHTML = freshResults.innerHTML;
          currentResults.querySelectorAll('[data-r4-picker-item-id]').forEach(function (el) {
            var id = Number(el.getAttribute('data-r4-picker-item-id'));
            state.itemCache[id] = {
              id: id,
              label: el.getAttribute('data-r4-picker-item-label'),
              sublabel: el.getAttribute('data-r4-picker-item-sublabel'),
            };
          });
        }
      })
      .catch(function () {
        // A failed search refresh leaves the previous results visible —
        // never treated as "nothing found", never retried automatically.
      });
  }

  function buildResourceSourcePayload() {
    var state = R4.resourcePicker;
    if (!state) return null;
    if (state.mode === 'manual') {
      if (!state.selectedIds.length) return null;
      return {
        kind: state.kind, mode: 'manual', auto_rule: null, auto_parameters: {},
        manual_ids: state.selectedIds.slice(),
      };
    }
    if (state.mode === 'collection' && state.collectionId) {
      // RS-01: a REFERENCE to an existing collection (by_collection + source_id) — the server resolves its members at
      // render time; no membership list is ever copied into the section.
      return {
        kind: state.kind, mode: 'auto', auto_rule: 'by_collection',
        auto_parameters: { source_id: state.collectionId }, manual_ids: [],
      };
    }
    if (state.mode === 'auto' && pickerAllowedAutoRules().indexOf(state.autoRule) !== -1) {
      return { kind: state.kind, mode: 'auto', auto_rule: state.autoRule, auto_parameters: {}, manual_ids: [] };
    }
    return null;
  }

  function applyResourcePicker() {
    var state = R4.resourcePicker;
    var payload = buildResourceSourcePayload();
    if (!state || !payload) return Promise.resolve();
    var sectionId = R4.selected;
    var patch = {};
    patch[state.fieldKey] = payload;
    // The ONE Section write remains the existing Task 5 mutation queue —
    // the Picker has no save endpoint/form of its own.
    return R4.enqueueMutation({
      type: 'section.update_settings',
      section_id: sectionId,
      patch: patch,
    }).then(function (result) {
      if (result && result.ok) {
        closeResourcePicker();
        // Re-open the Inspector so its summary comes back from the
        // server-authoritative legacy -> ResourceSource projection —
        // never reconstructed client-side.
        return R4.openSection(sectionId);
      }
      // Controlled 400/409/network failure — overlay stays open, nothing
      // is pretended to be saved; the existing save-state/conflict
      // handling in R4.sendMutation already governs what happens next.
      return result;
    });
  }

  R4.openResourcePicker = function (fieldWrapper) {
    if (!fieldWrapper || !pickerRoot || R4.selected == null) return Promise.resolve();
    var fieldKey = fieldWrapper.getAttribute('data-r4-field-key');
    var script = document.getElementById('r4InspectorFieldValues');
    var values = {};
    if (script) {
      try { values = JSON.parse(script.textContent) || {}; } catch (err) { values = {}; }
    }
    // The CURRENT typed ResourceSource, already projected server-side
    // (Task 9) from the real legacy Section.settings — never reconstructed
    // from visible Persian summary text.
    var current = values[fieldKey] || {};
    if (!current.kind) return Promise.resolve();

    R4.resourcePicker = {
      fieldKey: fieldKey,
      kind: current.kind,
      mode: current.mode === 'manual' ? 'manual' : (current.auto_rule === 'by_collection' ? 'collection' : 'auto'),
      collectionId: current.auto_rule === 'by_collection' && current.auto_parameters ? Number(current.auto_parameters.source_id) || null : null,
      autoRule: current.auto_rule || null,
      autoParameters: current.auto_parameters || {},
      selectedIds: (current.manual_ids || []).slice(),
      itemCache: {},
      maxItems: 0,
      query: '',
    };

    var url = pickerFetchUrl(current.kind, '', R4.resourcePicker.selectedIds);
    return fetch(url, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) { return response.ok ? response.text() : null; })
      .then(function (html) {
        if (html == null || !R4.resourcePicker) return;
        pickerRoot.innerHTML = html;
        pickerRoot.hidden = false;
        var maxItemsEl = pickerRoot.querySelector('[data-r4-picker-max-items]');
        R4.resourcePicker.maxItems = maxItemsEl ? Number(maxItemsEl.textContent) || 0 : 0;
        pickerRoot.querySelectorAll('[data-r4-picker-item-id]').forEach(function (el) {
          var id = Number(el.getAttribute('data-r4-picker-item-id'));
          R4.resourcePicker.itemCache[id] = {
            id: id,
            label: el.getAttribute('data-r4-picker-item-label'),
            sublabel: el.getAttribute('data-r4-picker-item-sublabel'),
          };
        });
        syncPickerModeUI();
        var searchInput = pickerRoot.querySelector('[data-r4-picker-search]');
        if (searchInput) searchInput.focus();
      })
      .catch(function () {
        closeResourcePicker();
      });
  };

  if (pickerRoot) {
    pickerRoot.addEventListener('input', function (evt) {
      var searchInput = evt.target.closest('[data-r4-picker-search]');
      if (!searchInput || !R4.resourcePicker) return;
      R4.resourcePicker.query = searchInput.value;
      if (pickerSearchTimer) clearTimeout(pickerSearchTimer);
      pickerSearchTimer = setTimeout(refreshPickerResults, 300);
    });

    // FOLLOWUP-07 — the collection list is a radio group: arrows move + select, Home/End jump (roving tabindex).
    pickerRoot.addEventListener('keydown', function (evt) {
      var current = evt.target.closest ? evt.target.closest('[data-r4-picker-collection]') : null;
      if (!current || !R4.resourcePicker) return;
      var keyName = evt.key;
      if (['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'].indexOf(keyName) === -1) return;
      var choices = Array.prototype.slice.call(pickerRoot.querySelectorAll('[data-r4-picker-collection]'));
      var index = choices.indexOf(current);
      var next = index;
      if (keyName === 'Home') next = 0;
      else if (keyName === 'End') next = choices.length - 1;
      else if (keyName === 'ArrowDown' || keyName === 'ArrowRight') next = (index + 1) % choices.length;
      else next = (index - 1 + choices.length) % choices.length;
      evt.preventDefault();
      R4.resourcePicker.mode = 'collection';
      R4.resourcePicker.collectionId = Number(choices[next].getAttribute('data-r4-picker-collection'));
      syncPickerModeUI();
      choices[next].focus();
    });

    pickerRoot.addEventListener('click', function (evt) {
      if (evt.target.closest('[data-r4-picker-close]') || evt.target.closest('[data-r4-picker-cancel]')) {
        closeResourcePicker();
        return;
      }
      var modeTab = evt.target.closest('[data-r4-picker-mode]');
      if (modeTab && R4.resourcePicker) {
        R4.resourcePicker.mode = modeTab.getAttribute('data-r4-picker-mode');
        syncPickerModeUI();
        return;
      }
      var collectionButton = evt.target.closest('[data-r4-picker-collection]');
      if (collectionButton && R4.resourcePicker) {
        R4.resourcePicker.mode = 'collection';
        R4.resourcePicker.collectionId = Number(collectionButton.getAttribute('data-r4-picker-collection'));
        syncPickerModeUI();
        return;
      }
      var ruleButton = evt.target.closest('[data-r4-picker-auto-rule]');
      if (ruleButton && R4.resourcePicker) {
        R4.resourcePicker.mode = 'auto';
        R4.resourcePicker.autoRule = ruleButton.getAttribute('data-r4-picker-auto-rule');
        syncPickerModeUI();
        return;
      }
      var addButton = evt.target.closest('[data-r4-picker-add]');
      if (addButton && R4.resourcePicker) {
        var state = R4.resourcePicker;
        if (state.selectedIds.length >= state.maxItems) return;
        var addId = Number(addButton.getAttribute('data-r4-picker-item-id'));
        if (state.selectedIds.indexOf(addId) !== -1) return;
        state.itemCache[addId] = {
          id: addId,
          label: addButton.getAttribute('data-r4-picker-item-label'),
          sublabel: addButton.getAttribute('data-r4-picker-item-sublabel'),
        };
        state.selectedIds.push(addId);
        state.mode = 'manual';
        renderPickerSelectedList();
        syncPickerModeUI();
        return;
      }
      var removeButton = evt.target.closest('[data-r4-picker-remove]');
      if (removeButton && R4.resourcePicker) {
        var removeRow = removeButton.closest('[data-r4-picker-selected-item]');
        if (!removeRow) return;
        var removeId = Number(removeRow.getAttribute('data-r4-picker-item-id'));
        R4.resourcePicker.selectedIds = R4.resourcePicker.selectedIds.filter(function (v) { return v !== removeId; });
        renderPickerSelectedList();
        return;
      }
      var moveButton = evt.target.closest('[data-r4-picker-move]');
      if (moveButton && R4.resourcePicker) {
        var moveRow = moveButton.closest('[data-r4-picker-selected-item]');
        if (!moveRow) return;
        var moveId = Number(moveRow.getAttribute('data-r4-picker-item-id'));
        var ids = R4.resourcePicker.selectedIds;
        var idx = ids.indexOf(moveId);
        var swapWith = moveButton.getAttribute('data-r4-picker-move') === 'up' ? idx - 1 : idx + 1;
        if (idx === -1 || swapWith < 0 || swapWith >= ids.length) return;
        var tmp = ids[idx];
        ids[idx] = ids[swapWith];
        ids[swapWith] = tmp;
        renderPickerSelectedList();
        return;
      }
      if (evt.target.closest('[data-r4-picker-apply]')) {
        applyResourcePicker();
      }
    });
  }

  document.addEventListener('keydown', function (evt) {
    if (evt.key === 'Escape' && pickerRoot && !pickerRoot.hidden) {
      closeResourcePicker();
    }
  });

  // ---- Preview selection compatibility bridge (see Task 6 finding):
  // a normal click on a Preview section currently only ever reaches
  // sfb:openSectionSettings (interceptBuilderEditClick's capture-phase
  // stopImmediatePropagation prevents sfb:selectSection for that same
  // click) — both are accepted and routed to the same openSection().
  //
  // R4 Task 8 mapped the shared Preview toolbar's existing
  // sfb:sectionCommand/sfb:blockCommand messages for duplicate/remove/up/
  // down. R4 Task 7 (Batch 1) extends this to the two commands Task 8 left
  // deliberately unhandled — toggle (enable/disable) and lock — now that
  // real mutation types (section.toggle_active/section.toggle_locked) exist
  // for them; cellCommand/containerCommand remain out of scope (multi-block
  // Cell CRUD is not part of this batch's placement model).
  window.addEventListener('message', function (evt) {
    if (evt.origin !== window.location.origin) return;
    if (!previewFrame || evt.source !== previewFrame.contentWindow) return;
    if (!evt.data) return;
    var type = evt.data.type;
    // While the SAME iframe shows a transient surface (a Design Lab candidate
    // or a Ready Template live preview) its sections are not the Draft's
    // editable targets, so edit commands from it are ignored.
    if (R4.previewInteractive === false) return;
    // Direct editing of the Preview (gestures live in the Preview document, see preview.html): a single click / tap SELECTS
    // (sfb:selectSection); a double-click / press-and-hold OPENS settings (sfb:openSectionSettings). Both carry the section id
    // from [data-section-id]; opening goes through the same canonical R4.openSection() the structure drawer's gear uses.
    if (type === 'sfb:selectSection') {
      var selectedId = Number(evt.data.sectionId);
      if (!selectedId) return;
      selectPreviewSection(selectedId);
      return;
    }
    if (type === 'sfb:openSectionSettings') {
      var sectionId = Number(evt.data.sectionId);
      if (!sectionId) return;
      selectPreviewSection(sectionId);
      R4.emit('r4:direct-edit', { sectionId: sectionId });   // the Studio closes any open drawer first
      R4.openSection(sectionId);
      return;
    }
    if (type === 'sfb:sectionCommand') {
      var sectionCommandId = evt.data.sectionId;
      if (!sectionCommandId) return;
      if (evt.data.command === 'duplicate') {
        R4.enqueueStructuralMutation({ type: 'section.duplicate', section_id: Number(sectionCommandId) });
      } else if (evt.data.command === 'remove') {
        R4.enqueueStructuralMutation({ type: 'section.remove', section_id: Number(sectionCommandId) });
      } else if (evt.data.command === 'toggle') {
        R4.enqueueStructuralMutation({ type: 'section.toggle_active', section_id: Number(sectionCommandId) });
      } else if (evt.data.command === 'lock') {
        R4.enqueueStructuralMutation({ type: 'section.toggle_locked', section_id: Number(sectionCommandId) });
      }
      return;
    }
    if (type === 'sfb:blockCommand') {
      var blockCommandId = evt.data.sectionId;
      if (!blockCommandId) return;
      if (evt.data.command === 'up' || evt.data.command === 'down') {
        R4.enqueueStructuralMutation({
          type: 'section.move', section_id: Number(blockCommandId), direction: evt.data.command,
        });
      } else if (evt.data.command === 'remove') {
        R4.enqueueStructuralMutation({ type: 'section.remove', section_id: Number(blockCommandId) });
      }
    }
  });

  // ---- R4 Task 11 — Global Design (appearance/header/footer selection),
  // Undo/Redo, and Publish. Global Design edits go through the EXISTING
  // R4.enqueueMutation queue (same as every Section edit); Undo/Redo/
  // Publish are not shaped like a mutation, but still serialize behind
  // the SAME R4.queue — never a second/independent queue of their own.
  function closeGlobalDesign() {
    if (!globalDesignPanel) return;
    var wasOpen = !globalDesignPanel.hidden;
    globalDesignPanel.hidden = true;
    if (globalDesignToggle) globalDesignToggle.setAttribute('aria-expanded', 'false');
    if (shell) shell.dataset.r4GlobalDesignOpen = 'false';
    if (wasOpen) R4.emit('r4:global-closed');
  }

  function openGlobalDesign() {
    if (!globalDesignPanel) return;
    closeInspector();
    globalDesignPanel.hidden = false;
    if (globalDesignToggle) globalDesignToggle.setAttribute('aria-expanded', 'true');
    if (shell) shell.dataset.r4GlobalDesignOpen = 'true';
    R4.emit('r4:global-opened');
  }

  // The Studio top navigation («طراحی سراسری», #r4GlobalDesignToggle) is a
  // workspace-mode switch owned by the presentation layer; it calls these
  // two entry points, so ONE click reaches ONE open/close operation.
  R4.openGlobalDesign = openGlobalDesign;
  R4.closeGlobalDesign = closeGlobalDesign;
  R4.isGlobalDesignOpen = function () {
    return Boolean(globalDesignPanel && !globalDesignPanel.hidden);
  };

  var THEME_NONE_KEY = 'theme.none.v1';

  function applyTheme(componentKey) {
    var themeDraftId = Number(shell && shell.dataset.r4DraftId);
    if (!componentKey || !themeDraftId) return Promise.resolve();
    // No Theme -> canonical Clear (never a no-op selection with a
    // meaningless intensity; the server also normalizes, this keeps the wire
    // payload honest).
    var mutation;
    if (componentKey === THEME_NONE_KEY) {
      mutation = { type: 'theme.clear', draft_id: themeDraftId };
    } else {
      var intensitySelect = globalDesignPanel && globalDesignPanel.querySelector('[data-r4-theme-intensity]');
      mutation = {
        type: 'theme.apply',
        draft_id: themeDraftId,
        component_key: componentKey,
        intensity: intensitySelect ? intensitySelect.value : 'balanced',
      };
    }
    return R4.enqueueMutation(mutation).then(function (result) {
      if (result && result.ok) return refreshGlobalDesignAndPreview().then(function () { return result; });
      return result;
    });
  }

  var HEADER_PLACEMENT_REFUSALS = {
    header_placement_needs_stage: 'بالای صفحهٔ اصلی «بوم هدر و هیرو» نیست؛ هدر فقط به‌صورت مستقل نمایش داده می‌شود و چیزی تغییر نکرد.',
    header_placement_stage_hidden: 'بوم هدر و هیرو در بعضی دستگاه‌ها پنهان است؛ هدر یکپارچه فعال نشد تا سبد خرید همیشه در دسترس بماند.',
    section_locked: 'بوم هدر و هیرو قفل است؛ ابتدا قفل آن را باز کنید.',
    stale_revision: 'نسخهٔ طراحی در همین حین تغییر کرده؛ صفحه را تازه کنید و دوباره امتحان کنید.',
  };
  function applyHeaderPlacementMutation(button, mutation) {
    var box = button.closest('[data-r4-header-placement]');
    if (box) box.setAttribute('aria-busy', 'true');
    var wanted = button.getAttribute('data-placement') || mutation.placement || '';
    var isRecipe = mutation.type === 'header.apply_recipe';
    var say = function (text) {
      var status = globalDesignPanel && globalDesignPanel.querySelector('[data-r4-placement-status]');
      if (status) status.textContent = text;
    };
    return R4.enqueueMutation(mutation).then(function (result) {
      if (result && result.ok) {
        return refreshGlobalDesignAndPreview().then(function () {
          var fresh = globalDesignPanel && globalDesignPanel.querySelector('[data-r4-header-placement]');
          var mode = fresh ? fresh.getAttribute('data-mode') : '';
          if (isRecipe && wanted && mode !== wanted) say('مدل هدر اعمال شد؛ چون بالای صفحه «بوم هدر و هیرو» نیست، هدر مستقل نمایش داده می‌شود. با «بازگرداندن» برمی‌گردد.');
          else say('اعمال شد و در پیش‌نویس ذخیره شد. با «بازگرداندن» برمی‌گردد.');
        });
      }
      if (box) box.removeAttribute('aria-busy');
      say(HEADER_PLACEMENT_REFUSALS[result && result.code] || 'این تغییر انجام نشد؛ هیچ چیز ذخیره نشد.');
      return result;
    });
  }

  if (globalDesignPanel) {
    globalDesignPanel.addEventListener('click', function (evt) {
      if (evt.target.closest('[data-r4-global-design-close]')) closeGlobalDesign();

      // P5-W2 — reversible occasion Theme. A Theme change carries a component
      // selection AND a bounded intensity, plus an explicit Clear, so it needs
      // its own branch (the generic single-scalar data-r4-global-field handler
      // cannot express it). Every route goes through the ONE mutation boundary
      // (R4.enqueueMutation -> apply_mutation) exactly like every other edit.
      var themeApplyButton = evt.target.closest('[data-r4-theme-apply]');
      if (themeApplyButton) {
        applyTheme(themeApplyButton.getAttribute('data-r4-theme-apply'));
        return;
      }
      if (evt.target.closest('[data-r4-theme-clear]')) {
        applyTheme(THEME_NONE_KEY);
        return;
      }

      // R4 Task 7 (Batch 2) — one reset icon per appearance field, keyed
      // off the SAME ``data-r4-global-reset-field`` attribute value as the
      // field's own patch key (``appearance.reset_setting_to_baseline``'s
      // ``key`` param) — never a second per-field mapping to maintain.
      // One colour / region-colour override back to the selected palette's resolved value (``null`` clears just that
      // override server-side — see ``_apply_appearance_update``); every other override is left as the merchant set it.
      var resetColorBtn = evt.target.closest('[data-r4-global-color-reset]');
      if (resetColorBtn) {
        var resetParts = resetColorBtn.getAttribute('data-r4-global-color-reset').split(':');
        var resetPatch = {};
        resetPatch[resetParts[0]] = {};
        resetPatch[resetParts[0]][resetParts[1]] = null;
        R4.enqueueMutation({ type: 'appearance.update', patch: resetPatch }).then(function (result) {
          if (result && result.ok) refreshGlobalDesignAndPreview();
        });
        return;
      }
      // The explicit "clear all custom colours" action (never triggered by choosing a palette).
      if (evt.target.closest('[data-r4-global-colors-clear]')) {
        R4.enqueueMutation({ type: 'appearance.update', patch: { clear_global_color_overrides: true } }).then(function (result) {
          if (result && result.ok) refreshGlobalDesignAndPreview();
        });
        return;
      }
      var resetFieldBtn = evt.target.closest('[data-r4-global-reset-field]');
      if (resetFieldBtn) {
        R4.enqueueMutation({
          type: 'appearance.reset_setting_to_baseline',
          key: resetFieldBtn.getAttribute('data-r4-global-reset-field'),
        }).then(function (result) {
          if (result && result.ok) refreshGlobalDesignAndPreview();
        });
        return;
      }
      // Header placement / professional header recipe: Draft-only mutations through the one boundary; the panel and the preview are re-read from the
      // server afterwards (the server decides what was applied and what could not be), and the outcome is stated in plain words.
      var placementButton = evt.target.closest('[data-r4-placement]');
      if (placementButton) {
        applyHeaderPlacementMutation(placementButton, { type: 'header.set_placement', placement: placementButton.getAttribute('data-r4-placement') });
        return;
      }
      var recipeButton = evt.target.closest('[data-r4-apply-recipe]');
      if (recipeButton) {
        applyHeaderPlacementMutation(recipeButton, { type: 'header.apply_recipe', recipe_key: recipeButton.getAttribute('data-r4-apply-recipe') });
        return;
      }
      if (evt.target.closest('#r4ResetHeaderButton')) {
        R4.enqueueMutation({ type: 'header.reset_to_baseline' }).then(function (result) {
          if (result && result.ok) refreshGlobalDesignAndPreview();
        });
        return;
      }
      if (evt.target.closest('#r4ResetFooterButton')) {
        R4.enqueueMutation({ type: 'footer.reset_to_baseline' }).then(function (result) {
          if (result && result.ok) refreshGlobalDesignAndPreview();
        });
        return;
      }
      // R4 Task 7 (final-review fix, IMPORTANT-1) — MUST be delegated
      // (evt.target.closest, not a direct listener bound once at load):
      // #r4ResetStorefrontButton lives inside #r4GlobalDesign, whose
      // innerHTML refreshGlobalDesignAndPreview() replaces on every OTHER
      // successful Global Design edit above — a directly-bound listener
      // on the original node would silently stop firing after the very
      // first such edit. Reset-storefront REPLACES the Draft's identity
      // (like Discard/Publish), so it still needs its own confirm +
      // sendReplaceDraftAction + reload, unlike the in-place resets above.
      if (evt.target.closest('#r4ResetStorefrontButton')) {
        R4.confirm('کل ظاهر فروشگاه (همه‌یِ صفحاتِ پوشش‌داده‌شده، هدر، فوتر، ظاهر) به قالب بازنشانی می‌شود. ادامه می‌دهید؟').then(function (confirmed) {
          if (!confirmed) return;
          R4.queue = (R4.queue || Promise.resolve()).then(function () {
            return sendReplaceDraftAction('reset-storefront/');
          });
          R4.queue.then(function (result) {
            if (result && result.ok) window.location.reload();
          });
        });
      }
    });

    // Changing the intensity of the active occasion re-applies that SAME
    // occasion with the new intensity (one theme.apply mutation).
    globalDesignPanel.addEventListener('change', function (evt) {
      if (!evt.target.closest('[data-r4-theme-intensity]')) return;
      var activeTheme = globalDesignPanel.querySelector('[data-r4-theme-apply][aria-pressed="true"]');
      if (activeTheme) applyTheme(activeTheme.getAttribute('data-r4-theme-apply'));
    });

    // One delegated change handler — the mutation `type` and patch `key`
    // both come from data attributes already rendered by the server
    // (section_registry/appearance_registry/global_region_registry), so
    // Product/appearance/header/footer never need their own JS branch.
    globalDesignPanel.addEventListener('change', function (evt) {
      // Header/footer geometry colour (palette role | custom hex | automatic): one partial geometry patch.
      var geometryColor = evt.target.closest('[data-r4-color-control][data-r4-global-geometry-key]');
      if (geometryColor) {
        var colorGroup = geometryColor.closest('[data-r4-global-mutation]');
        if (!colorGroup) return;
        var colorPatch = { geometry: {} };
        colorPatch.geometry[geometryColor.getAttribute('data-r4-global-geometry-key')] = readSemanticColorControl(geometryColor);
        R4.enqueueMutation({ type: colorGroup.getAttribute('data-r4-global-mutation'), patch: colorPatch }).then(function (result) {
          if (result && result.ok) refreshGlobalDesignAndPreview();
        });
        return;
      }
      var field = evt.target.closest('[data-r4-global-field]');
      if (!field) return;
      var group = field.closest('[data-r4-global-mutation]');
      if (!group) return;
      var key = field.getAttribute('data-r4-global-field');
      // Pre-Task-10 remediation — a checkbox's own ``.value`` is always the
      // string "on" regardless of checked state; every new boolean toggle
      // field (header/footer show_*, sticky, announcement_enabled/
      // show_phone, card_image_crossfade/zoom) needs the real ``.checked``
      // state instead, exactly like the section Inspector's own generic
      // boolean field handling.
      var value = field.type === 'checkbox' ? field.checked : field.value;
      if (key === 'palette_slug' && value === '') value = null;
      var patch = {};
      // Pre-Task-10 remediation — color_overrides/theme_overrides are
      // compound (dict-shaped) appearance_config keys: one color/theme
      // input still fires exactly one change event, but must post a
      // ONE-KEY PARTIAL patch of the dict (never the whole 8-key set),
      // matching ``_apply_appearance_update``'s merge-onto-current
      // semantics server-side.
      if (key === 'geometry') {
        var geometryKey = field.getAttribute('data-r4-global-geometry-key');
        if (!geometryKey) return;
        var geometryNested = {};
        geometryNested[geometryKey] = value;
        patch.geometry = geometryNested;
      } else if (key === 'page_surfaces') {
        var surfaceKey = field.getAttribute('data-r4-page-surface-key');
        if (!surfaceKey) return;
        patch.page_surfaces = { [surfaceKey]: value };
      } else if (key === 'color_overrides' || key === 'theme_overrides') {
        var subKeyAttr = key === 'color_overrides' ? 'data-r4-global-color-key' : 'data-r4-global-theme-key';
        var subKey = field.getAttribute(subKeyAttr);
        if (!subKey) return;
        var nested = {};
        nested[subKey] = value;
        patch[key] = nested;
      } else {
        patch[key] = value;
      }
      R4.enqueueMutation({
        type: group.getAttribute('data-r4-global-mutation'),
        patch: patch,
      }).then(function (result) {
        if (result && result.ok) refreshGlobalDesignAndPreview();
      });
    });

    // Pre-Task-10 final remediation (Gap 1) — header announcement_links/
    // extra_blocks and footer extra_blocks repeaters: distinct
    // ``data-r4-global-repeater-field`` (not ``data-r4-global-field``) so a
    // row's own subfield inputs never get misread by the generic single-
    // scalar-field listener above, exactly like the Inspector's own
    // exclusion of fieldType 'repeater' from its generic listener.
    globalDesignPanel.addEventListener('click', function (evt) {
      var addButton = evt.target.closest('[data-r4-repeater-add]');
      if (addButton) {
        var addWrapper = addButton.closest('[data-r4-global-repeater-field]');
        if (addWrapper) addRepeaterRow(addWrapper);
        return;
      }
      var removeButton = evt.target.closest('[data-r4-repeater-remove]');
      if (removeButton) {
        var removeWrapper = removeButton.closest('[data-r4-global-repeater-field]');
        var removeRow = removeButton.closest('[data-r4-repeater-row]');
        if (removeWrapper && removeRow) {
          removeRow.remove();
          patchGlobalRepeaterField(removeWrapper);
        }
        return;
      }
      var moveUpButton = evt.target.closest('[data-r4-repeater-move-up]');
      if (moveUpButton) {
        var moveUpWrapper = moveUpButton.closest('[data-r4-global-repeater-field]');
        var moveUpRow = moveUpButton.closest('[data-r4-repeater-row]');
        var prevRow = moveUpRow && moveUpRow.previousElementSibling;
        if (moveUpWrapper && moveUpRow && prevRow) {
          moveUpRow.parentNode.insertBefore(moveUpRow, prevRow);
          patchGlobalRepeaterField(moveUpWrapper);
        }
        return;
      }
      var moveDownButton = evt.target.closest('[data-r4-repeater-move-down]');
      if (moveDownButton) {
        var moveDownWrapper = moveDownButton.closest('[data-r4-global-repeater-field]');
        var moveDownRow = moveDownButton.closest('[data-r4-repeater-row]');
        var nextRow = moveDownRow && moveDownRow.nextElementSibling;
        if (moveDownWrapper && moveDownRow && nextRow) {
          moveDownRow.parentNode.insertBefore(nextRow, moveDownRow);
          patchGlobalRepeaterField(moveDownWrapper);
        }
        return;
      }
    });

    globalDesignPanel.addEventListener('change', function (evt) {
      var repeaterWrapper = evt.target.closest('[data-r4-global-repeater-field]');
      if (repeaterWrapper && evt.target.closest('[data-r4-repeater-subfield]')) {
        patchGlobalRepeaterField(repeaterWrapper);
      }
    });

    // Pre-Task-10 final remediation (Gap 1) — header/footer responsive
    // hide-on-tablet/hide-on-mobile per-component toggles: a distinct
    // ``data-r4-global-responsive-toggle`` marker (not ``data-r4-global-
    // field``) because ONE checkbox only ever carries ONE of the two
    // ``responsive[key]`` sub-props — the server merges it onto the
    // CURRENT stored value (``_merge_shell_responsive_patch``), exactly
    // like color_overrides/theme_overrides' own one-key partial merge
    // above, so toggling tablet visibility can never silently reset the
    // sibling mobile visibility prop back to its default.
    globalDesignPanel.addEventListener('change', function (evt) {
      var responsiveToggle = evt.target.closest('[data-r4-global-responsive-toggle]');
      if (!responsiveToggle) return;
      var responsiveGroup = responsiveToggle.closest('[data-r4-global-mutation]');
      if (!responsiveGroup) return;
      var responsiveKey = responsiveToggle.getAttribute('data-r4-global-responsive-key');
      var responsiveProp = responsiveToggle.getAttribute('data-r4-global-responsive-prop');
      if (!responsiveKey || !responsiveProp) return;
      var nestedProp = {};
      nestedProp[responsiveProp] = responsiveToggle.checked;
      var responsivePatch = {};
      responsivePatch[responsiveKey] = nestedProp;
      R4.enqueueMutation({
        type: responsiveGroup.getAttribute('data-r4-global-mutation'),
        patch: { responsive: responsivePatch },
      }).then(function (result) {
        if (result && result.ok) refreshGlobalDesignAndPreview();
      });
    });
  }

  // Same "GET the R4 editor + DOMParser + swap one element's innerHTML"
  // technique Task 8's refreshStructureAndPreview() already established —
  // reused here for the Global Design panel's own server-authoritative
  // read projection (e.g. a Template switch resetting font/type_scale).
  function refreshGlobalDesignAndPreview() {
    reloadPreviewFrame();
    if (!globalDesignPanel) return Promise.resolve();
    return fetch(window.location.href, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) { return response.text(); })
      .then(function (html) {
        var freshDoc = new DOMParser().parseFromString(html, 'text/html');
        var freshPanel = freshDoc.getElementById('r4GlobalDesign');
        if (freshPanel) globalDesignPanel.innerHTML = freshPanel.innerHTML;
        R4.emit('r4:global-refreshed', { doc: freshDoc });
      })
      .catch(function () {
        // The mutation itself already succeeded — a failed read-side
        // refresh just leaves the panel showing its pre-change values
        // until the merchant's next action.
      });
  }

  R4.refreshGlobalDesignAndPreview = refreshGlobalDesignAndPreview;

  // Media-publish-dirty final hardening — a pure preview-only reload,
  // reusing the exact same #r4PreviewFrame idiom used throughout this file
  // (refreshStructureAndPreview/refreshGlobalDesignAndPreview/undo/redo/
  // publish/discard) with no read-side panel refresh of its own, so callers
  // that only need the Draft Preview iframe to reflect a real section-media
  // write (see r4_studio.js's r4:media-changed listener) don't have to
  // reach for a heavier function or stand up a second preview authority.
  R4.refreshPreview = function () {
    reloadPreviewFrame();
  };

  // ---- Final-QA Defect 1 fix — resync R4's own outer optimistic-concurrency
  // cursor (R4.revision) after a Design Lab restart observes a NEWER
  // committed Draft revision than the outer editor currently holds (e.g. a
  // real mutation landed elsewhere while the experiment was open). Design
  // Lab's own candidate is already correctly bound to that newer revision
  // (server-authoritative `action=reset` response) — the bug was that
  // R4.revision, which EVERY canonical mutation (including the Apply this
  // restart leads to) stamps its outer `/mutate/` envelope with, was never
  // told about it, so a legitimate post-restart Apply was wrongly rejected
  // as stale (409).
  //
  // This deliberately does NOT do `R4.revision = freshRevision` in
  // isolation: that would let the number outrun the rest of the editor's
  // own visible state (Structure/Global Design panels), which are still
  // rendering the OLD revision's DOM — a subsequent, unrelated mutation
  // built from that stale DOM would then be wrongly ACCEPTED by the server
  // (it would carry a now-"correct" revision number) even though the
  // merchant's screen does not reflect what actually changed. So the
  // revision is only ever adopted from a genuine fresh read of the SAME
  // canonical editor page every other successful mutation already
  // refreshes from (`refreshStructureAndPreview` / `refreshGlobalDesignAndPreview`
  // above) — never a bare number copy — and only when a fresh value has
  // actually been confirmed to differ from what R4 currently holds.
  //
  // Correction — identity, not just revision: the fresh canonical read also
  // carries the CURRENT Draft's own id (`data-r4-draft-id`). A Draft is not
  // only edited, it can be REPLACED wholesale by a lifecycle operation in
  // another tab (Publish archives it and opens a new draft; Discard/most
  // reset actions do the same) while this tab's Design Lab experiment is
  // open. If that happened, the fresh revision number belongs to a
  // DIFFERENT Draft than the one this tab's Structure/Global-Design DOM,
  // Design Lab candidate and every other client-side authority still
  // reflect — pairing `R4.revision = <new Draft's revision>` with the OLD
  // `shell.dataset.r4DraftId` would be internally inconsistent and unsafe
  // (a subsequent mutation could target the wrong Draft's id while carrying
  // the new Draft's revision number). When the fresh read's Draft id
  // differs from (or cannot be compared against) the one this tab currently
  // holds, the only safe recovery is a full page reload: it re-derives
  // EVERY client-side authority — R4.revision, the Draft id, Structure,
  // Global Design, Design Lab, Undo/Redo — from the replacement Draft in
  // one shot, never silently rebasing old state onto it. The Draft id is
  // read only from this same fresh canonical GET, never from a Design Lab
  // token (a token's `draft_id`/`base_revision` are themselves just a
  // signed echo of whatever Draft existed when the candidate was
  // generated — never trusted as current-state authority).
  //
  // Correction 2 — equal revision numbers are NOT proof of unchanged
  // identity: a replacement Draft can start at the SAME numeric revision
  // the old one was at (e.g. both at 0). Short-circuiting here whenever
  // `confirmedFreshRevision === R4.revision` would skip the fresh read —
  // and therefore the Draft-id check above — precisely in that case,
  // silently leaving the OLD Draft id paired with a client state that now
  // (coincidentally) looks "already correct". So the ONLY thing that may
  // skip the fresh canonical read is an outright invalid input; whenever
  // Design Lab hands this a real revision number, the read (and the
  // identity check inside it) always happens, whether or not the number
  // itself has changed.
  function resyncEditorRevisionFromServer(confirmedFreshRevision) {
    if (typeof confirmedFreshRevision !== 'number') {
      return Promise.resolve();
    }
    return fetch(window.location.href, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) { return response.text(); })
      .then(function (html) {
        var freshDoc = new DOMParser().parseFromString(html, 'text/html');
        var freshShell = freshDoc.querySelector('[data-r4-shell]');
        var serverRevision = freshShell ? Number(freshShell.dataset.editRevision) : NaN;
        var freshDraftId = freshShell ? Number(freshShell.dataset.r4DraftId) : NaN;
        var currentDraftId = shell ? Number(shell.dataset.r4DraftId) : NaN;
        // The freshly-fetched page is the true canonical resync point — it
        // is what makes the revision bump SAFE to adopt (the rest of the
        // editor's DOM is resynced in the same breath, never left behind).
        if (!freshShell || Number.isNaN(serverRevision)) return;
        if (
          Number.isNaN(currentDraftId) ||
          Number.isNaN(freshDraftId) ||
          freshDraftId !== currentDraftId
        ) {
          // The canonical Draft identity itself changed underneath this
          // tab (or could not be confirmed unchanged) — never merge the new
          // revision into the old Draft's client workspace. Reload is the
          // whole-editor-safe recovery; nothing further in this chain must
          // run against the now-superseded state, so this promise is left
          // deliberately unsettled.
          window.location.reload();
          return new Promise(function () {});
        }
        // Same Draft id, confirmed by this fresh read — the ONLY thing that
        // ever proves identity is unchanged. Adopt the server state below
        // even when `serverRevision` happens to equal what R4 already held
        // (that equality was never the safety check; the id comparison
        // above was).
        if (structurePanel) {
          var freshStructure = freshDoc.getElementById('r4Structure');
          // never swap in an empty / error shell: the structure list must stay available for the drawer
        if (freshStructure && freshStructure.querySelector('[data-rs-structure-scroll]')) structurePanel.innerHTML = freshStructure.innerHTML;
        }
        if (globalDesignPanel) {
          var freshGlobal = freshDoc.getElementById('r4GlobalDesign');
          if (freshGlobal) globalDesignPanel.innerHTML = freshGlobal.innerHTML;
        }
        R4.revision = serverRevision;
        if (shell) shell.dataset.editRevision = String(R4.revision);
        reloadPreviewFrame();
        R4.emit('r4:structure-refreshed');
        R4.emit('r4:global-refreshed', { doc: freshDoc });
      })
      .catch(function () {
        // A failed read-side refresh must NOT silently adopt an unconfirmed
        // number — R4.revision stays exactly as it was; the next real
        // mutation attempt (or a manual reload) re-establishes it safely.
      });
  }

  // ---- Undo/Redo: a dedicated command sender (not a `mutation` payload)
  // that still updates R4.revision/save-state/conflict exactly like
  // R4.sendMutation, and is still serialized behind the SAME R4.queue.
  function sendHistoryCommand(command) {
    if (R4.conflict) return Promise.resolve();
    setSaveState('saving');
    var url = new URL('history/', window.location.href);
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
      body: JSON.stringify({ base_revision: R4.revision, command: command, draft_id: Number(shell.dataset.r4DraftId) || null }),
    })
      .then(function (response) {
        return response.json().then(function (body) {
          return { status: response.status, body: body };
        });
      })
      .then(function (result) {
        if (result.status === 200 && result.body && result.body.ok) {
          R4.revision = result.body.new_revision;
          if (shell) shell.dataset.editRevision = String(R4.revision);
          setSaveState('saved');
          return result.body;
        }
        if (result.status === 409) {
          R4.conflict = true;
          setSaveState('conflict');
          showConflictBanner();
          return result.body;
        }
        setSaveState('error');
        return result.body;
      })
      .catch(function () {
        setSaveState('error');
      });
  }

  function runHistoryCommand(command) {
    R4.queue = (R4.queue || Promise.resolve()).then(function () {
      return sendHistoryCommand(command);
    });
    return R4.queue.then(function (result) {
      R4.emit('r4:history', { command: command, result: result || null });
      // A restored Draft may change sections/containers/appearance/
      // header/footer all at once — a full reload is the deliberate,
      // non-fragile choice (Task 11 Section 21), never a partial
      // fake re-render of a whole restored Draft.
      if (result && result.ok && result.changed) window.location.reload();
      return result;
    });
  }
  R4.undo = function () { return runHistoryCommand('undo'); };
  R4.redo = function () { return runHistoryCommand('redo'); };

  if (undoButton) {
    undoButton.addEventListener('click', function () { R4.undo(); });
  }

  if (redoButton) {
    redoButton.addEventListener('click', function () { R4.redo(); });
  }

  // ---- Publish/Discard/Reset-page/Reset-storefront: all four REPLACE the
  // Draft's identity (a new/deleted version, never an in-place edit), so
  // none of them go through R4.enqueueStructuralMutation's "refresh in
  // place" contract — each shares this ONE fetch shape (same queue, same
  // current R4.revision, same conflict/error handling), and the caller
  // reloads the whole page on success, exactly like Undo/Redo already do
  // for the same reason (Section 21).
  // A server refusal that names its cause (stable ``code`` + Persian ``message``,
  // e.g. locked sections / confirmation required) is NOT a failed save: the
  // server mutated nothing. Show the precise reason and keep the saved state,
  // instead of the generic "save incomplete" failure.
  function reportKnownRefusal(body, options) {
    R4.lastRefusal = body;
    setSaveState('saved');
    if (options && options.silent) return;
    var text = body.message || '';
    if (body.locked_sections && body.locked_sections.length) {
      text += ' (' + Number(body.locked_sections.length).toLocaleString('fa-IR') + ' بخش قفل‌شده)';
    }
    if (typeof R4.notify === 'function') R4.notify(text);
  }

  function sendReplaceDraftAction(pathSegment, extraBody, options) {
    if (R4.conflict) return Promise.resolve();
    setSaveState('saving');
    var url = new URL(pathSegment, window.location.href);
    var body = Object.assign({ base_revision: R4.revision }, extraBody || {});
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
      body: JSON.stringify(body),
    })
      .then(function (response) {
        return response.json().then(function (responseBody) {
          return { status: response.status, body: responseBody };
        });
      })
      .then(function (result) {
        if (result.status === 200 && result.body && result.body.ok) {
          setSaveState('saved');
          return result.body;
        }
        if (result.status === 409) {
          R4.conflict = true;
          setSaveState('conflict');
          showConflictBanner();
          return result.body;
        }
        if (result.status === 400 && result.body && result.body.code && result.body.message) {
          reportKnownRefusal(result.body, options);
          return result.body;
        }
        setSaveState('error');
        return result.body;
      })
      .catch(function () {
        setSaveState('error');
      });
  }

  function sendPublish() {
    return sendReplaceDraftAction('publish/', { draft_id: Number(shell.dataset.r4DraftId) || null });
  }

  // Identity-replacing actions reload the workspace; a one-shot query flag
  // (read and removed by the Studio on load) only lets it announce what
  // happened. Nothing is stored anywhere.
  function reloadWithNotice(notice) {
    var next = new URL(window.location.href);
    next.searchParams.set('studio_notice', notice);
    window.location.replace(next.pathname + next.search);
  }

  // #r4PublishButton opens the Studio's publish confirmation; its confirm
  // button calls R4.publish() — ONE click path, ONE publish operation.
  R4.publish = function () {
    R4.queue = (R4.queue || Promise.resolve()).then(function () {
      return sendPublish();
    });
    return R4.queue.then(function (result) {
      // A successful Publish must not continue editing the now-Published
      // Draft — reload so the normal R4 GET resolves/creates the NEXT
      // Draft through the existing layout_service.get_or_create_draft
      // lifecycle (never manually cloned/created here). The query flag
      // only lets the reloaded workspace announce the result.
      if (result && result.ok) reloadWithNotice('published');
      return result;
    });
  };

  R4.discard = function () {
    R4.queue = (R4.queue || Promise.resolve()).then(function () {
      return sendReplaceDraftAction('discard/');
    });
    return R4.queue.then(function (result) {
      if (result && result.ok) reloadWithNotice('discarded');
      return result;
    });
  };

  // Content-preserving Ready Template switch (preset_service.
  // switch_template_preserving_content) REPLACES the Draft's identity, so it
  // uses the same replace-draft request + reload, never an in-place
  // R4.enqueueMutation. The exact key + version come from the server-rendered
  // template catalog the merchant picked from.
  R4.switchTemplate = function (templateKey, templateVersion, flags) {
    if (!templateKey || !templateVersion) return Promise.resolve();
    flags = flags || {};
    R4.queue = (R4.queue || Promise.resolve()).then(function () {
      // Explicit selection = EXACT replacement of the covered pages. The server
      // refuses (with a precise code) unless the merchant confirmed, and unless
      // locked sections were separately authorised; the previous design is kept
      // as a restorable version before anything is replaced.
      return sendReplaceDraftAction('switch-template/', {
        template_key: templateKey,
        template_version: String(templateVersion),
        confirm_replace: flags.confirm_replace === true,
        allow_locked: flags.allow_locked === true,
      }, { silent: true });
    });
    return R4.queue.then(function (result) {
      if (result && result.ok) reloadWithNotice('template');
      return result;
    });
  };

  // Pre-Task-10 remediation (R4 live cutover) — the dashboard nav's
  // ``?panel=appearance``/``?panel=header``/``?panel=footer`` deep links
  // (base_admin.html, unchanged by the cutover) now point at R4 instead of
  // the legacy editor; open the Global Design panel automatically so that
  // link still lands the merchant on the right screen instead of the bare
  // Preview.
  if (globalDesignPanel) {
    var deepLinkPanel = new URLSearchParams(window.location.search).get('panel');
    if (deepLinkPanel === 'appearance' || deepLinkPanel === 'header' || deepLinkPanel === 'footer') {
      openGlobalDesign();
    }
  }

  // ---- The ONE preview surface. #r4PreviewFrame normally renders the
  // editable Draft; a Design Lab candidate (?design_lab=<token>) or a Ready
  // Template live preview (non-destructive, ?data=merchant) is shown by
  // pointing the SAME iframe at that existing read-only route — never a
  // second iframe, never inline HTML documents, never a client-side renderer. Only the Draft
  // surface is interactive (its section clicks open the Inspector).
  R4.previewInteractive = true;
  R4.showPreview = function (url, options) {
    if (!previewFrame) return;
    var draftSrc = previewFrame.getAttribute('data-rs-draft-src') || previewFrame.getAttribute('src');
    var next = url || draftSrc;
    R4.previewInteractive = !url;
    previewFrame.setAttribute('data-rastisi-state', (options && options.state) || (url ? 'preview' : 'draft'));
    if (previewFrame.getAttribute('src') !== next) reloadPreviewFrame(next);
    else if (options && options.reload && previewFrame.contentWindow) reloadPreviewFrame();
  };

  // ---- Phase 5 Task 4C — device preview (Desktop / Tablet / Mobile) + zoom.
  // The SAME #r4PreviewFrame iframe is rendered at the real device pixel
  // width and CSS-transform-scaled to fit the canvas (the approved Studio's
  // scalePreview rule) — it reuses the one existing preview surface, never a
  // second one. UI-only state (device, zoom) held in memory only: never
  // persisted to Store/Draft/browser storage, never sent through the queue.
  if (deviceSwitcher && previewFrame && previewCanvas) {
    var presets = deviceSwitcher.querySelector('[data-r4-device-preset]');
    var zoomFit = deviceSwitcher.querySelector('[data-r4-zoom-fit]');
    var gridToggle = deviceSwitcher.querySelector('[data-r4-v4-grid-toggle]');
    var grid = previewCanvas.querySelector('[data-r4-v4-grid]');
    if (gridToggle && grid) {
      gridToggle.addEventListener('click', function () {
        grid.hidden = !grid.hidden;
        gridToggle.setAttribute('aria-pressed', String(!grid.hidden));
      });
    }
    var currentPreset = presets ? presets.value : 'desktop';
    var currentDevice = 'desktop';
    var currentZoom = presets ? 0.75 : 'width';
    var stageCanvas = previewCanvas.closest('.canvas') || previewCanvas.parentElement;
    var browserChrome = stageCanvas ? stageCanvas.querySelector('.browser-chrome') : null;
    var artboardWidth = browserChrome?.querySelector('[data-r4-artboard-width]');

    function deviceWidth(device) {
      var widths = {
        laptop: 1024,
        compact: 360,
        desktop: parseInt(previewFrame.dataset.desktopViewportWidth, 10) || 1440,
        tablet: parseInt(previewFrame.dataset.tabletViewportWidth, 10) || 768,
        mobile: parseInt(previewFrame.dataset.mobileViewportWidth, 10) || 390,
      };
      return widths[device] || widths.desktop;
    }

    function syncPreviewViewport() {
      var requestedWidth = deviceWidth(currentPreset);
      var available = stageCanvas ? stageCanvas.clientWidth : previewCanvas.clientWidth;
      if (!available) return;
      var scale = Math.min(1, available / requestedWidth);
      if (presets || currentDevice === 'desktop') {
        if (currentZoom === 'overview') scale = Math.min(scale, previewCanvas.clientHeight / 980);
        else if (currentZoom !== 'width') scale = Math.min(scale, Number(currentZoom) || 1);
      }
      var displayWidth = requestedWidth * scale;
      previewCanvas.style.maxWidth = displayWidth + 'px';
      if (browserChrome) browserChrome.style.maxWidth = displayWidth + 'px';
      if (artboardWidth) {
        artboardWidth.textContent = requestedWidth + 'px';
        browserChrome.style.setProperty('--r4-artboard-scale', scale);
      }
      previewFrame.style.width = requestedWidth + 'px';
      previewFrame.style.height = (previewCanvas.clientHeight / scale) + 'px';
      previewFrame.style.transform = 'scale(' + scale + ')';
      if (zoomFit) zoomFit.textContent = Math.round(scale * 100).toLocaleString('fa-IR') + '٪';
    }
    R4.syncPreviewViewport = syncPreviewViewport;

    function setDevice(device) {
      if (!['desktop', 'tablet', 'mobile'].includes(device) &&
          !(presets && ['laptop', 'compact'].includes(device))) return;
      currentPreset = device;
      currentDevice = device === 'laptop' ? 'desktop' : device === 'compact' ? 'mobile' : device;
      if (presets) presets.value = currentPreset;
      previewCanvas.setAttribute('data-r4-device', currentDevice);
      if (shell) shell.dataset.rsDevice = currentDevice;
      deviceSwitcher.querySelectorAll('[data-r4-device]').forEach(function (btn) {
        var active = btn.getAttribute('data-r4-device') === device;
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.classList.toggle('active', active);
      });
      syncPreviewViewport();
      R4.emit('r4:device', { device: currentDevice, width: deviceWidth(currentPreset) });
    }
    R4.setDevice = setDevice;
    R4.getDevice = function () { return currentDevice; };
    R4.setZoom = function (zoom) {
      currentZoom = zoom || 'width';
      syncPreviewViewport();
    };

    deviceSwitcher.addEventListener('click', function (evt) {
      var btn = evt.target.closest('[data-r4-device]');
      if (!btn) return;
      setDevice(btn.getAttribute('data-r4-device'));
    });

    if (presets) {
      presets.addEventListener('change', function () { setDevice(presets.value); });
      zoomFit.addEventListener('click', function () { R4.setZoom('width'); });
      deviceSwitcher.querySelectorAll('[data-r4-zoom-step]').forEach(function (button) {
        button.addEventListener('click', function () {
          var scale = previewFrame.getBoundingClientRect().width / deviceWidth(currentPreset);
          var next = Math.round(scale * 100 + Number(button.dataset.r4ZoomStep) * 10) / 100;
          R4.setZoom(Math.max(0.35, Math.min(1, next)));
        });
      });
    }
    if (window.ResizeObserver) {
      new ResizeObserver(function () { syncPreviewViewport(); }).observe(stageCanvas || previewCanvas);
    }
    window.addEventListener('resize', syncPreviewViewport);
    syncPreviewViewport();
  }

  // ---- P5-W3 — Design Lab / Random Mix (Studio experiment dock).
  // Transient experimentation surface. Candidates are computed SERVER-SIDE
  // (design_lab_service via the read-only /design-lab/ endpoint) and
  // previewed in the SAME #r4PreviewFrame iframe through the EXISTING
  // storefront_preview ?design_lab=<token> route. Nothing is saved until an
  // explicit Apply, which enqueues the ONE canonical
  // design_lab.apply_candidate mutation through the SAME R4.enqueueMutation
  // queue as every other edit. The client holds only the opaque signed
  // tokens + the transient locked-family set — no seed, no manifest, no
  // browser storage. The Studio layer renders this state; it never calls the
  // endpoint itself.
  (function initDesignLab() {
    if (!shell) return;
    var FAMILY_COUNT = 7;
    var DL = {
      active: false,
      busy: false,
      status: 'idle',          // idle | preview | generating | comparing | applying | stale | error
      error: null,             // last controlled error code
      token: null,             // opaque candidate token (server-issued)
      baseToken: null,         // token of the fixed experiment Base (candidate == Base)
      draftId: Number(shell.dataset.r4DraftId) || null,
      baseRevision: null,
      locked: [],              // transient locked family keys
      diffs: [],
      candidateLabels: {},
      baseLabels: {},
      compareBase: false,
    };

    function panel() { return document.querySelector('[data-r4-design-lab-panel]'); }

    function snapshot() {
      return {
        active: DL.active,
        busy: DL.busy,
        status: DL.status,
        error: DL.error,
        locked: DL.locked.slice(),
        diffs: DL.diffs.slice(),
        candidateLabels: Object.assign({}, DL.candidateLabels),
        baseLabels: Object.assign({}, DL.baseLabels),
        compareBase: DL.compareBase,
        stale: DL.status === 'stale',
        canApply: DL.active && !DL.busy && DL.status !== 'stale' && Boolean(DL.token) && DL.diffs.length > 0,
      };
    }

    function announce(extra) {
      var state = snapshot();
      var p = panel();
      if (p) p.setAttribute('data-rastisi-state', DL.active ? DL.status : 'idle');
      var applyButton = p && p.querySelector('[data-r4-design-lab-apply]');
      if (applyButton) applyButton.disabled = !state.canApply;
      R4.emit('r4:lab', Object.assign(state, extra || {}));
    }

    function tokenPreviewUrl(token) {
      var draftSrc = previewFrame ? (previewFrame.getAttribute('data-rs-draft-src') || previewFrame.getAttribute('src')) : '';
      var url = new URL(draftSrc, window.location.href);
      url.searchParams.set('page', shell.dataset.r4PageType || 'home');
      url.searchParams.set('design_lab', token);
      return url.pathname + url.search;
    }

    // Preview the Base or the current candidate in the EXISTING iframe.
    function syncLabPreview() {
      if (!DL.active) { R4.showPreview(null); return; }
      var token = DL.compareBase ? (DL.baseToken || DL.token) : DL.token;
      if (token) R4.showPreview(tokenPreviewUrl(token), { state: DL.compareBase ? 'base' : DL.status });
    }

    function adopt(body) {
      DL.token = body.token;
      DL.draftId = body.draft_id || DL.draftId;
      DL.baseRevision = body.base_revision;
      DL.diffs = body.diffs || [];
      DL.candidateLabels = body.candidate_labels || {};
      DL.baseLabels = body.base_labels || {};
    }

    function callDesignLab(action, extra, status) {
      var p = panel();
      if (!p || DL.busy) return Promise.resolve(null);
      var url = p.getAttribute('data-r4-design-lab-url');
      var body = {
        action: action,
        candidate_token: action === 'reset' ? null : DL.token,
        locked_families: DL.locked.slice(),
      };
      if (extra) Object.keys(extra).forEach(function (k) { body[k] = extra[k]; });
      DL.busy = true;
      DL.status = status || 'generating';
      DL.error = null;
      announce();
      return fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
        body: JSON.stringify(body),
      })
        .then(function (r) { return r.json().then(function (b) { return { status: r.status, body: b }; }); })
        .then(function (result) {
          DL.busy = false;
          if (result.status === 200 && result.body && result.body.ok) {
            adopt(result.body);
            DL.status = 'preview';
            DL.compareBase = false;
            return result.body;
          }
          DL.status = 'error';
          DL.error = (result.body && result.body.code) || 'request_failed';
          return null;
        })
        .catch(function () {
          DL.busy = false;
          DL.status = 'error';
          DL.error = 'network';
          return null;
        })
        .then(function (resultBody) {
          syncLabPreview();
          announce({ action: action, ok: Boolean(resultBody) });
          return resultBody;
        });
    }

    function begin() {
      // A fresh experiment always starts from the CURRENT committed Draft;
      // its first token is both the candidate and the fixed Base.
      DL.token = null;
      DL.baseToken = null;
      DL.locked = [];
      DL.diffs = [];
      DL.compareBase = false;
      DL.active = true;
      return callDesignLab('reset', null, 'generating').then(function (body) {
        if (body) {
          DL.baseToken = body.token;
          // Final-QA Defect 1 fix: a (re)start can observe a newer
          // committed revision than R4 currently holds — resync it (and the
          // rest of the editor's own visible state) from a genuine fresh
          // read before announcing, so the Apply this restart leads to is
          // stamped with the same revision the restarted candidate itself
          // is bound to, never a stale client-cached one.
          return resyncEditorRevisionFromServer(body.base_revision).then(function () {
            announce();
            return body;
          });
        }
        DL.active = Boolean(DL.token);
        announce();
        return body;
      });
    }

    function exit() {
      DL.active = false;
      DL.busy = false;
      DL.status = 'idle';
      DL.error = null;
      DL.token = null;
      DL.baseToken = null;
      DL.locked = [];
      DL.diffs = [];
      DL.candidateLabels = {};
      DL.baseLabels = {};
      DL.compareBase = false;
      R4.showPreview(null);
      announce();
    }

    // Apply: server-side materialise the canonical mutation from the current
    // signed token (which carries the candidate's generation revision), then
    // enqueue it through the SAME single mutation queue as every edit. The
    // /design-lab/ apply_payload preflight rejects a stale candidate (HTTP 409,
    // code=stale_candidate) BEFORE any mutation is produced; the canonical
    // mutate endpoint remains the final transactional stale-write enforcement.
    // A stale experiment is never rebased: the merchant restarts it.
    function applyCandidate() {
      var p = panel();
      if (!p || !DL.token || !DL.draftId || DL.busy || DL.status === 'stale') return Promise.resolve(null);
      var url = p.getAttribute('data-r4-design-lab-url');
      DL.busy = true;
      DL.status = 'applying';
      announce();
      function fail(status, code) {
        DL.busy = false;
        DL.status = status;
        DL.error = code;
        announce({ action: 'apply', ok: false });
        return null;
      }
      return fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
        body: JSON.stringify({ action: 'apply_payload', candidate_token: DL.token }),
      })
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (res) {
          var body = res.body;
          if (res.status === 409 && body && body.code === 'stale_candidate') return fail('stale', 'stale_candidate');
          if (!body || !body.ok || !body.mutation) return fail('error', (body && body.code) || 'apply_failed');
          return R4.enqueueMutation(body.mutation).then(function (result) {
            if (result && result.ok) {
              // The transient experiment is gone the instant the canonical
              // mutation succeeds; success is announced only once the fresh
              // committed Global Design DOM is installed.
              exit();
              return refreshGlobalDesignAndPreview().then(function () {
                R4.emit('r4:lab-applied', { revision: R4.revision });
                return result;
              });
            }
            if (result && result.code === 'stale_revision') return fail('stale', 'stale_revision');
            return fail('error', (result && result.code) || 'apply_failed');
          });
        })
        .catch(function () { return fail('error', 'network'); });
    }

    R4.lab = {
      state: snapshot,
      isActive: function () { return DL.active; },
      start: begin,
      // Stale experiment: discard the old token and start again from the
      // newest Draft (never a silent rebase of the old candidate).
      restart: begin,
      exit: exit,
      randomMix: function () {
        if (!DL.active) return Promise.resolve(null);
        if (DL.locked.length >= FAMILY_COUNT) {
          announce({ notice: 'all_locked' });
          return Promise.resolve(null);
        }
        return callDesignLab('random_mix');
      },
      randomizeFamily: function (family) {
        if (!DL.active || DL.locked.indexOf(family) !== -1) return Promise.resolve(null);
        return callDesignLab('randomize_one', { family: family });
      },
      toggleLock: function (family) {
        if (!DL.active || DL.busy || !family) return;
        var at = DL.locked.indexOf(family);
        if (at === -1) DL.locked.push(family);
        else DL.locked.splice(at, 1);
        announce();
      },
      setTheme: function (componentKey, intensity) {
        if (!DL.active) return Promise.resolve(null);
        return callDesignLab('set_theme', { theme_component_key: componentKey, intensity: intensity });
      },
      removeTheme: function () {
        if (!DL.active) return Promise.resolve(null);
        return callDesignLab('remove_theme');
      },
      // «برگشت به شروع»: Candidate -> the fixed experiment Base, locks cleared.
      resetToBase: function () {
        if (!DL.active) return Promise.resolve(null);
        return callDesignLab('reset_to_base').then(function (body) {
          if (body) { DL.locked = []; announce(); }
          return body;
        });
      },
      // «بازگشت به سبک اولیه»: design families -> the exact current Ready
      // Template's DNA (Theme, locks and Base untouched; fails closed).
      returnToTemplateDna: function () {
        if (!DL.active) return Promise.resolve(null);
        return callDesignLab('return_to_template_dna');
      },
      showBase: function () {
        if (!DL.active) return;
        DL.compareBase = true;
        syncLabPreview();
        announce();
      },
      showCandidate: function () {
        if (!DL.active) return;
        DL.compareBase = false;
        syncLabPreview();
        announce();
      },
      apply: applyCandidate,
    };
  })();

})();
