/*
 * RastiSi Design Studio — presentation layer for the R4 editor.
 *
 * Visual/interaction reference: RastiSi_Design_Studio.html (approved).
 *
 * UI-ONLY. This file owns workspace presentation state (mode, panel view,
 * global tab, dialogs, gallery filter/search, toast, focus) and nothing else.
 * Every business operation goes through the single owner, window.RastiSiR4
 * (r4_editor.js): the mutation queue, history, publish/discard/template
 * switch, the Design Lab endpoint and the ONE #r4PreviewFrame surface.
 * This file never sends a write request, never stores state in the browser,
 * and never renders the storefront itself.
 */
(function () {
  'use strict';

  var R4 = window.RastiSiR4;
  var root = document.querySelector('.rs-studio[data-r4-shell]');
  if (!R4 || !root) return;

  function readJson(id) {
    var el = document.getElementById(id);
    if (!el) return {};
    try { return JSON.parse(el.textContent) || {}; } catch (e) { return {}; }
  }

  var DATA = readJson('rsStudioData');
  var PATHS = readJson('rsStudioIcons');
  var ICON_URLS = readJson('rsStudioIconUrls');
  var FAMILIES = ['header', 'hero', 'product_view', 'card', 'footer', 'badge', 'bottom_nav'];
  var THEME_NONE = DATA.theme_none_key || 'theme.none.v1';
  var FAMILY_LABELS = {
    header: 'سربرگ', hero: 'بنر اصلی', product_view: 'چیدمان محصولات', card: 'کارت محصول',
    footer: 'پایین صفحه', badge: 'نشان محصول', bottom_nav: 'نوار موبایل',
  };

  // ---- small render helpers (same vocabulary as the reference) ----------
  function icon(name) {
    if (Object.prototype.hasOwnProperty.call(ICON_URLS, name) && ICON_URLS[name]) {
      return '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><image href="' +
        esc(ICON_URLS[name]) + '" width="24" height="24"/></svg>';
    }
    return '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="' +
      (PATHS[name] || PATHS.grid || '') + '"/></svg>';
  }
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function num(n) { return Number(n || 0).toLocaleString('fa-IR'); }
  function faDigits(text) { return String(text == null ? '' : text).replace(/[0-9]/g, function (d) { return '۰۱۲۳۴۵۶۷۸۹'[d]; }); }
  function btn(action, text, iconName, cls, attrs) {
    return '<button type="button" data-rastisi-action="' + action + '" class="' + (cls || '') + '" ' + (attrs || '') + '>' +
      (iconName ? icon(iconName) : '') + (text || '') + '</button>';
  }
  function $(selector, scope) { return (scope || root).querySelector(selector); }
  function $all(selector, scope) { return Array.prototype.slice.call((scope || root).querySelectorAll(selector)); }

  // ---- stable elements ---------------------------------------------------
  var app = $('.rs-app');
  var layout = $('.studio-layout');
  var contextPanel = $('[data-rs-context-panel]');
  var labDock = $('[data-r4-design-lab-panel]');
  var modalRoot = $('[data-rs-modal-root]');
  var toast = $('[data-rs-toast]');
  var structurePanel = document.getElementById('r4Structure');
  var inspectorAside = document.getElementById('r4Inspector');
  var workspace = $('[data-rs-workspace]');
  var workspaceDialog = $('[data-rs-workspace-dialog]');
  var undoButton = document.getElementById('r4InheritedUndoButton') || document.getElementById('r4UndoButton');
  var redoButton = document.getElementById('r4InheritedRedoButton') || document.getElementById('r4RedoButton');
  var publishButton = document.getElementById('r4PublishButton');
  var publicButton = $('[data-rastisi-action="public-preview"]');
  var publishedButton = $('[data-rastisi-action="view-published"]');
  var pageSelect = document.getElementById('r4PageSwitcherSelect');
  var zoomSelect = $('[data-control="zoom"]');
  var saveFeedback = $('[data-rs-save-feedback]');
  var projectSub = $('[data-rs-project-sub]');
  var statusPill = $('[data-rs-status-pill]');
  var pageLabel = DATA.page_label || '';
  var draftProjectSub = projectSub ? projectSub.textContent : '';

  var ui = {
    mode: 'structure',
    panelVisible: false,   // the right-edge drawer (page structure / global design / template peek): closed by default
    modal: null,
    lastFocus: null,
    media: null,
    filter: 'all',
    query: '',
    previewTemplate: null,
    busy: false,
    publishing: false,
    saveState: 'saved',
    draftChanged: Boolean(DATA.draft_changed),
    hasPublished: Boolean(DATA.has_published),
    publishedAt: DATA.published_at || '',
    canUndo: Boolean(undoButton && !undoButton.disabled),
    canRedo: Boolean(redoButton && !redoButton.disabled),
    history: DATA.history_entries || [],
    selectedSectionId: null,
    lab: { active: false, busy: false, status: 'idle', locked: [], diffs: [], candidateLabels: {}, baseLabels: {}, compareBase: false, stale: false, canApply: false },
    labBaseTheme: null,
    conflictShown: false,
  };

  // ---- toast -------------------------------------------------------------
  var toastTimer = null;
  function notify(text) {
    if (!toast || !text) return;
    clearTimeout(toastTimer);
    toast.textContent = text;
    toast.classList.add('visible');
    toastTimer = setTimeout(function () {
      toast.classList.remove('visible');
      setTimeout(function () { if (!toast.classList.contains('visible')) toast.textContent = ''; }, 220);
    }, 3800);
  }
  // The editor script (loaded first) reports precise server refusals through the Studio toast.
  R4.notify = notify;

  // ---- workspace chrome --------------------------------------------------
  var MODE_NAMES = {
    lab: 'آزمایش موقت',
    global: 'طراحی سراسری',
    inspector: 'تنظیمات همین بخش',
  };

  function labActive() { return ui.lab.active; }

  function currentTemplate() {
    return (DATA.templates || []).filter(function (t) { return t.is_current; })[0] || null;
  }

  function browserUrlText() {
    var host = '';
    try { host = DATA.public_url ? new URL(DATA.public_url).host : ''; } catch (e) { host = ''; }
    var page = DATA.page_type && DATA.page_type !== 'home' ? DATA.page_type.replace(/_/g, '-') : '';
    return (host || DATA.store_name || '') + (page ? ' / ' + page : ' /');
  }

  // Direct-edit discoverability: wording follows the primary pointer (touch-first devices press-and-hold; mouse double-clicks).
  function editHint() {
    var coarse = false;
    try { coarse = window.matchMedia('(pointer: coarse)').matches; } catch (err) { coarse = false; }
    return coarse ? 'لمس برای انتخاب؛ نگه‌داشتن برای تنظیمات' : 'یک‌بار کلیک برای انتخاب؛ دوبار کلیک برای تنظیمات';
  }

  // ---- the drawer's single presentation authority -------------------------------------------------------------
  // Invariant (checked on every renderChrome): the drawer is either CLOSED (no panel-visible class, data-rs-drawer="closed",
  // every view hidden, backdrop hidden) or shows EXACTLY ONE view that has real content (structure / global / template peek).
  // A requested view whose content is missing or stale (e.g. Global Design closed underneath us by R4, a structure refresh
  // that produced nothing) never renders a blank shell: the request is dropped, i.e. the drawer closes.
  function drawerViewHasContent(name) {
    if (name === 'structure') return Boolean(structurePanel && structurePanel.querySelector('[data-rs-structure-scroll] .tree-row, [data-rs-structure-scroll] .empty'));
    if (name === 'global') {
      var aside = document.getElementById('r4GlobalDesign');
      return Boolean(R4.isGlobalDesignOpen() && aside && aside.children.length);
    }
    if (name === 'template-preview') return Boolean(ui.previewTemplate);
    return false;
  }

  function resolveDrawerView() {
    if (!ui.panelVisible || ui.lab.active || ui.mode === 'lab' || ui.mode === 'inspector') return null;
    var name = ui.mode === 'global' ? 'global' : ui.mode === 'template-preview' ? 'template-preview' : 'structure';
    if (drawerViewHasContent(name)) return name;
    // unavailable/empty: drop the request instead of showing an empty white shell
    ui.panelVisible = false;
    if (name === 'global') ui.mode = 'structure';
    else if (name === 'template-preview') { ui.previewTemplate = null; ui.mode = 'structure'; R4.showPreview(null); }
    return null;
  }

  function renderChrome() {
    var isLab = ui.mode === 'lab';
    var lab = ui.lab;
    var block = ui.busy || lab.active;
    root.dataset.rsMode = ui.mode;

    // top navigation
    $all('.top-nav [data-rastisi-action]').forEach(function (b) {
      var action = b.getAttribute('data-rastisi-action');
      var active = action === 'structure' ? (ui.mode === 'structure' && ui.panelVisible)
        : action === 'section-settings' ? ui.mode === 'inspector'
        : action === 'global' ? (ui.mode === 'global' && ui.panelVisible)
        : action === 'templates' ? false
        : ui.mode === action;
      b.classList.toggle('active', active);
      b.setAttribute('aria-pressed', active ? 'true' : 'false');
      if (action === 'structure' || action === 'global') b.setAttribute('aria-expanded', active ? 'true' : 'false');
      b.disabled = ui.busy;
    });

    // layout + the drawer — ONE presentation authority: resolveDrawerView() decides which single view (if any) is shown;
    // everything below (panel class, data-rs-drawer, the views' hidden flags, the backdrop via CSS) derives from it.
    var showPanel = !isLab;
    if (layout) {
      layout.classList.toggle('lab-layout', isLab);
      layout.classList.toggle('no-panel', !showPanel);
    }
    var drawerView = resolveDrawerView();
    if (contextPanel) {
      contextPanel.hidden = !showPanel;
      contextPanel.classList.toggle('panel-visible', drawerView !== null);
      root.dataset.rsDrawer = drawerView || 'closed';
      contextPanel.setAttribute('data-rastisi-panel', drawerView === 'global' ? 'global-design' : 'structure');
    }
    $all('[data-rs-view]').forEach(function (view) {
      view.hidden = view.getAttribute('data-rs-view') !== drawerView;   // exactly one view is visible, or none
    });
    renderDrawerFocus();
    renderWorkspace();
    if (labDock) labDock.hidden = !isLab;

    // stage toolbar
    $all('[data-rs-lab-only]').forEach(function (el) { el.hidden = !lab.active; });
    $all('[data-rs-edit-only]').forEach(function (el) {
      el.hidden = lab.active || (el.getAttribute('data-rastisi-action') === 'panel-toggle' && !showPanel);
      el.disabled = ui.busy;
    });
    var scopeTag = $('[data-rs-scope-tag]');
    if (scopeTag) scopeTag.textContent = MODE_NAMES[ui.mode] || 'ساختار صفحه';
    var browserState = $('[data-rs-browser-state]');
    if (browserState) {
      browserState.textContent = ui.previewTemplate ? 'پیش‌نمایش قالب'
        : lab.active ? (lab.compareBase ? 'پیش از آزمایش' : 'آزمایش موقت') : 'پیش‌نمایش زنده';
    }
    var browserUrl = $('[data-rs-browser-url]');
    if (browserUrl) browserUrl.textContent = browserUrlText();
    var caption = $('[data-rs-caption]');
    if (caption) {
      caption.textContent = lab.active
        ? (lab.compareBase ? 'طرح هنگام شروع؛ برای مقایسه ثابت می‌ماند.' : 'فقط ظاهر تغییر می‌کند؛ محصولات و متن‌ها محفوظ‌اند.')
        : ui.previewTemplate ? 'همان محتوای فروشگاه شما، با ظاهر این قالب؛ هنوز چیزی تغییر نکرده.'
          : editHint();
    }
    var captionIcon = caption && caption.parentElement ? caption.parentElement.querySelector('.icon') : null;
    if (captionIcon && caption) captionIcon.outerHTML = icon(lab.active ? 'spark' : 'eye');
    var captionSide = $('[data-rs-caption-side]');
    if (captionSide) {
      captionSide.textContent = pageLabel + ' · ' + (lab.active ? 'آزمایش موقت' : ui.previewTemplate ? 'پیش‌نمایش قالب' : 'پیش‌نویس');
    }
    var compareButtons = { base: $('[data-rastisi-action="show-base"]'), candidate: $('[data-rastisi-action="show-candidate"]') };
    if (compareButtons.base) {
      compareButtons.base.classList.toggle('active', lab.compareBase);
      compareButtons.base.setAttribute('aria-pressed', lab.compareBase ? 'true' : 'false');
    }
    if (compareButtons.candidate) {
      compareButtons.candidate.classList.toggle('active', !lab.compareBase);
      compareButtons.candidate.setAttribute('aria-pressed', lab.compareBase ? 'false' : 'true');
    }
    var diffCount = $('[data-rs-diff-count]');
    if (diffCount) diffCount.textContent = num(familyDiffs().length) + ' تغییر';

    // project bar
    if (statusPill) {
      statusPill.className = 'pill ' + (lab.active ? 'purple' : ui.draftChanged ? 'amber' : 'green');
      statusPill.textContent = lab.active ? 'آزمایش موقت' : ui.draftChanged ? 'منتشرنشده' : 'همگام با سایت';
    }
    if (projectSub) projectSub.textContent = lab.active ? 'تا تأیید شما، پیش‌نویس تغییر نمی‌کند.' : draftProjectSub;
    if (undoButton) undoButton.disabled = !ui.canUndo || block;
    if (redoButton) redoButton.disabled = !ui.canRedo || block;
    var historyButton = $('.history-buttons [data-rastisi-action="history"]');
    if (historyButton) historyButton.disabled = ui.busy;
    if (publicButton) publicButton.disabled = block || !DATA.draft_preview_url;   // «پیش‌نمایش»: the saved Draft (needs no published URL)
    if (publishedButton) publishedButton.disabled = block || !DATA.public_url;
    if (publishButton) publishButton.disabled = block || !ui.draftChanged || ui.saveState !== 'saved';
    if (pageSelect) pageSelect.disabled = ui.busy;

    renderLabDock();
    if (R4.syncPreviewViewport) R4.syncPreviewViewport();
  }

  // ---- save feedback -----------------------------------------------------
  var SAVE_LABELS = { saved: 'پیش‌نویس ذخیره شد', saving: 'در حال ذخیره…', error: 'ذخیره ناموفق', conflict: 'تعارض نسخه' };
  function renderSaveFeedback() {
    if (!saveFeedback) return;
    var state = ui.saveState;
    saveFeedback.className = 'save-feedback ' + state;
    var lead = state === 'saving' ? '<i class="spinner"></i>' : icon(state === 'saved' ? 'check' : 'help');
    var extra = (state === 'error' || state === 'conflict') ? btn('save-issue', 'بررسی', '', 'small') : '';
    saveFeedback.innerHTML = lead + '<span id="r4SaveState">' + esc(SAVE_LABELS[state] || '') + '</span>' + extra;
  }

  // Server-authoritative status after edits: re-read the editor's own GET
  // projection (history entries, undo/redo availability, unpublished flag).
  var statusTimer = null;
  function scheduleStatusRefresh() {
    clearTimeout(statusTimer);
    statusTimer = setTimeout(refreshStatus, 700);
  }
  function refreshStatus() {
    return fetch(window.location.href, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) { return response.ok ? response.text() : null; })
      .then(function (html) {
        if (!html) return;
        var doc = new DOMParser().parseFromString(html, 'text/html');
        var fresh = {};
        var dataEl = doc.getElementById('rsStudioData');
        try { fresh = dataEl ? JSON.parse(dataEl.textContent) : {}; } catch (e) { fresh = {}; }
        if ('draft_changed' in fresh) ui.draftChanged = Boolean(fresh.draft_changed);
        if (fresh.history_entries) ui.history = fresh.history_entries;
        var freshUndo = doc.getElementById('r4InheritedUndoButton') || doc.getElementById('r4UndoButton');
        var freshRedo = doc.getElementById('r4InheritedRedoButton') || doc.getElementById('r4RedoButton');
        if (freshUndo) ui.canUndo = !freshUndo.hasAttribute('disabled');
        if (freshRedo) ui.canRedo = !freshRedo.hasAttribute('disabled');
        renderChrome();
        if (ui.modal && ui.modal.type === 'history') renderModal();
      })
      .catch(function () { /* status stays as last known; nothing is lost */ });
  }

  // ---- page-structure drawer (temporary overlay) ------------------------------------------------------------
  // The right-edge panel is a floating drawer (position:fixed): it never takes layout width, so the Preview, the Studio
  // canvas and the storefront breakpoint are identical whether it is open or closed. It is closed by default, and
  // mutually exclusive with the settings workspace (opening either closes the other).
  var drawerReturnFocus = null;
  var drawerWasOpen = false;

  function renderDrawerFocus() {
    if (!contextPanel) return;
    var open = ui.panelVisible && !contextPanel.hidden && ui.mode !== 'inspector' && ui.mode !== 'lab';
    if (open && !drawerWasOpen) {
      drawerWasOpen = true;
      var active = document.activeElement;
      if (active && active !== document.body && !contextPanel.contains(active)) drawerReturnFocus = active;
      contextPanel.setAttribute('tabindex', '-1');
      contextPanel.focus({ preventScroll: true });
    } else if (!open && drawerWasOpen) {
      drawerWasOpen = false;
      var back = drawerReturnFocus;
      drawerReturnFocus = null;
      // returning from the settings workspace: that overlay restores its own opener
      if (ui.mode !== 'inspector' && back && document.contains(back) && typeof back.focus === 'function') back.focus({ preventScroll: true });
    }
  }

  function closeDrawer() {
    if (ui.mode === 'template-preview') { cancelTemplatePreview(); return; }
    if (ui.mode === 'global') { setMode('structure'); return; }
    ui.panelVisible = false;
    renderChrome();
  }

  function filterStructure(query) {
    query = (query || '').trim().toLowerCase();
    ui.structureQuery = query;
    $all('[data-r4-structure-row]', structurePanel || root).forEach(function (row) {
      var label = (row.getAttribute('data-rs-section-label') || '').toLowerCase();
      row.classList.toggle('ws-filtered-out', !!query && label.indexOf(query) === -1);
    });
  }

  // ---- settings workspace (large overlay) ---------------------------------
  // The overlay is presentation only: r4_editor.js still owns the Inspector body (fetch, hydrate, visibility rules,
  // mutations). The Studio decides when the overlay is shown (mode === 'inspector') and handles focus, Escape and the
  // search / save-state chrome. Nothing here reads or writes the Preview iframe or its size.
  var workspaceReturnFocus = null;
  var workspaceWasOpen = false;

  function renderWorkspace() {
    if (!workspace) return;
    var open = ui.mode === 'inspector';
    workspace.hidden = !open;
    if (open && !workspaceWasOpen) {
      workspaceReturnFocus = document.activeElement && document.activeElement !== document.body ? document.activeElement : null;
      workspaceWasOpen = true;
      if (workspaceDialog) workspaceDialog.focus({ preventScroll: true });
    } else if (!open && workspaceWasOpen) {
      workspaceWasOpen = false;
      var back = workspaceReturnFocus;
      workspaceReturnFocus = null;
      // an opener that lived inside the (now closed) drawer is not focusable any more: use the top-bar button instead
      // …and so is a Preview-originated opener (the frame itself, after a double-click / press-and-hold on a section)
      if (!back || !document.contains(back) || back.getClientRects().length === 0 || back.id === 'r4PreviewFrame') back = $('.top-nav [data-rastisi-action="section-settings"]');
      if (back && typeof back.focus === 'function') back.focus({ preventScroll: true });
    }
    if (open) renderWorkspaceSave();
  }

  function renderWorkspaceSave() {
    var box = $('[data-r4-ws-save]', inspectorAside || document);
    if (!box) return;
    var text = box.querySelector('[data-r4-ws-save-text]');
    box.setAttribute('data-state', ui.saveState);
    if (text) text.textContent = SAVE_LABELS[ui.saveState] || '';
  }

  var searchTimer = null;
  function runWorkspaceSearch(input) {
    var query = (input.value || '').trim().toLowerCase();
    var root_ = $('.r4-ws', inspectorAside || document);
    if (!root_) return;
    var rows = $all('[data-r4-field-row]', root_);
    var firstTabWithHits = null;
    var counts = {};
    rows.forEach(function (row) {
      var label = row.querySelector('.r4-field-label');
      var hay = ((label ? label.textContent : '') + ' ' + (row.getAttribute('data-r4-field-key') || '')).toLowerCase();
      // R4-10: the compound design block is searchable by the label of every property it shows ("گردی", "رنگ دکمه" …)
      if (row.getAttribute('data-r4-field-type') === 'design') hay += ' ' + row.textContent.toLowerCase();
      var hit = !row.hidden && !row.closest('[data-r4-ws-card][hidden]') && (!query || hay.indexOf(query) !== -1);
      row.classList.toggle('ws-filtered-out', !hit);
      row.classList.toggle('ws-hit', !!query && hit);
      var panel = row.closest('[data-r4-tab-panel]');
      if (hit && query && panel) {
        var name = panel.getAttribute('data-r4-tab-panel');
        counts[name] = (counts[name] || 0) + 1;
        if (!firstTabWithHits) firstTabWithHits = name;
      }
    });
    // R4-10: while searching, every Design sub-section with a hit is shown (the sub bar steps aside); clearing restores it
    if (R4.setSubsectionSearch) R4.setSubsectionSearch(!!query);
    $all('[data-r4-ws-card]', root_).forEach(function (card) {
      var cardRows = $all('[data-r4-field-row]', card);
      // manage / media cards hold no schema field rows: they only stay while there is no query
      card.classList.toggle('ws-filtered-out', !!query && (!cardRows.length || cardRows.every(function (r) { return r.classList.contains('ws-filtered-out'); })));
    });
    $all('[data-r4-tab]', root_).forEach(function (tab) {
      var count = counts[tab.getAttribute('data-r4-tab')] || 0;
      var badge = tab.querySelector('[data-r4-ws-tab-count]');
      if (!badge) return;
      badge.hidden = !query || !count;
      badge.textContent = query && count ? num(count) : '';
    });
    $all('[data-r4-ws-noresults]', root_).forEach(function (note) {
      var panel = note.closest('[data-r4-tab-panel]');
      var name = panel ? panel.getAttribute('data-r4-tab-panel') : '';
      note.hidden = !query || !!counts[name];
    });
    if (query && firstTabWithHits) {
      var activeTab = $('[data-r4-tab][aria-selected="true"]', root_);
      var activeName = activeTab ? activeTab.getAttribute('data-r4-tab') : '';
      if (!counts[activeName]) {
        var target = $('[data-r4-tab="' + firstTabWithHits + '"]', root_);
        if (target) target.click();
      }
    }
  }

  function trapWorkspaceFocus(evt) {
    if (!workspaceDialog) return;
    var focusable = $all('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex="0"], a[href]', workspaceDialog).filter(function (el) {
      return el.getClientRects().length > 0 && !el.closest('[hidden]') && !el.closest('[inert]');
    });
    if (!focusable.length) return;
    var first = focusable[0], last = focusable[focusable.length - 1];
    var inside = document.activeElement && workspaceDialog.contains(document.activeElement);
    if (!inside) { evt.preventDefault(); (evt.shiftKey ? last : first).focus(); return; }
    if (evt.shiftKey && document.activeElement === first) { evt.preventDefault(); last.focus(); }
    else if (!evt.shiftKey && document.activeElement === last) { evt.preventDefault(); first.focus(); }
  }

  document.addEventListener('input', function (evt) {
    var structureSearch = evt.target && evt.target.closest && evt.target.closest('[data-rs-structure-search]');
    if (structureSearch) { filterStructure(structureSearch.value); return; }
    var input = evt.target && evt.target.closest && evt.target.closest('[data-r4-ws-search]');
    if (!input) return;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () { runWorkspaceSearch(input); }, 80);
  });

  // ---- modes -------------------------------------------------------------
  function setMode(mode, options) {
    if (ui.lab.active && mode !== 'lab') {
      openModal('exit-lab', { nextMode: mode });
      return;
    }
    if (ui.mode === 'template-preview' && mode !== 'template-preview') {
      ui.previewTemplate = null;
      R4.showPreview(null);
    }
    // the structure view is the DEFAULT mode and means "no drawer"; the drawer is opened explicitly (options.drawer)
    var drawerWanted = mode === 'global' || (mode === 'structure' && Boolean(options && options.drawer));
    if (mode === 'global') {
      R4.openGlobalDesign();
      if (options && options.tab) setGlobalTab(options.tab);
    } else if (mode === 'structure') {
      if (R4.isGlobalDesignOpen()) R4.closeGlobalDesign();
      if (R4.inspectorOpen) R4.closeInspector();
      markSelectedRow();
    } else if (mode === 'lab') {
      if (R4.isGlobalDesignOpen()) R4.closeGlobalDesign();
      if (R4.inspectorOpen) R4.closeInspector();
      if (zoomSelect) { zoomSelect.value = 'width'; R4.setZoom && R4.setZoom('width'); }
    }
    // set AFTER the closing calls above: closing the settings workspace fires r4:inspector-closed, whose handler resets the drawer
    ui.panelVisible = drawerWanted;
    ui.mode = mode;
    renderChrome();
  }

  function setGlobalTab(tab) {
    if (['visual', 'template', 'theme'].indexOf(tab) === -1) return;
    root.dataset.rsGlobalTab = tab;
    $all('[data-rastisi-action="global-tab"]').forEach(function (b) {
      var active = b.getAttribute('data-tab') === tab;
      b.classList.toggle('active', active);
      b.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function focusGlobalRegion(region) {
    setMode('global', { tab: 'visual' });
    if (ui.mode !== 'global') return;
    var details = document.getElementById(region === 'footer' ? 'rsGlobalFooter' : 'rsGlobalHeader');
    if (details) {
      details.open = true;
      details.scrollIntoView({ block: 'start', behavior: 'instant' });
    }
  }

  // ---- structure / inspector --------------------------------------------
  function rowFor(sectionId) {
    return structurePanel ? structurePanel.querySelector('[data-r4-structure-row][data-r4-structure-section-id="' + sectionId + '"]') : null;
  }

  function markSelectedRow() {
    $all('[data-r4-structure-row]', structurePanel || root).forEach(function (row) {
      row.classList.toggle('selected', ui.selectedSectionId != null && String(ui.selectedSectionId) === row.getAttribute('data-r4-structure-section-id'));
    });
  }

  function containerOrdinal(containerId) {
    var ids = $all('[data-r4-structure-container-id]', structurePanel || root).map(function (el) { return el.getAttribute('data-r4-structure-container-id'); });
    var at = ids.indexOf(String(containerId));
    return at === -1 ? ids.length + 1 : at + 1;
  }

  function renderInspectorChrome() {
    var row = rowFor(ui.selectedSectionId);
    var title = $('[data-rs-inspector-title]');
    var scope = $('[data-rs-inspector-scope] span');
    var lockedNote = $('[data-rs-inspector-locked]');
    var actions = $('[data-rs-section-actions]');
    if (!row) {
      if (actions) actions.innerHTML = '';
      return;
    }
    var label = row.getAttribute('data-rs-section-label') || '';
    var locked = row.getAttribute('data-rs-section-locked') === 'true';
    var active = row.getAttribute('data-rs-section-active') === 'true';
    var duplicable = row.getAttribute('data-rs-section-duplicable') === 'true';
    var removable = row.getAttribute('data-rs-section-removable') === 'true';
    var baseline = row.getAttribute('data-rs-section-baseline') === 'true';
    var rows = $all('[data-r4-structure-row]', structurePanel);
    var index = rows.indexOf(row);
    if (title) title.textContent = label;
    if (scope) scope.textContent = pageLabel + ' / ' + label;
    if (lockedNote) lockedNote.hidden = !locked;
    $all('[data-r4-ws-fields]', inspectorAside || document).forEach(function (area) { area.inert = locked; });
    if (!actions) return;
    var dis = locked ? 'disabled' : '';
    var html = '<div class="section-divider"></div>' +
      '<div class="toggle-row"><span>نمایش در صفحه</span>' + btn('section-enable', '', '', 'switch', 'aria-label="نمایش بخش" aria-pressed="' + active + '" ' + dis) + '</div>' +
      '<div class="toggle-row"><span>قفل ویرایش</span>' + btn('section-lock', '', '', 'switch', 'aria-label="قفل بخش" aria-pressed="' + locked + '"') + '</div>' +
      '<div class="section-divider"></div><div class="section-label">جایگاه در صفحه</div>' +
      '<div class="inspector-actions">' +
        btn('section-up', 'بالاتر', 'up', 'outline', locked || index <= 0 ? 'disabled' : '') +
        btn('section-down', 'پایین‌تر', 'down', 'outline', locked || index === rows.length - 1 ? 'disabled' : '') +
      '</div><div class="inspector-actions">' +
        btn('section-duplicate', 'تکثیر بخش', 'copy', 'outline', locked || !duplicable ? 'disabled' : '') +
        btn('section-remove', 'حذف بخش', 'trash', 'outline danger', locked || !removable ? 'disabled' : '') +
      '</div>';
    var emptyCells = DATA.empty_cells || [];
    if (emptyCells.length) {
      html += '<div class="section-divider"></div><label class="field"><span>انتقال به یک خانهٔ خالی</span><div class="rs-inline-fields"><select data-rs-move-cell ' + dis + ' aria-label="خانهٔ مقصد">' +
        '<option value="">یک خانه انتخاب کنید…</option>' +
        emptyCells.map(function (cell, i) {
          return '<option value="' + esc(cell.cell_id) + '">ردیف ' + num(containerOrdinal(cell.container_id)) + ' · خانهٔ خالی ' + num(i + 1) + '</option>';
        }).join('') +
        '</select>' + btn('section-move-cell', 'انتقال', '', 'outline', dis) + '</div></label>';
    }
    if (baseline) {
      html += btn('section-reset', 'بازگرداندن این بخش به حالت قالب', 'refresh', 'full quiet small', dis);
    }
    actions.innerHTML = html;
  }

  function sectionCommand(command, extra) {
    if (ui.selectedSectionId == null) return;
    var row = rowFor(ui.selectedSectionId);
    if (row && row.getAttribute('data-rs-section-locked') === 'true' && command !== 'toggle_locked') {
      notify('ابتدا قفل این بخش را باز کنید.');
      return;
    }
    R4.sectionCommand(ui.selectedSectionId, command, extra);
  }

  // ---- template gallery / temporary preview ------------------------------
  function templateByKey(key) {
    return (DATA.templates || []).filter(function (t) { return t.key === key; })[0] || null;
  }

  function templateThumb(t) {
    if (t.thumbnail_kind === 'screenshot' && t.thumbnail_url) {
      return '<div class="template-thumb rs-real-thumb"><img src="' + esc(t.thumbnail_url) + '" alt="" loading="lazy"></div>';
    }
    // Server-generated gallery SVG from the canonical preview service.
    return '<div class="template-thumb rs-real-thumb">' + (t.thumbnail_svg || '') + '</div>';
  }

  function templateTiles() {
    var q = ui.query.trim();
    var catalog = (DATA.templates || []).filter(function (t) { return t.is_current; })
      .concat((DATA.templates || []).filter(function (t) { return !t.is_current; }));
    var list = catalog.filter(function (t) {
      if (ui.filter === 'current' && !t.is_current) return false;
      if (!q) return true;
      return [t.label, t.description, t.header_label, t.footer_label].some(function (v) { return String(v || '').indexOf(q) !== -1; });
    });
    if (!list.length) return '<div class="empty">نتیجه‌ای نیست. نام دیگری را جست‌وجو کنید.</div>';
    var v4 = root.classList.contains("rs-v4-workspace");
    return list.map(function (t) {
      var sub = [t.header_label, t.footer_label].filter(Boolean).join(' · ') || t.description || '';
      return '<article class="template-tile ' + (v4 ? 'tpl-market-card ' : '') + (t.is_current ? 'active' : '') + '">' + templateThumb(t) +
        '<div class="tile-info' + (v4 ? ' tpl-card-body' : '') + '">' + (t.is_current ? '<span class="pill green">قالب فعلی</span>' : '') +
        '<strong>' + esc(t.label) + '</strong><small>' + esc(sub) + '</small></div>' +
        '<div class="tile-actions' + (v4 ? ' tpl-card-actions' : '') + '">' +
          btn('preview-template', 'پیش‌نمایش', 'eye', 'outline', 'data-key="' + esc(t.key) + '" aria-label="پیش‌نمایش قالب ' + esc(t.label) + '" ' + (ui.busy ? 'disabled' : '')) +
          btn('switch-template', 'اعمال', 'check', '', 'data-key="' + esc(t.key) + '" aria-label="اعمال قالب ' + esc(t.label) + '" ' + (ui.busy || t.is_current ? 'disabled' : '')) +
        '</div>' + templatePartActions(t) + '</article>';
    }).join('');
  }

  // The gallery is for choosing / previewing a WHOLE template: it offers no «only the header» and no «only the hero» button. The header is changed
  // from the Studio canvas (click it → its Inspector); the hero is chosen / edited from the Studio too. The ``header.apply_template`` and
  // ``hero.apply_template`` mutations stay in the API (and ``applyTemplatePart`` below stays wired to them) — only the gallery button is gone.
  function templatePartActions() {
    return '';
  }

  var TEMPLATE_PART_REFUSALS = {
    template_has_no_header: 'این قالب سبکِ هدرِ جدا ندارد.',
    template_has_no_hero_stage: 'هیروی این قالب از نوعِ «هیرو استیج» نیست؛ فقط هیروی قالب‌هایِ هیرو استیج را می‌شود جدا برداشت.',
    section_locked: 'هیروی صفحه قفل است؛ ابتدا قفل را باز کنید.',
    target_locked: 'بخشی بالای صفحه قفل است و جا برای افزودنِ هیرو نیست؛ قفل را باز کنید.',
    stale_revision: 'نسخهٔ طراحی در همین حین تغییر کرده؛ صفحه را تازه کنید و دوباره امتحان کنید.'
  };

  function applyTemplatePart(part, key) {
    var t = templateByKey(key);
    if (!t || ui.busy || ui.lab.active) return;
    ui.busy = true;
    if (ui.modal) renderModal();
    R4.enqueueMutation({
      type: part === 'header' ? 'header.apply_template' : 'hero.apply_template',
      template_key: t.key, template_version: t.version
    }).then(function (result) {
      ui.busy = false;
      if (result && result.ok) {
        closeModal(false);
        R4.refreshPreview();
        notify((part === 'header' ? 'هدرِ «' : 'چیدمانِ هیروی «') + t.label + '» اعمال شد. با «بازگرداندن» برمی‌گردد.');
      } else {
        if (ui.modal) renderModal();
        notify(TEMPLATE_PART_REFUSALS[result && result.code] || 'اعمالِ این بخش انجام نشد؛ هیچ تغییری ذخیره نشد.');
      }
    }, function () {
      ui.busy = false;
      if (ui.modal) renderModal();
      notify('اعمالِ این بخش انجام نشد؛ هیچ تغییری ذخیره نشد.');
    });
  }

  // «پیش‌نمایش»: the customer view of the SAVED Draft in a new tab (read-only; never publishes). The tab is opened synchronously (popup blockers)
  // and pointed at the Draft view only after every pending edit is confirmed saved — an old or misleading view is never opened.
  function openDraftPreview() {
    if (ui.lab.active) { notify('ابتدا آزمایش را اعمال کنید یا از آن خارج شوید.'); return; }
    if (!DATA.draft_preview_url) { notify('پیش‌نمایش در دسترس نیست.'); return; }
    if (ui.saveState === 'conflict' || ui.saveState === 'error') {
      notify('ذخیرهٔ تغییرات کامل نشد؛ تا رفع مشکل، پیش‌نمایش به‌روز باز نمی‌شود.');
      return;
    }
    var url = DATA.draft_preview_url + '?page=' + encodeURIComponent(DATA.page_type || 'home');
    if (DATA.resource_key) url += '&resource=' + encodeURIComponent(DATA.resource_key);
    var tab = window.open('', '_blank');
    if (!tab) { notify('مرورگر باز شدن تب پیش‌نمایش را مسدود کرد؛ اجازهٔ پنجرهٔ بازشو را بدهید.'); return; }
    try { tab.opener = null; tab.document.title = 'پیش‌نمایش…'; tab.document.body.innerText = 'در حال ذخیرهٔ تغییرات و آماده‌سازی پیش‌نمایش…'; } catch (e) { /* cross-origin guard: ignore */ }
    var waiting = ui.saveState === 'saving' || R4.pendingWrites > 0;
    if (waiting) notify('در حال ذخیرهٔ تغییرات؛ پیش‌نمایش بعد از تأیید ذخیره باز می‌شود…');
    var started = Date.now();
    Promise.resolve(R4.flushPending ? R4.flushPending() : null).catch(function () { /* judged by the save state below */ }).then(function wait() {
      if (ui.saveState === 'conflict' || ui.saveState === 'error') return false;
      if (ui.saveState === 'saving' || R4.pendingWrites > 0) {
        if (Date.now() - started > 15000) return false;
        return new Promise(function (resolve) { setTimeout(resolve, 150); }).then(wait);
      }
      return true;
    }).then(function (ok) {
      if (ok) { tab.location.replace(url); return; }
      try { tab.close(); } catch (e) { /* ignore */ }
      notify('ذخیرهٔ تغییرات تأیید نشد؛ پیش‌نمایش به‌روز باز نشد. وضعیت ذخیره را بررسی کنید.');
    });
  }

  function openTemplateGallery() {
    if (ui.lab.active) { notify('برای تغییر قالب، ابتدا از آزمایشگاه خارج شوید.'); return; }
    if (ui.mode === 'template-preview') setMode('structure');
    ui.filter = 'all';
    ui.query = '';
    openModal('templates');
  }

  function liveTemplateUrl(key) {
    var url = new URL(String(DATA.live_preview_url || '').replace('__KEY__', encodeURIComponent(key)), window.location.href);
    url.searchParams.set('data', 'merchant');
    url.searchParams.set('page', DATA.page_type || 'home');
    return url.pathname + url.search;
  }

  function previewTemplate(key) {
    var t = templateByKey(key);
    if (!t || ui.busy || ui.lab.active) return;
    closeModal(false);
    if (R4.inspectorOpen) R4.closeInspector();
    if (R4.isGlobalDesignOpen()) R4.closeGlobalDesign();
    ui.previewTemplate = t;
    ui.mode = 'template-preview';
    ui.panelVisible = true;
    var title = $('[data-rs-peek-title]');
    var sub = $('[data-rs-peek-sub]');
    var palette = $('[data-rs-peek-palette]');
    var apply = $('[data-rs-peek-apply]');
    if (title) title.textContent = t.label;
    if (sub) sub.textContent = t.description || '';
    if (palette) {
      palette.innerHTML = (t.palette_swatch || []).length
        ? '<span>رنگ‌های قالب</span>' + t.palette_swatch.map(function (c) { return '<i style="background:' + esc(c) + '"></i>'; }).join('')
        : '';
    }
    if (apply) {
      apply.setAttribute('data-key', t.key);
      apply.disabled = Boolean(t.is_current);
    }
    R4.showPreview(liveTemplateUrl(t.key), { state: 'template' });
    renderChrome();
  }

  function cancelTemplatePreview() {
    ui.previewTemplate = null;
    R4.showPreview(null);
    setMode('structure');
  }

  function switchTemplate(key, flags) {
    var t = templateByKey(key);
    if (!t || ui.busy || ui.lab.active || t.is_current) return;
    ui.busy = true;
    if (ui.modal) renderModal();
    else openModal('templates');
    renderChrome();
    R4.switchTemplate(t.key, t.version, flags).then(function (result) {
      if (result && result.ok) return; // the workspace reloads
      ui.busy = false;
      renderChrome();
      // Known, precise refusals: ask for the explicit confirmation the server
      // requires instead of a generic failure. Nothing was changed.
      if (result && (result.code === 'replace_confirmation_required' || result.code === 'locked_sections_present')) {
        openModal('template-replace', {
          key: t.key,
          label: t.label,
          locked: result.code === 'locked_sections_present',
          lockedCount: (result.locked_sections || []).length,
          pages: (result.summary && result.summary.pages) || null,
        });
        return;
      }
      if (ui.modal) renderModal();
      if (ui.saveState !== 'conflict') notify((result && result.message) || 'تغییر قالب انجام نشد؛ دوباره تلاش کنید.');
    });
  }

  // ---- Design Lab dock (renders R4.lab state) ----------------------------
  function familyDiffs() {
    return (ui.lab.diffs || []).filter(function (d) { return FAMILIES.indexOf(d.family) !== -1; });
  }
  function themeDiff() {
    return (ui.lab.diffs || []).filter(function (d) { return d.family === 'theme'; })[0] || null;
  }
  function committedTheme() {
    var activeButton = document.querySelector('#r4GlobalDesign [data-r4-theme-apply][aria-pressed="true"]');
    var intensity = document.querySelector('#r4GlobalDesign [data-r4-theme-intensity]');
    return {
      key: activeButton ? activeButton.getAttribute('data-r4-theme-apply') : THEME_NONE,
      intensity: intensity ? intensity.value : 'balanced',
    };
  }
  function candidateTheme() {
    var diff = themeDiff();
    if (!diff) return ui.labBaseTheme || committedTheme();
    var settings = diff.candidate_settings || {};
    return { key: diff.candidate_key || THEME_NONE, intensity: settings.intensity || 'balanced' };
  }

  var BUSY_TITLES = { generating: 'در حال ساخت ترکیب…', comparing: 'در حال مقایسه…', applying: 'در حال اعمال…' };

  function renderLabDock() {
    if (!labDock) return;
    var lab = ui.lab;
    labDock.classList.toggle('lab-start', !lab.active);
    labDock.classList.toggle('stale', lab.stale);
    $all('[data-rs-lab-start]', labDock).forEach(function (el) { el.hidden = lab.active; });
    $all('[data-rs-lab-active]', labDock).forEach(function (el) { el.hidden = !lab.active; });
    var staleLine = $('[data-rs-lab-stale]', labDock);
    if (staleLine) {
      staleLine.hidden = !(lab.active && lab.stale);
      var restart = staleLine.querySelector('button');
      if (restart) restart.disabled = lab.busy;
    }
    var errorLine = $('[data-rs-lab-error]', labDock);
    if (errorLine) {
      errorLine.hidden = !(lab.active && !lab.stale && lab.status === 'error');
      errorLine.textContent = lab.error === 'template_dna_unavailable'
        ? 'سبک اولیهٔ قالب فعلی در دسترس نیست؛ ترکیب موقت شما دست‌نخورده ماند.'
        : 'درخواست انجام نشد؛ ایده موقت شما محفوظ است. دوباره تلاش کنید.';
    }
    var orb = $('[data-rs-lab-orb]', labDock);
    if (orb) orb.innerHTML = lab.busy ? '<i class="spinner"></i>' : icon('spark');
    var title = $('[data-rs-lab-title]', labDock);
    if (title) title.textContent = lab.busy ? (BUSY_TITLES[lab.status] || 'در حال پردازش…') : 'آزمایش شما';
    var summary = $('[data-rs-lab-summary]', labDock);
    if (summary) summary.textContent = num(familyDiffs().length) + ' تغییر · ' + num(lab.locked.length) + ' قفل · هنوز اعمال نشده';
    $all('.dock-actions button', labDock).forEach(function (b) {
      if (b.hasAttribute('data-r4-design-lab-apply')) b.disabled = !lab.canApply;
      else b.disabled = lab.busy;
    });
    var changed = {};
    familyDiffs().forEach(function (d) { changed[d.family] = true; });
    $all('[data-rastisi-family]', labDock).forEach(function (card) {
      var family = card.getAttribute('data-rastisi-family');
      var isLocked = lab.locked.indexOf(family) !== -1;
      var isChanged = Boolean(changed[family]);
      card.classList.toggle('changed', isChanged);
      card.classList.toggle('locked', isLocked);
      var lock = card.querySelector('[data-rastisi-action="lock-family"]');
      if (lock) {
        lock.innerHTML = icon(isLocked ? 'lock' : 'unlock');
        lock.setAttribute('aria-pressed', isLocked ? 'true' : 'false');
        lock.title = isLocked ? 'باز کردن قفل' : 'این انتخاب را نگه دار';
        lock.disabled = lab.busy;
      }
      var name = card.querySelector('[data-rs-family-current]');
      if (name) {
        if (lab.candidateLabels && lab.candidateLabels[family]) name.textContent = lab.candidateLabels[family];
        name.disabled = lab.busy;
      }
      var one = card.querySelector('[data-rastisi-action="random-family"]');
      if (one) one.disabled = lab.busy || isLocked;
      var before = card.querySelector('[data-rs-family-before]');
      if (before) {
        before.textContent = isChanged ? 'پایه: ' + ((lab.baseLabels && lab.baseLabels[family]) || '—')
          : isLocked ? 'این انتخاب حفظ می‌شود' : 'بدون تغییر';
      }
    });
  }

  var LAB_NOTICES = {
    reset_to_base: 'آزمایش به نقطهٔ شروع برگشت؛ پیش‌نویس تغییری نکرد.',
    return_to_template_dna: 'سبک اولیهٔ قالب به آزمایش برگشت؛ محتوا و مناسبت حفظ شدند. قفل‌ها فقط بر ترکیب تصادفی اثر دارند.',
    remove_theme: 'پوشش مناسبتی برداشته شد؛ طراحی زیر آن بدون تغییر است.',
  };

  function onLabState(detail) {
    var wasActive = ui.lab.active;
    ui.lab = detail;
    if (detail.active && !wasActive) ui.labBaseTheme = committedTheme();
    if (!detail.active) ui.labBaseTheme = null;
    if (detail.notice === 'all_locked') notify('همهٔ بخش‌ها قفل هستند. حداقل یک قفل را باز کنید.');
    if (detail.action && detail.ok && LAB_NOTICES[detail.action]) notify(LAB_NOTICES[detail.action]);
    if (detail.action && detail.ok === false) {
      if (detail.stale) notify('کار جدیدتر حفظ شد؛ این آزمایش قابل اعمال نیست.');
      else if (detail.error !== 'template_dna_unavailable') notify('آزمایش انجام نشد. ترکیب قبلی حفظ شده؛ دوباره تلاش کنید.');
    }
    renderChrome();
    if (ui.modal && (ui.modal.type === 'lab-theme' || ui.modal.type === 'lab-diffs')) renderModal();
  }

  function focusPreviewFamily(family) {
    if (ui.lab.busy || FAMILIES.indexOf(family) === -1) return;
    if (family === 'bottom_nav' && R4.setDevice) R4.setDevice('mobile');
    var targets = {
      header: 'header, .gh',
      hero: '.section.hero, [data-section-key*="hero"]',
      product_view: '.product-section, .catalog-product-wall, [data-section-key*="product"]',
      card: '.pcard, [class*="product-card"]',
      footer: 'footer, .gf',
      badge: '.pcard .badges, .pcard',
      bottom_nav: '.gmn, [class*="bottom-nav"], [class*="mobile-nav"]',
    };
    var frame = document.getElementById('r4PreviewFrame');
    function reveal(attempt) {
      var doc = null;
      try { doc = frame && frame.contentDocument; } catch (e) { doc = null; }
      var target = doc ? doc.querySelector(targets[family]) : null;
      if (!target) {
        if (attempt < 8) setTimeout(function () { reveal(attempt + 1); }, 120);
        else if (family === 'bottom_nav' && frame && frame.contentWindow) frame.contentWindow.scrollTo(0, 0);
        return;
      }
      if (family === 'bottom_nav') frame.contentWindow.scrollTo(0, 0);
      else target.scrollIntoView({ block: family === 'footer' ? 'end' : 'start', behavior: 'instant' });
    }
    setTimeout(function () { reveal(0); }, 80);
  }

  function themeControls(theme, forLab) {
    var occasions = DATA.theme_occasions || [];
    var current = occasions.filter(function (o) { return o.component_key === theme.key; })[0];
    var active = theme.key && theme.key !== THEME_NONE;
    var slug = active ? String(theme.key).split('.')[1] || '' : 'none';
    var demo = active ? (current ? current.label_fa : '') + '؛ روی طراحی شما' : 'طراحی شما، بدون پوشش مناسبتی';
    var busy = ui.lab.busy ? 'disabled' : '';
    var html = '<div class="theme-demo ' + esc(slug) + '">' + esc(demo) + '</div>' +
      '<div class="section-label"><span>حال‌وهوای فروشگاه</span><span class="pill">برگشت‌پذیر</span></div>' +
      '<div class="theme-grid">' + occasions.map(function (o) {
        var on = o.component_key === theme.key || (!active && o.component_key === THEME_NONE);
        return btn(forLab ? 'lab-set-theme' : 'noop', esc(o.label_fa), '', on ? 'active' : '', 'data-theme-key="' + esc(o.component_key) + '" aria-pressed="' + on + '" ' + busy);
      }).join('') + '</div>';
    if (active) {
      html += '<label class="field" style="margin-top:21px"><span>شدت حضور مناسبت</span><select data-control="lab-intensity" ' + busy + '>' +
        (DATA.theme_intensities || ['subtle', 'balanced', 'strong']).map(function (v) {
          var label = v === 'subtle' ? 'ملایم؛ یک اشارهٔ کوچک' : v === 'balanced' ? 'متعادل؛ هماهنگ با طراحی' : 'پررنگ؛ حال‌وهوای کامل';
          return '<option value="' + esc(v) + '" ' + (theme.intensity === v ? 'selected' : '') + '>' + label + '</option>';
        }).join('') + '</select></label>' +
        btn('lab-remove-theme', 'برداشتن پوشش، حفظ طراحی', 'close', 'full outline small', busy);
    }
    html += '<div class="note" style="margin-top:17px">مناسبت، یک لایه روی طراحی شماست. برداشتن آن، رنگ‌ها و چیدمان زیر آن را تغییر نمی‌دهد و ترکیب تصادفی هم آن را عوض نمی‌کند.</div>';
    return html;
  }

  // ---- modal -------------------------------------------------------------
  var confirmResolver = null;

  function syncV4Environment(type) {
    var active = type === 'templates' ? 'templates' : type === 'master-studio' ? 'master-studio' : 'customer-studio';
    $all('.env-switcher [data-rastisi-action]', root).forEach(function (button) {
      var selected = button.dataset.rastisiAction === active;
      button.classList.toggle('active', selected);
      if (selected) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    });
  }

  function openModal(type, extra) {
    var focused = document.activeElement;
    ui.lastFocus = focused && root.contains(focused) ? focused : null;
    ui.modal = Object.assign({ type: type }, extra || {});
    syncV4Environment(type);
    if (app) app.inert = true;
    renderModal();
    requestAnimationFrame(function () {
      var first = modalRoot.querySelector('.modal button:not(:disabled), .modal input, .modal select');
      if (first) first.focus();
    });
  }

  function closeModal(restore, force) {
    if (ui.modal && ui.modal.type === 'media-editor' && ui.media) {
      // Never drop an in-flight save, and never silently discard edits: an
      // accidental close (Escape / X / Cancel) on a dirty form asks first.
      if (ui.media.saving) return;
      if (ui.media.dirty && !force) { toggleMediaDiscardPrompt(true); return; }
    }
    if (ui.busy && !ui.publishing) return;
    if (ui.publishing) return;
    var modal = ui.modal;
    ui.modal = null;
    syncV4Environment(null);
    if (modal && modal.type === 'media-editor') ui.media = null;
    if (app) app.inert = app.hasAttribute("data-rs-app-locked");
    modalRoot.innerHTML = '';
    if (modal && modal.type === 'confirm' && confirmResolver) {
      var resolve = confirmResolver;
      confirmResolver = null;
      resolve(Boolean(modal.accepted));
    }
    if (restore !== false && ui.lastFocus && document.body.contains(ui.lastFocus)) {
      ui.lastFocus.focus({ preventScroll: true });
    }
  }

  function renderModal() {
    var m = ui.modal;
    if (!m) { modalRoot.innerHTML = ''; return; }
    // The media-editor dialog hosts a live, server-rendered form (htmx + Alpine).
    // Other Studio state changes re-render the modal root; rebuilding it here
    // would destroy the merchant's unsaved input, so it is built exactly once.
    if (m.type === 'media-editor' && modalRoot.querySelector('.modal.media-modal')) return;
    var focus = document.activeElement;
    var restoreFocus = focus && modalRoot.contains(focus);
    var focusControl = restoreFocus ? focus.getAttribute('data-control') : null;
    var focusAction = restoreFocus ? focus.getAttribute('data-rastisi-action') : null;
    var focusKey = restoreFocus ? (focus.getAttribute('data-theme-key') || focus.getAttribute('data-key') || focus.getAttribute('data-filter')) : null;
    var busy = ui.busy;
    var title = '', sub = '', body = '', foot = '', top = '', cls = '';
    var tmpl = currentTemplate();
    switch (m.type) {
      case 'master-studio':
        cls = 'v4-environment-modal';
        title = 'RastiSi Master Studio';
        body = '<div class="dash-container"><div class="dash-hero"><strong>کارخانه قالب</strong>' +
          '<p>ساخت، ویرایش و انتشار نسخه‌های قالب در مرحلهٔ کارخانه قالب فعال می‌شود.</p></div>' +
          '<div class="stats-row"><div class="stat-card"><strong class="stat-val">' +
          num((DATA.templates || []).length) + '</strong><span>قالب‌های قابل مشاهده در گالری</span></div></div></div>';
        foot = btn('close-modal', 'بازگشت به استودیو', 'arrow', 'outline');
        break;
      case 'templates': {
        var v4Gallery = root.classList.contains('rs-v4-workspace');
        cls = 'gallery-modal' + (v4Gallery ? ' v4-environment-modal' : '');
        title = v4Gallery ? 'گالری عمومی قالب‌های فروشگاهی RastiSi' : 'فروشگاه شما، با یک نگاه تازه.';
        sub = num((DATA.templates || []).length) + ' قالب آماده؛ هر قالب دستور طراحی تمام فروشگاه است؛ اعمال آن فقط پیش‌نویس را عوض می‌کند و محصولات و رسانه‌های شما حفظ می‌شوند.';
        top = '<div class="gallery-topline' + (v4Gallery ? ' filter-bar' : '') + '"><div class="filters">' +
          [['all', 'همه'], ['current', 'قالب فعلی']].map(function (f) {
            return btn('template-filter', f[1], '', ui.filter === f[0] ? 'active' : '', 'data-filter="' + f[0] + '" aria-pressed="' + (ui.filter === f[0]) + '" ' + (busy ? 'disabled' : ''));
          }).join('') + '</div><label><span class="visually-hidden">جست‌وجوی قالب</span><input class="input" data-control="template-search" placeholder="نام قالب را پیدا کنید…" value="' + esc(ui.query) + '" ' + (busy ? 'disabled' : '') + '></label></div>';
        body = (busy ? '<div class="note"><i class="spinner"></i> در حال آماده‌سازی قالب؛ محتوای شما محفوظ است…</div>' : '') +
          '<div class="gallery-grid' + (v4Gallery ? ' tpl-grid' : '') + '" data-rs-gallery-grid>' + templateTiles() + '</div>';
        foot = '<p>' + icon('lock') + ' محصولات، تصاویر و متن‌ها حفظ می‌شوند. تغییر قالب قابل واگرد است.</p>' + btn('close-modal', 'بازگشت به استودیو', 'arrow', 'outline', busy ? 'disabled' : '');
        break;
      }
      case 'add-cell':
        title = 'افزودن بخش به این خانه';
        sub = 'فقط به همین خانه اضافه می‌شود؛ جای دیگری از صفحه تغییر نمی‌کند و تا «انتشار» نزنید عمومی نمی‌شود.';
        body = '<div data-rs-add-section-slot data-rs-cell-mode></div>';
        break;
      case 'add-section':
      case 'add-row': {
        // V5: ONE add dialog with two tabs — «بخش‌ها» (block library + the legacy select) and «چیدمان» (the real, engine-supported
        // two-column row presets). Both panes are the server-rendered Structure-panel templates; the tab is UI-only state.
        var addTab = m.tab || (m.type === 'add-row' ? 'layout' : 'sections');
        title = 'چه چیزی به این صفحه اضافه کنیم؟';
        sub = 'یک بخش یا یک چیدمان چندستونه (دو تا چهار قسمتی، یا یک نمونهٔ آماده)؛ فقط در همین صفحه و فقط در پیش‌نویس.';
        top = '<div class="rs-add-tabs" role="tablist" aria-label="نوع افزودن">' +
          [['sections', 'بخش‌ها'], ['layout', 'چیدمان']].map(function (t) {
            return '<button type="button" role="tab" data-rastisi-action="add-tab" data-tab="' + t[0] + '" aria-selected="' + (addTab === t[0]) + '"' +
              (addTab === t[0] ? ' class="active"' : '') + '>' + t[1] + '</button>';
          }).join('') + '</div>';
        body = '<div data-rs-add-pane="sections" role="tabpanel"' + (addTab === 'sections' ? '' : ' hidden') + '><div data-rs-add-section-slot></div></div>' +
          '<div data-rs-add-pane="layout" role="tabpanel"' + (addTab === 'layout' ? '' : ' hidden') + '><div data-rs-add-row-slot></div></div>';
        break;
      }
      case 'remove-container': {
        // V5-LAYOUT-011 — removing a LAYOUT never deletes content: an empty one is simply removed, a filled one is dissolved into independent rows.
        var rmFilled = Number(m.members) > 0;
        title = rmFilled ? 'این چیدمان برداشته شود؟' : 'این چیدمان خالی حذف شود؟';
        body = rmFilled
          ? '<p class="modal-message">هیچ بخشی حذف نمی‌شود. فقط قاب چیدمان برداشته می‌شود و هر بخش، با همان تنظیمات، رسانه‌ها و به همان ترتیب، به یک ردیف مستقل تبدیل می‌شود. با «واگرد» می‌توانید همه‌چیز را برگردانید. نسخهٔ منتشرشده تغییر نمی‌کند.</p>'
          : '<p class="modal-message">این چیدمان هیچ بخشی ندارد؛ فقط خانه‌های خالی آن حذف می‌شوند. با «واگرد» می‌توانید آن را برگردانید. نسخهٔ منتشرشده تغییر نمی‌کند.</p>';
        foot = btn('confirm-remove-container', rmFilled ? 'برداشتن چیدمان (بخش‌ها می‌مانند)' : 'حذف چیدمان خالی', 'trash', 'outline danger') + btn('close-modal', 'نگه داشتن چیدمان', '', 'primary');
        break;
      }
      case 'remove-section':
        title = 'این بخش از صفحه حذف شود؟';
        body = '<p class="modal-message">محصولات فروشگاه حذف نمی‌شوند؛ فقط این بخش از چیدمان صفحه برداشته می‌شود. می‌توانید آن را واگرد کنید.</p>';
        foot = btn('confirm-remove', 'حذف بخش', 'trash', 'outline danger') + btn('close-modal', 'نگه داشتن بخش', '', 'primary');
        break;
      case 'template-replace':
        title = 'چیدمان فعلی با قالب «' + esc(m.label || '') + '» جایگزین شود؟';
        body = '<p class="modal-message">قالب انتخاب‌شده ساختار کامل و دقیق خودش را وارد می‌کند و بخشی از قالب قبلی در طراحی جدید نمی‌ماند. ' +
          'محصولات، برندها، قیمت‌ها و موجودی فروشگاه شما تغییر نمی‌کنند. طراحی فعلی شما پیش از جایگزینی به‌صورت یک نسخهٔ قابل‌بازگشت در تاریخچهٔ نسخه‌ها ذخیره می‌شود و می‌توانید با «واگرد» هم برگردید.</p>' +
          (m.locked ? '<div class="note warn" style="margin-top:18px">' + num(m.lockedCount) + ' بخش قفل‌شده در صفحه‌های این قالب هست. با ادامه، همین بخش‌ها هم (با نسخهٔ پشتیبان) جایگزین می‌شوند؛ اگر نمی‌خواهید، انصراف دهید و ابتدا قفل آن‌ها را باز کنید.</div>' : '') +
          '<div class="note" style="margin-top:12px">نسخهٔ عمومی تغییر نمی‌کند تا زمانی که انتشار را بزنید.</div>';
        foot = btn('confirm-template-replace', m.locked ? 'جایگزینی (از جمله بخش‌های قفل‌شده)' : 'جایگزینی چیدمان', '', 'outline danger') + btn('close-modal', 'انصراف', '', 'primary');
        break;
      case 'confirm':
        title = m.title || 'ادامه می‌دهید؟';
        body = '<p class="modal-message">' + esc(m.message) + '</p>';
        foot = btn('confirm-accept', m.acceptLabel || 'ادامه', '', 'outline danger') + btn('close-modal', 'انصراف', '', 'primary');
        break;
      case 'exit-lab':
        title = 'این ایدهٔ موقت را کنار بگذاریم؟';
        body = '<p class="modal-message">با خروج، ترکیب آزمایشی و قفل‌های آن از بین می‌روند. هیچ چیزی از پیش‌نویس یا نسخهٔ عمومی تغییر نمی‌کند.</p>';
        foot = btn('confirm-exit', 'خروج بدون اعمال', '', 'outline danger') + btn('close-modal', 'ادامهٔ آزمایش', '', 'primary');
        break;
      case 'restart-lab':
        title = 'با آخرین پیش‌نویس شروع کنید';
        body = '<p class="modal-message">پیش‌نویس در جای دیگری تغییر کرده است. ترکیب موقت قدیمی کنار گذاشته می‌شود و آزمایش تازه از جدیدترین طرح شروع خواهد شد. هیچ کار جدیدتری بازنویسی نمی‌شود.</p>';
        foot = btn('confirm-restart', 'شروع آزمایش تازه', 'refresh', 'primary') + btn('close-modal', 'بازگشت', '', 'outline');
        break;
      case 'lab-theme':
        title = 'یک مناسبت، روی طرح شما';
        sub = 'موقت؛ فقط در آزمایش. تا قبل از اعمال وارد پیش‌نویس نمی‌شود.';
        body = themeControls(candidateTheme(), true);
        foot = btn('close-modal', 'دیدن نتیجه در فروشگاه', 'eye', 'primary');
        break;
      case 'lab-diffs': {
        title = 'در این آزمایش چه چیزی تغییر کرده؟';
        sub = 'سمت راست، نام بخش؛ از طرح شروع به انتخاب آزمایشی شما.';
        var fd = familyDiffs();
        body = '<div class="diff-list">' + (fd.length ? fd.map(function (d) {
          var values = d.base_label === d.candidate_label && d.settings_changed
            ? '<span class="pill purple">تنظیمات تغییر کرده</span>'
            : '<del>' + esc(d.base_label || '—') + '</del> ← ' + esc(d.candidate_label || '—');
          return '<div class="diff-row"><strong>' + esc(FAMILY_LABELS[d.family] || d.family_label) + '</strong><span class="diff-values">' + values + '</span></div>';
        }).join('') : '<div class="empty">بخش‌های طراحی هنوز تغییری نکرده‌اند.</div>') +
          (themeDiff() ? '<div class="diff-row"><strong>پوشش مناسبتی</strong><span class="pill purple">تغییر کرده</span></div>' : '') + '</div>';
        foot = btn('dock-compare', 'مقایسه در پیش‌نمایش', 'eye', 'primary') + btn('close-modal', 'بستن', '', 'outline');
        break;
      }
      case 'lab-options':
        title = 'ابزارهای آزمایش';
        sub = 'این کارها فقط روی ترکیب موقت شما اثر دارند.';
        body = '<div class="lab-options-grid"><div class="lab-option">' + icon('undo') + '<h3>شروع آزمایش از نو</h3><p>برگشت به طرح هنگام شروع آزمایش؛ قفل‌ها هم باز می‌شوند.</p>' + btn('dock-reset', 'برگشت به شروع', '', 'outline full') + '</div>' +
          '<div class="lab-option">' + icon('refresh') + '<h3>سبک اولیهٔ قالب</h3><p>برگشت به ترکیب اصلی قالب فعلی؛ مستقل از قفل‌ها و با حفظ مناسبت.</p>' + btn('dock-dna', 'بازگشت به سبک اولیه', '', 'outline full') + '</div></div>' +
          '<div class="note">هیچ‌کدام به معنی حذف پیش‌نویس یا تغییر نسخهٔ عمومی نیست. اعمال طراحی و انتشار، دو تصمیم جداگانه‌اند.</div>';
        foot = btn('dock-exit', 'خروج از آزمایش', '', 'danger outline') + btn('close-modal', 'ادامهٔ آزمایش', '', 'primary');
        break;
      case 'publish':
        title = 'این طراحی را به مشتری‌ها نشان دهیم؟';
        sub = 'انتشار تمام فروشگاه';
        body = '<p class="modal-message">پیش‌نویس فعلی به نسخهٔ عمومی تبدیل می‌شود. همهٔ صفحه‌های فروشگاه با همین طراحی نمایش داده خواهند شد.</p>' +
          '<div class="publish-summary"><div><span>فروشگاه</span><strong>' + esc(DATA.store_name) + '</strong></div><div><span>قالب</span><strong>' + esc(faDigits(DATA.current_template_label || (tmpl ? tmpl.label : '')) || '—') + '</strong></div><div><span>محدودهٔ انتشار</span><strong>تمام صفحه‌ها</strong></div></div>' +
          (ui.publishing ? '<div class="progress"></div><p class="small muted" role="status">در حال انتشار طراحی…</p>' : '<p class="small muted">پس از انتشار، پیش‌نویس و نسخهٔ عمومی همگام می‌شوند.</p>');
        foot = btn('confirm-publish', ui.publishing ? 'در حال انتشار…' : 'بله، منتشر کن', 'globe', 'primary', ui.publishing ? 'disabled' : '') + btn('close-modal', 'هنوز نه', '', 'outline', ui.publishing ? 'disabled' : '');
        break;
      case 'published':
        title = 'طراحی تازه، منتشر شد.';
        body = '<div class="success-body"><div class="success-art">' + icon('check') + '</div><h2>به ویترین تازه‌تان خوش آمدید.</h2><p>پیش‌نویس و نسخهٔ عمومی همگام هستند.' + (ui.publishedAt ? '<br>منتشرشده در ساعت ' + esc(faDigits(ui.publishedAt)) : '') + '</p></div>';
        foot = (DATA.public_url ? btn('view-published', 'دیدن فروشگاه', 'external', 'primary') : '') + btn('close-modal', 'بازگشت به استودیو', '', 'outline');
        break;
      case 'publish-error':
        title = 'انتشار انجام نشد';
        body = '<div class="note error">انتشار کامل نشد. پیش‌نویس و نسخهٔ عمومی قبلی حفظ شده‌اند. دوباره تلاش کنید.</div>';
        foot = btn('confirm-publish', 'تلاش دوباره', 'refresh', 'primary') + btn('close-modal', 'بعداً', '', 'outline');
        break;
      case 'history':
        title = 'مسیر تغییرات شما';
        sub = 'تاریخچهٔ پیش‌نویس؛ آزمایش‌های اعمال‌نشده اینجا ثبت نمی‌شوند.';
        body = '<div class="row">' + btn('history-undo', 'واگرد', 'undo', 'outline', !ui.canUndo || ui.lab.active ? 'disabled' : '') + btn('history-redo', 'بازگردانی', 'redo', 'outline', !ui.canRedo || ui.lab.active ? 'disabled' : '') + '</div>' +
          (ui.history.length ? ui.history.map(function (h, i) {
            return '<div class="history-item"><span class="muted">' + num(ui.history.length - i) + ' / </span>' + esc(h.label) + (h.at ? ' <small class="muted">· ' + esc(faDigits(h.at)) + '</small>' : '') + '</div>';
          }).join('') : '<div class="empty">هنوز تغییری ثبت نشده است.<br>یک بخش را ویرایش کنید یا ایده‌ای را اعمال کنید.</div>') +
          '<div class="section-divider"></div><div class="note">' + (ui.hasPublished ? 'آخرین انتشار: ' + esc(faDigits(ui.publishedAt || '')) : 'فروشگاه هنوز منتشر نشده است.') + '<br>واگرد، نسخهٔ عمومی را تغییر نمی‌دهد.</div>';
        foot = btn('discard', 'کنار گذاشتن پیش‌نویس', 'trash', 'danger', ui.lab.active || !ui.draftChanged ? 'disabled' : '') + btn('close-modal', 'بستن', '', 'outline');
        break;
      case 'discard':
        title = 'از تمام تغییرات منتشرنشده صرف‌نظر می‌کنید؟';
        body = '<p class="modal-message">پیش‌نویس با ' + (ui.hasPublished ? 'آخرین نسخهٔ منتشرشده' : 'طرح اولیهٔ فروشگاه') + ' جایگزین می‌شود. این کار با از نو شروع کردن آزمایش یا تغییر قالب فرق دارد.</p><div class="note warn" style="margin-top:18px">نسخهٔ عمومی تغییر نمی‌کند. کنار گذاشتن پیش‌نویس قابل واگرد نیست.</div>';
        foot = btn('confirm-discard', 'کنار گذاشتن پیش‌نویس', 'trash', 'danger outline', busy ? 'disabled' : '') + btn('close-modal', 'حفظ تغییرات', '', 'primary', busy ? 'disabled' : '');
        break;
      case 'save-issue':
        title = ui.saveState === 'conflict' ? 'پیش‌نویس در جای دیگری تغییر کرده' : 'ذخیره کامل نشد';
        body = '<p class="modal-message">' + (ui.saveState === 'conflict'
          ? 'نسخهٔ جدیدتر را دریافت کنید تا هیچ کار جدیدی بازنویسی نشود. آزمایش قدیمی قابل اعمال نخواهد بود.'
          : 'آخرین تغییر روی سرور ثبت نشد و پیش‌نویس ذخیره‌شده دست‌نخورده است. برای ادامه، نسخهٔ ذخیره‌شده را دوباره بارگذاری کنید.') + '</p>';
        foot = btn('save-reload', ui.saveState === 'conflict' ? 'دریافت نسخهٔ جدید' : 'بارگذاری نسخهٔ ذخیره‌شده', 'refresh', 'primary') + btn('close-modal', 'بعداً', '', 'outline');
        break;
      case 'help':
        title = 'راهنمای استودیوی طراحی';
        sub = 'هر تغییر، اول در پیش‌نویس ذخیره می‌شود و فقط با «انتشار» به مشتری‌ها می‌رسد.';
        body = '<div class="note" style="margin-bottom:18px">از نوار بالایی، بین ویرایش صفحه، طراحی سراسری و آزمایشگاه جابه‌جا شوید. میز آزمایش پایین بوم است؛ هر هفت بخش طراحی را کنار هم می‌بینید.</div>' +
          '<div class="lab-options-grid">' +
            '<div class="lab-option">' + icon('layers') + '<h3>ویرایش صفحه</h3><p>روی هر بخش در پیش‌نمایش یا فهرست ساختار کلیک کنید تا تنظیمات همان بخش باز شود.</p></div>' +
            '<div class="lab-option">' + icon('sliders') + '<h3>طراحی سراسری</h3><p>رنگ، نوشتار، قالب و مناسبت؛ روی تمام صفحه‌های فروشگاه.</p></div>' +
            '<div class="lab-option">' + icon('spark') + '<h3>آزمایشگاه</h3><p>ترکیب‌های تازه را موقت ببینید و فقط اگر دوست داشتید در پیش‌نویس اعمال کنید.</p></div>' +
            '<div class="lab-option">' + icon('globe') + '<h3>انتشار</h3><p>پیش‌نویس را به نسخهٔ عمومی تبدیل می‌کند؛ تا آن لحظه مشتری‌ها طرح قبلی را می‌بینند.</p></div>' +
          '</div><div class="section-divider"></div><p class="small muted">Ctrl / ⌘ + Z: واگرد · Ctrl / ⌘ + Shift + Z: بازگردانی · Escape: بستن پنجره</p>';
        foot = btn('close-modal', 'متوجه شدم', '', 'primary');
        break;
      case 'media-editor':
        cls = 'media-modal';
        title = esc(m.title || 'ویرایش');
        body = '<div class="media-status" data-rs-media-status role="alert" hidden></div>' +
          '<div id="r4MediaModalSlot" data-rs-media-slot aria-live="polite"><p class="modal-message"><i class="spinner"></i> در حال بارگذاری فرم…</p></div>';
        foot = '<div class="media-discard" data-rs-media-discard role="alertdialog" aria-label="تأیید بستن" hidden>' +
            '<p>تغییرات ذخیره‌نشده از بین می‌رود. ادامه می‌دهید؟</p>' +
            '<div class="media-foot-buttons">' + btn('media-keep', 'ادامهٔ ویرایش', '', 'primary') + btn('media-discard', 'دور انداختن تغییرات', '', 'outline danger') + '</div></div>' +
          '<div class="media-foot-buttons" data-rs-media-actions>' + btn('close-modal', 'انصراف', '', 'outline') +
            '<button type="submit" form="r4MediaForm" id="r4MediaSave" class="primary" disabled>ذخیره</button></div>';
        break;
      default:
        return;
    }
    modalRoot.innerHTML = '<div class="modal-backdrop"><section class="modal ' + cls + '" role="dialog" aria-modal="true" aria-labelledby="rsDialogTitle">' +
      '<header class="modal-head"><div><h2 id="rsDialogTitle">' + title + '</h2>' + (sub ? '<p>' + sub + '</p>' : '') + '</div>' +
      btn('close-modal', '', 'close', 'icon-btn', 'aria-label="بستن پنجره" ' + (busy || ui.publishing ? 'disabled' : '')) + '</header>' +
      top + '<div class="modal-body">' + body + '</div>' + (foot ? '<footer class="modal-foot">' + foot + '</footer>' : '') + '</section></div>';

    if (m.type === 'add-section' || m.type === 'add-row' || m.type === 'add-cell') {
      // The chooser markup is the server-rendered one from the Structure
      // panel (its controls keep the R4 hooks R4 handles).
      var slot = modalRoot.querySelector('[data-rs-add-section-slot]');
      var template = structurePanel ? structurePanel.querySelector('template[data-rs-add-section-template]') : null;
      if (slot && template) slot.appendChild(template.content.cloneNode(true));
      if (m.type === 'add-cell' && slot) {
        // Cell mode: ONLY the library cards remain. The page-end controls (showcase choices, the legacy select and «افزودن به انتهای صفحه»)
        // are removed so nothing in this dialog can add to the end of the page; a card goes to cell.add_section for this Cell.
        $all('[data-r4-showcase], #r4StructureAddButton, .section-divider', slot).forEach(function (node) { node.remove(); });
        $all('[data-rastisi-action="library-add"]', slot).forEach(function (card) { card.setAttribute('data-rastisi-action', 'cell-add'); });
        var pageEndSelect = slot.querySelector('#r4StructureAddSelect');
        if (pageEndSelect && pageEndSelect.closest('label')) pageEndSelect.closest('label').remove();
      }
    }
    if (m.type === 'add-section' || m.type === 'add-row') {
      var rowSlot = modalRoot.querySelector('[data-rs-add-row-slot]');
      var rowTemplate = structurePanel ? structurePanel.querySelector('template[data-rs-add-row-template]') : null;
      if (rowSlot && rowTemplate) rowSlot.appendChild(rowTemplate.content.cloneNode(true));
    }
    if (restoreFocus) {
      var target = null;
      if (focusControl) target = modalRoot.querySelector('[data-control="' + focusControl + '"]');
      else if (focusAction) {
        target = $all('[data-rastisi-action="' + focusAction + '"]', modalRoot).filter(function (b) {
          return (b.getAttribute('data-theme-key') || b.getAttribute('data-key') || b.getAttribute('data-filter')) === focusKey;
        })[0];
      }
      if (target) target.focus({ preventScroll: true });
    }
  }

  // Lifecycle confirmations (reset page / reset storefront) use the
  // workspace dialog instead of the browser prompt.
  // V5-RESIZE — the narrow, read-mostly surface the on-canvas layer (r4_resize.js: contextual toolbar + resize handles) needs from this file.
  // It owns no state of its own: selection, dialogs and toasts stay HERE, every write still goes through R4's mutation queue.
  R4.studio = {
    notify: notify,
    icon: icon,
    blocked: function () { return Boolean(ui.modal || ui.lab.active || ui.publishing || ui.mode === 'inspector'); },
    selectedId: function () { return ui.selectedSectionId == null ? null : String(ui.selectedSectionId); },
    rowState: function (id) {
      var row = rowFor(id);
      if (!row) return null;
      var up = row.querySelector('[data-r4-structure-move="up"]');
      var down = row.querySelector('[data-r4-structure-move="down"]');
      var dup = row.querySelector('[data-r4-structure-duplicate]');
      var rm = row.querySelector('[data-r4-structure-remove]');
      return {
        locked: row.getAttribute('data-rs-section-locked') === 'true',
        canUp: Boolean(up && !up.disabled), canDown: Boolean(down && !down.disabled),
        canDuplicate: Boolean(dup && !dup.disabled), canRemove: Boolean(rm && !rm.disabled),
      };
    },
    edit: function (id) { R4.emit('r4:direct-edit', { sectionId: id }); R4.openSection(id); },
    command: function (id, command) { ui.selectedSectionId = String(id); sectionCommand(command); },
    askRemove: function (id) { if (!ui.modal) openModal('remove-section', { sectionId: id }); },
    clearSelection: function () { ui.selectedSectionId = null; markSelectedRow(); R4.previewSelect(null); },
    // V5 Composer (r4_composer.js): the same entry points the canvas chips and the structure drawer already use, exposed for the layers tree
    addToCell: function (cellId) { openCellAdd(cellId); },
    openGlobal: function (region) { focusGlobalRegion(region === 'footer' ? 'footer' : 'header'); },
    select: function (id) { R4.previewSelect(id); R4.emit('r4:section-selected', { sectionId: id }); },
  };

  R4.confirm = function (message) {
    return new Promise(function (resolve) {
      if (confirmResolver) confirmResolver(false);
      confirmResolver = resolve;
      openModal('confirm', { message: message, title: 'تأیید بازنشانی', acceptLabel: 'بله، بازنشانی کن' });
    });
  };

  // ---- publish / discard -------------------------------------------------
  function publish() {
    if (ui.lab.active || ui.publishing) return;
    if (!ui.modal || (ui.modal.type !== 'publish' && ui.modal.type !== 'publish-error')) return;
    ui.modal = { type: 'publish' };
    ui.publishing = true;
    ui.busy = true;
    renderModal();
    renderChrome();
    R4.publish().then(function (result) {
      if (result && result.ok) return; // the workspace reloads
      ui.publishing = false;
      ui.busy = false;
      if (ui.saveState === 'conflict') {
        ui.modal = { type: 'save-issue' };
      } else {
        ui.modal = { type: 'publish-error' };
      }
      renderModal();
      renderChrome();
    });
  }

  function discard() {
    if (ui.lab.active || ui.busy) return;
    ui.busy = true;
    renderModal();
    R4.discard().then(function (result) {
      if (result && result.ok) return; // the workspace reloads
      ui.busy = false;
      renderChrome();
      closeModal();
      if (ui.saveState !== 'conflict') notify('کنار گذاشتن پیش‌نویس انجام نشد؛ دوباره تلاش کنید.');
    });
  }

  function historyCommand(command) {
    if (ui.lab.active) return;
    var run = command === 'redo' ? R4.redo : R4.undo;
    run().then(function (result) {
      if (result && result.ok && !result.changed) notify(command === 'redo' ? 'چیزی برای بازگردانی نیست.' : 'چیزی برای واگرد نیست.');
    });
  }

  // ---- click routing (UI actions only) -----------------------------------
  // Actions owned by r4_editor.js listeners on the same element are NOT
  // handled here (device buttons, #r4UndoButton/#r4RedoButton, section rows,
  // add-section choices, theme/global fields): one event, one operation.
  root.addEventListener('click', function (evt) {
    var el = evt.target.closest('[data-rastisi-action]');
    if (!el || el.disabled || !root.contains(el)) return;
    var action = el.getAttribute('data-rastisi-action');
    if (ui.busy && ['panel-toggle', 'panel-close', 'show-base', 'show-candidate', 'close-modal'].indexOf(action) === -1) return;
    switch (action) {
      case 'structure':
        // the top-bar button toggles the drawer; the same action elsewhere always opens it
        if (el.closest('.top-nav') && ui.mode === 'structure' && ui.panelVisible) closeDrawer();
        else setMode('structure', { drawer: true });
        break;
      case 'section-settings':
        if (R4.inspectorOpen) break;
        if (ui.selectedSectionId != null && rowFor(ui.selectedSectionId)) R4.openSection(Number(ui.selectedSectionId));
        else { notify('ابتدا یک بخش را در پیش‌نمایش یا فهرست «ساختار صفحه» انتخاب کنید.'); setMode('structure', { drawer: true }); }
        break;
      case 'row-select': {
        var rowEl = el.closest('[data-r4-structure-row]');
        if (!rowEl) break;
        ui.selectedSectionId = rowEl.getAttribute('data-r4-structure-section-id');
        markSelectedRow();
        if (R4.previewSelect) R4.previewSelect(Number(ui.selectedSectionId));
        break;
      }
      case 'workspace-backdrop': if (R4.inspectorOpen) R4.closeInspector(); break;
      case 'global':
        if (el.hasAttribute('data-rs-global-focus')) focusGlobalRegion(el.getAttribute('data-rs-global-focus'));
        else if (el.closest('.top-nav') && ui.mode === 'global' && ui.panelVisible) closeDrawer();
        else setMode('global');
        break;
      case 'lab': setMode('lab'); break;
      case 'help': openModal('help'); break;
      case 'templates': openTemplateGallery(); break;
      case 'master-studio': if (!ui.lab.active) openModal('master-studio'); break;
      case 'customer-studio': if (ui.modal) closeModal(); break;
      case 'panel-close': closeDrawer(); break;
      case 'global-tab': setGlobalTab(el.getAttribute('data-tab')); break;
      case 'add-section': openModal('add-section'); break;
      case 'add-row': openModal('add-row'); break;
      case 'open-add-section': openModal('add-section'); break;
      case 'section-library':
        setSectionLibrary(sectionLibrary.hidden, true);
        break;
      case 'section-library-close':
        setSectionLibrary(false, true);
        break;
      case 'section-library-insert':
        if (sectionLibraryAdding) break;
        sectionLibraryAdding = true;
        el.disabled = true;
        R4.addSection(el.dataset.key).then(function (result) {
          if (result && result.ok) notify('بخش به پیش‌نویس این صفحه اضافه شد.');
          else if (!result || !result.message) notify('بخش اضافه نشد.');
        }).catch(function () {
          notify('نتیجهٔ درج مشخص نشد؛ وضعیت پیش‌نویس را بررسی کنید.');
        }).finally(function () {
          sectionLibraryAdding = false;
          el.disabled = false;
        });
        break;
      case 'add-tab': {
        // UI-only: switch the visible pane of the add dialog; nothing is written.
        var tabName = el.getAttribute('data-tab') === 'layout' ? 'layout' : 'sections';
        if (ui.modal) ui.modal.tab = tabName;
        $all('[data-rastisi-action="add-tab"]', modalRoot).forEach(function (t) {
          var on = t.getAttribute('data-tab') === tabName;
          t.classList.toggle('active', on);
          t.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        $all('[data-rs-add-pane]', modalRoot).forEach(function (pane) { pane.hidden = pane.getAttribute('data-rs-add-pane') !== tabName; });
        break;
      }
      case 'composer-add-row': if (R4.composer) R4.composer.addRow(); break;
      case 'composer-panel': if (R4.composer) R4.composer.togglePanel(); break;
      case 'cell-add': {
        // V5-LAYOUT-ATOMIC: a library card inside the «add content to this Cell» dialog -> the existing cell.add_section for THAT Cell.
        var cellKey = el.getAttribute('data-rs-library-key');
        if (!cellKey || cellAdding || !ui.modal || ui.modal.type !== 'add-cell') break;
        cellAdding = true;
        R4.addSection(cellKey, ui.modal.cellId).then(function (added) {
          cellAdding = false;
          closeModal();
          if (added && added.ok) notify('بخش تازه به همین خانه اضافه شد.');
          else if (!added || !added.message) notify('بخش اضافه نشد؛ هیچ تغییری ذخیره نشد.');
        });
        break;
      }
      case 'library-add': {
        // V5 block library card: forward to the SAME controls the select chooser uses — r4_editor.js stays the only writer.
        var libScope = el.closest('[data-r4-add-section]');
        var libSelect = libScope ? libScope.querySelector('#r4StructureAddSelect') : null;
        var libButton = libScope ? libScope.querySelector('#r4StructureAddButton') : null;
        var libKey = el.getAttribute('data-rs-library-key');
        if (libSelect && libButton && libKey) {
          libSelect.value = libKey;
          if (libSelect.value === libKey) libButton.click();
        }
        break;
      }
      case 'open-announcement': {
        // V5 «نوار اطلاعیه» library card: creates NO section. It switches the ONE header announcement strip on (one header.update — one Revision,
        // Undo-able) and opens the strip in the standard settings workspace, exactly like a click on it in the preview.
        closeModal(false);
        var annSwitch = document.querySelector('#r4GlobalDesign [data-r4-global-field="announcement_enabled"]');
        var enable = annSwitch && !annSwitch.checked
          ? R4.enqueueMutation({ type: 'header.update', patch: { announcement_enabled: true } }).then(function (result) { if (result && result.ok) R4.refreshPreview(); })
          : Promise.resolve();
        enable.then(function () { if (R4.announcement) R4.announcement.open('content'); });
        break;
      }
      case 'edit-announcement': break;      // handled by r4_announcement.js (the entry button of the global panel)
      case 'section-enable': sectionCommand('toggle_active'); break;
      case 'section-lock': sectionCommand('toggle_locked'); break;
      case 'section-up': sectionCommand('up'); break;
      case 'section-down': sectionCommand('down'); break;
      case 'section-duplicate': sectionCommand('duplicate'); break;
      case 'section-reset': sectionCommand('reset_to_baseline'); break;
      case 'section-move-cell': {
        var cellSelect = $('[data-rs-move-cell]');
        if (cellSelect && cellSelect.value) sectionCommand('move_to_cell', { cellId: cellSelect.value });
        break;
      }
      case 'section-remove': openModal('remove-section', { sectionId: ui.selectedSectionId }); break;
      case 'remove-container': {
        var rmId = Number(el.getAttribute('data-container-id'));
        if (!rmId || el.disabled) break;
        if (ui.lab.active) { notify('ابتدا آزمایش را اعمال کنید یا از آن خارج شوید.'); break; }
        openModal('remove-container', { containerId: rmId, members: Number(el.getAttribute('data-container-members') || 0) });
        break;
      }
      case 'confirm-remove-container': {
        var rmTarget = ui.modal && ui.modal.containerId;
        var rmHadContent = Number(ui.modal && ui.modal.members) > 0;
        closeModal(false);
        if (rmTarget) {
          R4.enqueueStructuralMutation({ type: 'container.remove', container_id: rmTarget }).then(function (removed) {
            if (removed && removed.ok) notify(rmHadContent ? 'چیدمان برداشته شد؛ همهٔ بخش‌ها حفظ شدند. هنوز منتشر نشده است.' : 'چیدمان خالی حذف شد. هنوز منتشر نشده است.');
            else if (!removed || !removed.message) notify('چیدمان حذف نشد؛ هیچ تغییری ذخیره نشد.');
          });
        }
        break;
      }
      case 'confirm-remove': {
        var removeId = ui.modal && ui.modal.sectionId;
        closeModal(false);
        if (removeId != null) R4.sectionCommand(removeId, 'remove');
        break;
      }
      case 'confirm-accept':
        if (ui.modal) ui.modal.accepted = true;
        closeModal(false);
        break;
      case 'close-modal': closeModal(); break;
      case 'media-keep': toggleMediaDiscardPrompt(false); break;
      case 'media-discard': closeModal(true, true); break;
      case 'template-filter':
        ui.filter = el.getAttribute('data-filter') || 'all';
        renderModal();
        break;
      case 'preview-template': previewTemplate(el.getAttribute('data-key')); break;
      case 'cancel-template-preview': cancelTemplatePreview(); break;
      case 'switch-template': switchTemplate(el.getAttribute('data-key')); break;
      case 'apply-template-hero': applyTemplatePart('hero', el.getAttribute('data-key')); break;
      case 'confirm-template-replace': {
        var replaceModal = ui.modal || {};
        var replaceKey = replaceModal.key;
        var replaceLocked = Boolean(replaceModal.locked);
        ui.modal = null;
        if (app) app.inert = app.hasAttribute("data-rs-app-locked");
        modalRoot.innerHTML = '';
        switchTemplate(replaceKey, { confirm_replace: true, allow_locked: replaceLocked });
        break;
      }
      case 'public-preview': openDraftPreview(); break;
      case 'view-published':
        if (ui.lab.active) { notify('ابتدا آزمایش را اعمال کنید یا از آن خارج شوید.'); return; }
        if (DATA.public_url) window.open(DATA.public_url, '_blank', 'noopener');
        break;
      case 'history': openModal('history'); refreshStatus(); break;
      case 'history-undo': historyCommand('undo'); break;
      case 'history-redo': historyCommand('redo'); break;
      case 'publish': if (!ui.lab.active) openModal('publish'); break;
      case 'confirm-publish': publish(); break;
      case 'discard': openModal('discard'); break;
      case 'confirm-discard': discard(); break;
      case 'save-issue': openModal('save-issue'); break;
      case 'save-reload': window.location.reload(); break;
      // Design Lab — every operation is R4.lab (r4_editor.js).
      case 'start-lab': R4.lab.start(); break;
      case 'restart-lab': openModal('restart-lab'); break;
      case 'confirm-restart': closeModal(false); R4.lab.restart(); break;
      case 'confirm-exit': {
        var next = (ui.modal && ui.modal.nextMode) || 'structure';
        var navigate = ui.modal && ui.modal.navigate;
        closeModal(false);
        R4.lab.exit();
        if (navigate) window.location.assign(navigate);
        else setMode(next);
        break;
      }
      case 'random-mix': R4.lab.randomMix(); break;
      case 'random-family': R4.lab.randomizeFamily(el.getAttribute('data-family')); break;
      case 'lock-family': R4.lab.toggleLock(el.getAttribute('data-family')); break;
      case 'focus-family': focusPreviewFamily(el.getAttribute('data-family')); break;
      case 'show-base': R4.lab.showBase(); break;
      case 'show-candidate': R4.lab.showCandidate(); break;
      case 'apply-candidate': R4.lab.apply(); break;
      case 'lab-theme': openModal('lab-theme'); break;
      case 'lab-diffs': openModal('lab-diffs'); break;
      case 'lab-options': openModal('lab-options'); break;
      case 'lab-set-theme': {
        var key = el.getAttribute('data-theme-key');
        if (key === THEME_NONE) R4.lab.removeTheme();
        else R4.lab.setTheme(key, candidateTheme().intensity || 'balanced');
        break;
      }
      case 'lab-remove-theme': R4.lab.removeTheme(); break;
      case 'dock-reset': closeModal(false); R4.lab.resetToBase(); break;
      case 'dock-dna': closeModal(false); R4.lab.returnToTemplateDna(); break;
      case 'dock-exit':
        closeModal(false);
        if (ui.lab.diffs && ui.lab.diffs.length) openModal('exit-lab', { nextMode: 'structure' });
        else { R4.lab.exit(); setMode('structure'); }
        break;
      case 'dock-compare':
        closeModal(false);
        if (ui.lab.compareBase) R4.lab.showCandidate(); else R4.lab.showBase();
        break;
      default: break;
    }
  });

  // Showcase / add choices inside the dialog: R4 performs the mutation; the
  // dialog simply closes.
  modalRoot.addEventListener('click', function (evt) {
    var choice = evt.target.closest('[data-r4-showcase-choice], #r4StructureAddButton');
    if (!choice || !ui.modal || (ui.modal.type !== 'add-section' && ui.modal.type !== 'add-row')) return;
    if (choice.id === 'r4StructureAddButton') {
      var select = modalRoot.querySelector('#r4StructureAddSelect');
      if (!select || !select.value) { notify('یک بخش انتخاب کنید.'); return; }
    }
    setTimeout(function () { closeModal(); notify('بخش تازه به انتهای صفحه اضافه شد.'); }, 0);
  });

  // V5-LAYOUT-ATOMIC — the «چیدمان» tab builds ONE Container through the single canonical ``container.add`` mutation: one request,
  // one Revision, one Undo step. Choosing content is optional — with nothing chosen the Cells are created EMPTY and are filled later
  // (from the canvas or «خانه‌های خالی»). If content IS chosen, the server creates every Block inside the same transaction, so a
  // refusal in any Block rolls the whole build back: no half-built layout. The radio carries the ENGINE preset (validated server-side).
  function syncRowForm(form) {
    var picked = form.querySelector('input[name="rs_row_layout"]:checked');
    var labels = picked && picked.getAttribute('data-rs-slot-labels') ? picked.getAttribute('data-rs-slot-labels').split('|') : [];
    var defaults = ['بخش ستون اول (راست)', 'بخش ستون دوم (چپ)', 'بخش سوم', 'بخش چهارم'];
    var slots = labels.length || 2;
    $all('[data-rs-slot-field]', form).forEach(function (field) {
      var index = Number(field.getAttribute('data-rs-slot-field'));
      field.hidden = index >= slots;
      var text = field.querySelector('[data-rs-slot-label]');
      if (text) text.textContent = labels[index] || defaults[index];
    });
    // a READY-MADE sample only pre-selects the ordinary section pickers (nothing else): every pick stays editable before building, and a
    // section the page cannot take (not in the picker) is simply left empty. Leaving a sample clears what the sample had chosen.
    var pickers = ['[data-rs-add-row-first]', '[data-rs-add-row-second]', '[data-rs-add-row-third]', '[data-rs-add-row-fourth]'].map(function (sel) { return form.querySelector(sel); });
    var sample = picked && picked.getAttribute('data-rs-sample-sections');
    if (sample) {
      sample.split(',').forEach(function (key, index) {
        var select = pickers[index];
        if (!select) return;
        select.value = Array.prototype.some.call(select.options, function (o) { return o.value === key; }) ? key : '';
      });
      form.setAttribute('data-rs-sample-applied', '1');
    } else if (form.getAttribute('data-rs-sample-applied') === '1') {
      pickers.forEach(function (select) { if (select) select.value = ''; });
      form.removeAttribute('data-rs-sample-applied');
    }
  }

  var layoutBuilding = false;   // double-click / repeated submit guard (the server additionally answers a replayed base_revision with 409)

  modalRoot.addEventListener('submit', function (evt) {
    var form = evt.target.closest('[data-rs-add-row-form]');
    if (!form) return;
    evt.preventDefault();
    if (layoutBuilding) return;
    var layout = form.querySelector('input[name="rs_row_layout"]:checked');
    if (!layout) { notify('یک چیدمان را انتخاب کنید.'); return; }
    var engineLayout = layout.getAttribute('data-rs-engine-layout') || layout.value;
    var cellMap = (layout.getAttribute('data-rs-slot-cells') || '0,1').split(',').map(Number);
    var picks = ['[data-rs-add-row-first]', '[data-rs-add-row-second]', '[data-rs-add-row-third]', '[data-rs-add-row-fourth]'].map(function (selector) {
      var select = form.querySelector(selector);
      return select ? select.value : '';
    });
    var cellCount = Math.max.apply(null, cellMap) + 1;
    var cells = [];
    for (var c = 0; c < cellCount; c += 1) cells.push([]);
    var anyContent = false;
    picks.forEach(function (key, index) {
      if (key && cellMap[index] !== undefined) { cells[cellMap[index]].push(key); anyContent = true; }
    });
    var mutation = { type: 'container.add', page_type: root.getAttribute('data-r4-page-type') || 'home', layout_key: engineLayout };
    if (anyContent) mutation.cells = cells;
    var spansAttr = layout.getAttribute('data-rs-slot-spans');
    if (spansAttr) mutation.spans = spansAttr.split(',').map(Number);      // per-Cell widths (e.g. 4/2/4/2) ride in the SAME container.add
    var submit = form.querySelector('[data-rs-add-row-submit]');
    layoutBuilding = true;
    if (submit) { submit.disabled = true; submit.textContent = 'در حال ساختن چیدمان…'; }
    R4.enqueueStructuralMutation(mutation).then(function (result) {
      layoutBuilding = false;
      closeModal();
      if (result && result.ok) {
        notify('چیدمان به انتهای صفحه اضافه شد. هنوز منتشر نشده است. عرض خانه‌ها را با کشیدن مرزشان تغییر دهید؛ تنظیمات موبایل، فاصله، ارتفاع و تراز در «ردیف‌ها و ستون‌بندی» است.' + (anyContent ? '' : ' خانه‌ها خالی‌اند؛ از روی بوم به هر خانه بخش اضافه کنید.'));
      } else if (!result || !result.message) {
        notify('چیدمان ساخته نشد؛ هیچ تغییری ذخیره نشد.');   // a refusal that names its cause is already shown by R4 (nothing was saved either way)
      }
    }, function () {
      layoutBuilding = false;
      notify('نتیجهٔ ساخت چیدمان مشخص نشد؛ صفحه را تازه کنید و وضعیت را ببینید.');
    });
  });

  // V5-LAYOUT-ATOMIC — a click on an empty Cell (or on «افزودن بخش به همین خانه» inside a Cell) in the canvas opens the dialog below, which adds
  // content to THAT Cell only (R4.addSection(key, cellId) -> the existing cell.add_section), never to the page end.
  // preview.html's own click interceptor swallows every <button> click in edit mode before its sfb:addToCell post can run, and that file is
  // protected; so the Studio listens on the (same-origin) preview WINDOW in the capture phase, which fires before the document-level
  // handlers. Read-only: it only reads the clicked element's cell id. The sfb:addToCell message path stays supported too.
  function openCellAdd(cellId) {
    cellId = Number(cellId);
    if (!cellId || ui.lab.active || ui.modal) return;
    openModal('add-cell', { cellId: cellId });
  }
  function bindCanvasCellChips(frame) {
    var win = null;
    try { win = frame && frame.contentWindow; if (!win || !win.document) return; } catch (e) { return; }
    if (win.__rsCellChips) return;
    win.__rsCellChips = true;
    win.addEventListener('click', function (evt) {
      if (win.document.documentElement.getAttribute('data-sfb-builder-mode') === 'preview') return;
      // «حذف چیدمان خالی» inside a fully empty layout (it lives in an empty Cell, never over a Section): confirm in the Studio dialog
      var removeBtn = evt.target && evt.target.closest ? evt.target.closest('[data-container-remove]') : null;
      if (removeBtn) {
        evt.preventDefault();
        evt.stopPropagation();
        if (!ui.lab.active && !ui.modal) openModal('remove-container', { containerId: Number(removeBtn.getAttribute('data-container-remove')), members: 0 });
        return;
      }
      var chip = evt.target && evt.target.closest ? evt.target.closest('[data-empty-cell], [data-cell-add]') : null;
      if (!chip) return;
      evt.preventDefault();
      evt.stopPropagation();
      openCellAdd(chip.getAttribute('data-empty-cell') || chip.getAttribute('data-cell-add'));
    }, true);
  }
  // R4 refreshes the preview by loading a cloned «twin» iframe and swapping it in, so the frame element changes after every mutation.
  // `load` does not bubble: listen in the capture phase and bind each preview frame (the clone keeps data-rs-draft-src) once, when it loads.
  document.addEventListener('load', function (evt) {
    var frame = evt.target;
    if (frame && frame.tagName === 'IFRAME' && frame.hasAttribute('data-rs-draft-src')) bindCanvasCellChips(frame);
  }, true);
  bindCanvasCellChips(document.getElementById('r4PreviewFrame'));
  window.addEventListener('message', function (evt) {
    var frame = document.getElementById('r4PreviewFrame');
    if (!frame || evt.source !== frame.contentWindow || evt.origin !== window.location.origin) return;
    if (!evt.data || evt.data.type !== 'sfb:addToCell') return;
    openCellAdd(evt.data.cellId);
  });
  var cellAdding = false;
  var sectionLibraryAdding = false;
  var sectionLibrary = $('#r4-v4-section-library');
  var sectionLibraryToggle = $('[data-rastisi-action="section-library"]');

  function setSectionLibrary(open, focus) {
    if (!sectionLibrary) return;
    if (open) {
      if (R4.composer) R4.composer.closePanel();
      if (ui.panelVisible) closeDrawer();
      R4.emit('r4:sections-opened');
    }
    sectionLibrary.hidden = !open;
    sectionLibraryToggle.setAttribute('aria-expanded', String(open));
    if (focus) (open ? sectionLibrary.querySelector('[data-control="library-search"]') : sectionLibraryToggle).focus();
  }

  root.addEventListener('r4:layers-opened', function () { setSectionLibrary(false); });
  root.addEventListener('click', function (evt) {
    if (evt.target.closest('[data-rail]:not([data-rail="sections"])')) setSectionLibrary(false);
  });

  modalRoot.addEventListener('click', function (evt) {
    if (evt.target.classList && evt.target.classList.contains('modal-backdrop') && !ui.busy) closeModal();
  });

  // V5 block library search: pure presentation — hides/shows already-rendered cards by title or category; no request, no write.
  function normalizeSearch(text) {
    return String(text || '').toLowerCase().replace(/ي/g, 'ی').replace(/ك/g, 'ک').replace(/[\u200c\s]+/g, ' ').trim();
  }
  function filterLibrary(input) {
    var scope = input.closest('.rs-add-section');
    if (!scope) return;
    var needle = normalizeSearch(input.value);
    var visibleTotal = 0;
    // suggestion choices and library cards share one filter (title + category); a group with no visible item hides entirely
    $all('[data-rs-library-group]', scope).forEach(function (group) {
      var visibleInGroup = 0;
      $all('[data-rs-library-label]', group).forEach(function (item) {
        var haystack = normalizeSearch(item.getAttribute('data-rs-library-label') + ' ' + item.getAttribute('data-rs-library-category'));
        var match = !needle || haystack.indexOf(needle) !== -1;
        item.hidden = !match;
        if (match) visibleInGroup += 1;
      });
      group.hidden = visibleInGroup === 0;
      if (visibleInGroup && needle && group.tagName === 'DETAILS') group.open = true;
      visibleTotal += visibleInGroup;
    });
    var empty = $('[data-rs-library-empty]', scope);
    if (empty) empty.hidden = visibleTotal !== 0;
  }

  root.addEventListener('input', function (evt) {
    if (evt.target.getAttribute('data-control') === 'library-search') { filterLibrary(evt.target); return; }
    if (evt.target.getAttribute('data-control') === 'template-search') {
      ui.query = evt.target.value;
      var grid = modalRoot.querySelector('[data-rs-gallery-grid]');
      if (grid) grid.innerHTML = templateTiles();
    }
  });

  modalRoot.addEventListener('change', function (evt) {
    if (evt.target.name !== 'rs_row_layout') return;
    var rowForm = evt.target.closest('[data-rs-add-row-form]');
    if (rowForm) syncRowForm(rowForm);
  });

  root.addEventListener('change', function (evt) {
    var control = evt.target.getAttribute('data-control');
    if (control === 'zoom' && R4.setZoom) R4.setZoom(evt.target.value);
    if (control === 'lab-intensity') {
      var theme = candidateTheme();
      if (theme.key && theme.key !== THEME_NONE) R4.lab.setTheme(theme.key, evt.target.value);
    }
    if (control === 'page') {
      var target = new URL(window.location.href);
      target.searchParams.set('page', evt.target.value);
      target.searchParams.delete('resource');
      target.searchParams.delete('studio_notice');
      if (ui.lab.active) {
        evt.target.value = DATA.page_type;
        openModal('exit-lab', { navigate: target.pathname + target.search });
        return;
      }
      window.location.assign(target.pathname + target.search);
    }
  });

  // ---- keyboard ----------------------------------------------------------
  document.addEventListener('keydown', function (evt) {
    // Escape only closes presentation layers (dialog first, then the admin
    // navigation overlay). It never mutates, never discards, never exits the
    // Design Lab and never answers a confirmation with "yes".
    var pickerOpen = document.getElementById('r4ResourcePicker');
    if (evt.key === 'Escape' && !ui.modal && ui.mode === 'inspector' && R4.inspectorOpen && !(pickerOpen && !pickerOpen.hidden) && root.dataset.r4SidebarExpanded !== 'true') {
      evt.preventDefault();
      R4.closeInspector();
      return;
    }
    if (evt.key === 'Tab' && !ui.modal && ui.mode === 'inspector' && !(pickerOpen && !pickerOpen.hidden)) {
      trapWorkspaceFocus(evt);
      return;
    }
    if (evt.key === 'Escape' && !ui.modal && ui.panelVisible && ui.mode !== 'inspector' && ui.mode !== 'lab' && root.dataset.r4SidebarExpanded !== 'true') {
      evt.preventDefault();
      closeDrawer();
      return;
    }
    if (evt.key === 'Escape' && !ui.modal && root.dataset.r4SidebarExpanded === 'true') {
      var sidebarToggle = document.getElementById('r4SidebarToggle');
      if (sidebarToggle) { sidebarToggle.click(); sidebarToggle.focus(); }
      return;
    }
    if (evt.key === 'Escape' && !ui.modal && sectionLibrary && !sectionLibrary.hidden) {
      evt.preventDefault();
      setSectionLibrary(false, true);
      return;
    }
    if (evt.key === 'Escape' && ui.modal && !ui.busy && !ui.publishing) {
      evt.preventDefault();
      closeModal();
      return;
    }
    if (evt.key === 'Tab' && ui.modal) {
      // Visible controls only: inactive tab panels (display:none) and hidden
      // discard prompts are never focus-trap boundaries.
      var focusable = $all('.modal button:not(:disabled), .modal input:not(:disabled), .modal select:not(:disabled), .modal textarea:not(:disabled), .modal summary, .modal [tabindex="0"]', modalRoot).filter(function (el) {
        return el.getClientRects().length > 0 && !el.closest('[hidden]');
      });
      if (!focusable.length) return;
      var inside = document.activeElement && modalRoot.contains(document.activeElement);
      var first = focusable[0], last = focusable[focusable.length - 1];
      if (!inside) {
        evt.preventDefault();
        (evt.shiftKey ? last : first).focus();
      } else if (evt.shiftKey && document.activeElement === first) {
        evt.preventDefault();
        last.focus();
      } else if (!evt.shiftKey && document.activeElement === last) {
        evt.preventDefault();
        first.focus();
      }
      return;
    }
    if ((evt.ctrlKey || evt.metaKey) && String(evt.key).toLowerCase() === 'z') {
      var tag = evt.target && evt.target.tagName;
      if (['INPUT', 'TEXTAREA', 'SELECT'].indexOf(tag) !== -1 || (evt.target && evt.target.isContentEditable)) return;
      if (ui.modal || ui.lab.active || ui.busy) return;
      if (evt.shiftKey ? !ui.canRedo : !ui.canUndo) return;
      evt.preventDefault();
      historyCommand(evt.shiftKey ? 'redo' : 'undo');
    }
  });

  // ---- media-editor dialog (heavy entity create/edit) ------------------------
  // The Inspector stays the lightweight contextual surface; creating/editing a
  // media item (Hero slide, banner, story item) is a heavy form, so it opens the
  // SAME canonical server-rendered form (media_views + section_media_form_body)
  // in a large dialog. This layer only presents it: the write is the form's own
  // htmx POST to the existing media endpoint (never an R4.sendMutation, never a
  // second CRUD path). Tabs are navigation only — one form, one Save.
  function mediaSlot() { return modalRoot.querySelector('#r4MediaModalSlot'); }
  function mediaStatus(text) {
    var el = modalRoot.querySelector('[data-rs-media-status]');
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
  }
  function toggleMediaDiscardPrompt(show) {
    var prompt = modalRoot.querySelector('[data-rs-media-discard]');
    var actions = modalRoot.querySelector('[data-rs-media-actions]');
    if (!prompt || !actions) return;
    if (show && !prompt.hidden) show = false; // Escape on the prompt = keep editing
    prompt.hidden = !show;
    actions.hidden = show;
    var target = show ? prompt.querySelector('[data-rastisi-action="media-keep"]')
      : modalRoot.querySelector('#r4MediaSave');
    if (target) target.focus({ preventScroll: true });
  }
  function loadMediaForm() {
    var slot = mediaSlot();
    if (!slot || !ui.media) return;
    if (!window.htmx) { mediaStatus('بارگذاری فرم انجام نشد؛ صفحه را دوباره باز کنید.'); return; }
    window.htmx.ajax('GET', ui.media.url, { target: slot, swap: 'innerHTML', headers: { 'HX-R4-Inline': '1' } });
  }
  function openMediaEditor(trigger) {
    var url = trigger.getAttribute('data-r4-media-open');
    if (!url || ui.modal || ui.busy) return;
    ui.media = { url: url, dirty: false, saving: false };
    openModal('media-editor', { title: trigger.getAttribute('data-r4-media-title') || 'ویرایش' });
    loadMediaForm();
  }
  root.addEventListener('click', function (evt) {
    var trigger = evt.target.closest('[data-r4-media-open]');
    if (trigger && root.contains(trigger)) { evt.preventDefault(); openMediaEditor(trigger); return; }
    // Picking a product from the destination search results changes the form
    // programmatically (no input event), so count it as an edit too.
    if (ui.media && evt.target.closest('#r4MediaModalSlot .dest-product-results')) ui.media.dirty = true;
  });
  function markMediaDirty(evt) {
    if (!ui.media || !evt.target.closest || !evt.target.closest('#r4MediaForm')) return;
    if (evt.target.name === 'q_dest_product') return; // search box text is not a form value
    ui.media.dirty = true;
  }
  modalRoot.addEventListener('input', markMediaDirty);
  modalRoot.addEventListener('change', markMediaDirty);
  // htmx "settles" class/style from the server markup onto any new element whose
  // id matches an OLD element, after the swap — which would wipe the inline
  // display:none Alpine put on the inactive tab panels (same r4MediaPanel-* ids
  // on a failed-save re-render) and show every panel at once. Dropping the old
  // form first leaves nothing to match. Only for a swap that will really
  // happen: a 4xx/5xx must never clear the merchant's form.
  modalRoot.addEventListener('htmx:beforeSwap', function (evt) {
    var d = evt.detail;
    if (ui.media && d && d.target && d.target.id === 'r4MediaModalSlot') {
      // Q5-02: Allow server-rendered HTTP 409 conflict HTML to swap cleanly into the modal DOM
      // without retrying or switching drafts, preserving typed values and recovery link.
      if (d.xhr && d.xhr.status === 409) {
        var ctype = (d.xhr.getResponseHeader && d.xhr.getResponseHeader('Content-Type')) || '';
        var body = d.xhr.responseText || '';
        if (ctype.indexOf('text/html') !== -1 || body.indexOf('data-media-version-conflict') !== -1) {
          d.shouldSwap = true;
          d.isError = false;
        }
      }
      if (d.shouldSwap) d.target.innerHTML = '';
    }
  });
  modalRoot.addEventListener('htmx:afterSwap', function (evt) {
    if (!ui.media || !evt.detail || !evt.detail.target || evt.detail.target.id !== 'r4MediaModalSlot') return;
    // The form that issued a save is REPLACED by this swap, so htmx fires its
    // afterRequest on a detached node that never bubbles here: the swap itself
    // is the request-finished signal.
    ui.media.saving = false;
    var save = modalRoot.querySelector('#r4MediaSave');
    var form = modalRoot.querySelector('#r4MediaForm');
    var isConflict = !!(modalRoot.querySelector('[data-media-version-conflict="1"]') || (form && form.hasAttribute('data-media-conflict-readonly')));
    ui.media.conflict = isConflict;
    if (save) {
      save.disabled = !form || isConflict;
      if (isConflict) save.setAttribute('aria-disabled', 'true');
      else save.removeAttribute('aria-disabled');
    }
    mediaStatus('');
    if (isConflict) {
      var freshLink = modalRoot.querySelector('[data-media-conflict-fresh-link="1"]');
      if (freshLink) { freshLink.focus({ preventScroll: true }); return; }
    }
    // First load, and after a failed save re-renders the form: put focus on the
    // active tab (the server already activated the first invalid field's tab).
    var tab = modalRoot.querySelector('[role="tab"][aria-selected="true"]') || modalRoot.querySelector('[role="tab"]');
    if (tab) tab.focus({ preventScroll: true });
  });
  modalRoot.addEventListener('htmx:beforeRequest', function (evt) {
    if (ui.media && evt.detail && evt.detail.elt && evt.detail.elt.id === 'r4MediaForm') {
      if (ui.media.conflict || evt.detail.elt.hasAttribute('data-media-conflict-readonly')) {
        evt.preventDefault();
        return;
      }
      ui.media.saving = true;
      mediaStatus('');
    }
  });
  modalRoot.addEventListener('htmx:afterRequest', function (evt) {
    if (ui.media && evt.detail && evt.detail.elt && evt.detail.elt.id === 'r4MediaForm') ui.media.saving = false;
  });
  function mediaRequestFailed(evt) {
    if (!ui.media) return;
    if (evt && evt.detail && evt.detail.xhr && evt.detail.xhr.status === 409 && ui.media.conflict) return;
    ui.media.saving = false;
    var slot = mediaSlot();
    if (slot && !slot.querySelector('#r4MediaForm')) slot.innerHTML = '';
    mediaStatus('انجام نشد؛ اتصال یا دسترسی را بررسی کنید و دوباره تلاش کنید. تغییرات شما در فرم حفظ شده است.');
  }
  modalRoot.addEventListener('htmx:responseError', mediaRequestFailed);
  modalRoot.addEventListener('htmx:sendError', mediaRequestFailed);
  modalRoot.addEventListener('htmx:timeout', mediaRequestFailed);
  // "Make defaults editable" lives in the manager (outside the dialog), so the
  // dialog's own error listeners never see it. htmx drops a failed (4xx/5xx /
  // network) response without swapping anything, which would look like "nothing
  // happened" — tell the merchant instead. A 2xx outcome (created / skipped /
  // nothing to adopt) is explained by the notice media_views renders in the list.
  function adoptRequestFailed(evt) {
    var elt = evt.detail && evt.detail.elt;
    if (elt && elt.hasAttribute && elt.hasAttribute('data-r4-media-adopt')) {
      notify('تبدیل تصاویر پیش‌فرض انجام نشد؛ دوباره تلاش کنید.');
    }
  }
  ['htmx:responseError', 'htmx:sendError', 'htmx:timeout'].forEach(function (name) {
    root.addEventListener(name, adoptRequestFailed);
  });
  // Fired by media_views (HX-Trigger-After-Swap) after every successful modal save.
  root.addEventListener('r4:media-modal-saved', function () {
    if (!ui.modal || ui.modal.type !== 'media-editor' || !ui.media) return;
    var url = ui.media.url;
    ui.media.dirty = false;
    ui.media.saving = false;
    closeModal(false, true);
    notify('تغییرات ذخیره شد.');
    // The manager body was just swapped, so the original trigger is gone;
    // return focus to its fresh equivalent.
    var again = null;
    $all('[data-r4-media-open]').forEach(function (el) { if (el.getAttribute('data-r4-media-open') === url) again = el; });
    (again || $('[data-r4-media-open]') || document.body).focus({ preventScroll: true });
  });

  // ---- R4 state events ---------------------------------------------------
  root.addEventListener('r4:savestate', function (evt) {
    var previous = ui.saveState;
    ui.saveState = evt.detail.state;
    renderSaveFeedback();
    if (ui.saveState === 'saved' && previous === 'saving') {
      ui.draftChanged = true;
      scheduleStatusRefresh();
    }
    if (ui.saveState === 'conflict' && !ui.conflictShown) {
      ui.conflictShown = true;
      if (!ui.modal) openModal('save-issue');
      else if (ui.modal.type === 'publish' || ui.modal.type === 'discard') { ui.modal = { type: 'save-issue' }; renderModal(); }
    }
    renderChrome();
  });

  // Selection from the Preview (single click / tap): highlight the structure row, nothing else changes.
  root.addEventListener('r4:section-selected', function (evt) {
    ui.selectedSectionId = String(evt.detail.sectionId);
    markSelectedRow();
  });

  // A direct-edit gesture (double-click / press-and-hold) is about to open settings: the drawer, if open, closes first.
  root.addEventListener('r4:direct-edit', function (evt) {
    ui.selectedSectionId = String(evt.detail.sectionId);
    if (ui.panelVisible && ui.mode !== 'inspector') closeDrawer();
    markSelectedRow();
  });

  root.addEventListener('r4:inspector-opened', function (evt) {
    ui.selectedSectionId = evt.detail.sectionId;
    if (ui.mode === 'template-preview') { ui.previewTemplate = null; R4.showPreview(null); }
    ui.mode = 'inspector';
    ui.panelVisible = false; // the drawer and the settings workspace are mutually exclusive
    renderInspectorChrome();
    markSelectedRow();
    renderChrome();
  });

  root.addEventListener('r4:inspector-closed', function () {
    if (ui.mode === 'inspector') {
      ui.mode = 'structure';
      ui.panelVisible = false; // closing settings returns to the full canvas
      renderChrome();
    }
    markSelectedRow();
  });

  // R4 closes Global Design on its own (e.g. R4.openSection hides it before the Inspector arrives): follow it, otherwise the
  // drawer would stay open over an emptied view.
  root.addEventListener('r4:global-closed', function () {
    if (ui.mode === 'global') {
      ui.mode = 'structure';
      ui.panelVisible = false;
      renderChrome();
    }
  });

  root.addEventListener('r4:global-opened', function () {
    if (ui.mode !== 'global' && !ui.lab.active) {
      ui.mode = 'global';
      ui.panelVisible = true;
      renderChrome();
    }
  });

  root.addEventListener('r4:structure-refreshed', function () {
    var countPill = $('[data-rs-section-count]');
    if (countPill) countPill.textContent = num($all('[data-r4-structure-row]', structurePanel).length) + ' بخش';
    if (ui.structureQuery) filterStructure(ui.structureQuery);
    if (ui.mode === 'inspector') renderInspectorChrome();
    markSelectedRow();
  });

  // The global-design panel is re-rendered from the server after every accepted edit, which used to fold every «سربرگ / فوتر / …» section the
  // merchant had open (so editing a header's six announcement fields meant re-opening it after each one). UI-only: remember which of those
  // <details> are open and re-open them after the refresh. Nothing is stored; nothing is sent.
  var openGlobalDetails = {};
  root.addEventListener('toggle', function (evt) {
    var details = evt.target;
    if (details && details.matches && details.matches('#r4GlobalDesign details[id]')) openGlobalDetails[details.id] = details.open;
  }, true);

  root.addEventListener('r4:global-refreshed', function () {
    if (ui.mode === 'global') setGlobalTab(root.dataset.rsGlobalTab || 'visual');
    Object.keys(openGlobalDetails).forEach(function (id) {
      var details = document.getElementById(id);
      if (details && openGlobalDetails[id] && !details.open) details.open = true;
    });
  });

  root.addEventListener('r4:device', function (evt) {
    var width = $('[data-rs-device-width]');
    if (width) width.textContent = evt.detail.width + ' px';
  });

  root.addEventListener('r4:lab', function (evt) { onLabState(evt.detail); });

  root.addEventListener('r4:lab-applied', function () {
    ui.mode = 'structure';
    ui.draftChanged = true;
    notify('طراحی به پیش‌نویس اعمال شد. برای نمایش عمومی، منتشر کنید.');
    scheduleStatusRefresh();
    renderChrome();
  });

  // Media-publish-dirty repair — the R4-inline media manager (Hero Slides/
  // Banners/Story Rail: add, edit, delete, toggle, move, reorder) is a
  // separate canonical write path from the R4 mutation queue (see
  // ``apps.storefront_builder.media_views``'s own docstring) — it never
  // fires ``r4:savestate``. Its own endpoints set the ``HX-Trigger:
  // r4:media-changed`` response header on every response that actually
  // persisted a publication-visible change (never on a GET, an invalid
  // submission's re-rendered form, or a request that changed nothing);
  // htmx turns that header into exactly this bubbling DOM event on the
  // element that made the request, which bubbles up to this shell root the
  // same way every other R4 state event does. Same optimistic-then-confirm
  // pattern as ``r4:lab-applied`` above: flip the pill immediately, then
  // let ``scheduleStatusRefresh`` confirm against the server's own
  // ``draft_changed`` projection.
  root.addEventListener('r4:media-changed', function () {
    ui.draftChanged = true;
    if (R4.refreshPreview) R4.refreshPreview();
    scheduleStatusRefresh();
    renderChrome();
  });
  // RS-HERO-002: Live hero slide updates apply directly to the storefront
  // without marking the versioned design Draft dirty; refresh preview and let
  // the server status projection confirm whether design changes exist.
  root.addEventListener('r4:live-media-changed', function () {
    if (R4.refreshPreview) R4.refreshPreview();
    scheduleStatusRefresh();
  });

  // ---- initial state -----------------------------------------------------
  (function init() {
    if (root.classList.contains('rs-v4-workspace')) {
      var workspace = root.querySelector('.rs-app > .rs-body');
      workspace.before(workspace.querySelector('.editor-topbar'));
    }
    // Deep links (?panel=appearance|header|footer) already opened Global
    // Design inside R4; follow it.
    if (R4.isGlobalDesignOpen && R4.isGlobalDesignOpen()) { ui.mode = 'global'; ui.panelVisible = true; }
    renderSaveFeedback();
    setGlobalTab(root.dataset.rsGlobalTab || 'visual');
    renderChrome();

    var params = new URLSearchParams(window.location.search);
    var notice = params.get('studio_notice');
    if (notice) {
      params.delete('studio_notice');
      var clean = window.location.pathname + (params.toString() ? '?' + params.toString() : '');
      window.history.replaceState(null, '', clean);
      if (notice === 'published') {
        openModal('published');
        notify('فروشگاه با موفقیت منتشر شد.');
      } else if (notice === 'template') {
        notify('قالب جدید در پیش‌نویس اعمال شد؛ محصولات و رسانه‌های فروشگاه حفظ شدند. برای نمایش عمومی، منتشر کنید.');
      } else if (notice === 'discarded') {
        notify(ui.hasPublished ? 'پیش‌نویس به آخرین نسخهٔ منتشرشده برگشت.' : 'پیش‌نویس به طراحی اولیه برگشت.');
      }
    }

    // Deep link ?open=templates — the one official template gallery lives in this
    // Studio; the old dashboard gallery URL forwards here and opens it directly.
    // UI-only: nothing is written, the param is dropped from the address bar.
    var deepParams = new URLSearchParams(window.location.search);
    if (deepParams.get('open') === 'templates') {
      deepParams.delete('open');
      window.history.replaceState(null, '', window.location.pathname + (deepParams.toString() ? '?' + deepParams.toString() : ''));
      openTemplateGallery();
    }
  })();
})();
