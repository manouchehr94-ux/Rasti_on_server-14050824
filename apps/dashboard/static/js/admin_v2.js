(function () {
  'use strict';

  function normalize(value) {
    return String(value || '')
      .trim()
      .toLocaleLowerCase('fa')
      .replace(/[يى]/g, 'ی')
      .replace(/ك/g, 'ک')
      .replace(/[ۀة]/g, 'ه')
      .replace(/[ؤ]/g, 'و')
      .replace(/[إأ]/g, 'ا')
      .replace(/[\u064B-\u065F\u0670]/g, '')
      .replace(/[\u200c\u200d]/g, ' ')
      .replace(/[\/_\-–—|]+/g, ' ')
      .replace(/\s+/g, ' ');
  }

  function isEmbedded() {
    try {
      return window.self !== window.top || new URL(window.location.href).searchParams.get('embed') === '1';
    } catch (_) {
      return new URL(window.location.href).searchParams.get('embed') === '1';
    }
  }

  function initEmbeddedMode() {
    if (!isEmbedded()) return;
    document.body.classList.add('admin-v2-embedded');
  }

  function makeItem(node, fallbackPath) {
    const title = (node.dataset && node.dataset.title) || node.textContent.trim();
    const path = (node.dataset && node.dataset.path) || fallbackPath || '';
    const keywords = (node.dataset && node.dataset.keywords) || '';
    const icon = (node.dataset && node.dataset.icon) || '↗';
    const href = node.getAttribute('href') || '#';
    const aria = node.getAttribute('aria-label') || '';
    const page = (node.dataset && node.dataset.page) || '';
    return {
      title: title,
      path: path,
      keywords: keywords,
      icon: icon,
      iconUrl: (node.dataset && node.dataset.iconUrl) || '',
      href: href,
      haystack: normalize([title, path, keywords, aria, page].join(' ')),
      normalizedTitle: normalize(title),
      normalizedPath: normalize(path),
    };
  }

  function collectNavigationItems() {
    // Sidebar sections and section tabs are already in the generated
    // palette index (data-palette-skip), so only harvest what it lacks.
    const selectors = [
      '.sidebar a.nav-item[href]',
      '.sidebar a[href][data-page]',
      '.admin-section-tabs a[href]',
      '.settings-nav a[href]',
      '[data-admin-v2-searchable][href]'
    ];
    const nodes = Array.from(document.querySelectorAll(selectors.join(',')));
    return nodes
      .filter((node) => !node.closest('#adminV2CommandIndex'))
      .filter((node) => !node.hasAttribute('data-palette-skip'))
      .filter((node) => {
        const href = node.getAttribute('href') || '';
        return href && href !== '#' && !href.toLowerCase().startsWith('javascript:');
      })
      .map((node) => {
        const inSettings = node.closest('.settings-nav');
        return makeItem(node, inSettings ? 'تنظیمات ← بخش‌های تنظیمات' : 'پنل مدیریت');
      });
  }

  function readIndex() {
    const root = document.getElementById('adminV2CommandIndex');
    const explicit = root
      ? Array.from(root.querySelectorAll('[data-search-item]')).map((node) => makeItem(node, ''))
      : [];
    const merged = explicit.concat(collectNavigationItems());
    const seen = new Set();
    return merged.filter((item) => {
      // One entry per destination; the generated index comes first and wins.
      const key = normalize(item.href);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }

  function rankItems(items, query) {
    const q = normalize(query);
    if (!q) return items.slice(0, 14);
    const tokens = q.split(' ').filter(Boolean);
    return items
      .map((item, order) => {
        const allTokensMatch = tokens.every((token) => item.haystack.includes(token));
        if (!allTokensMatch) return null;
        let score = 0;
        if (item.normalizedTitle === q) score += 120;
        if (item.normalizedTitle.startsWith(q)) score += 70;
        if (item.normalizedTitle.includes(q)) score += 45;
        if (item.normalizedPath.includes(q)) score += 20;
        if (item.haystack.includes(q)) score += 12;
        score += Math.max(0, 10 - order * 0.01);
        return { item: item, score: score, order: order };
      })
      .filter(Boolean)
      .sort((a, b) => b.score - a.score || a.order - b.order)
      .slice(0, 14)
      .map((entry) => entry.item);
  }

  function setExpanded(btn, expanded) {
    const targetId = btn.getAttribute('data-mt-toggle') || btn.getAttribute('aria-controls');
    if (!targetId) return;
    const panel = document.getElementById(targetId);
    if (!panel) return;
    btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    panel.hidden = !expanded;
  }

  function getFocusableElements(container) {
    if (!container) return [];
    const selector = [
      'a[href]',
      'button:not([disabled])',
      'input:not([disabled])',
      'select:not([disabled])',
      'textarea:not([disabled])',
      '[tabindex]:not([tabindex="-1"])'
    ].join(',');
    return Array.from(container.querySelectorAll(selector)).filter(function (el) {
      if (el.closest('[hidden]') || el.hasAttribute('inert')) return false;
      const style = window.getComputedStyle(el);
      return style.display !== 'none' && style.visibility !== 'hidden' && el.getClientRects().length > 0;
    });
  }

  function getVisibleTreeControls(container) {
    return Array.from(
      container.querySelectorAll('button[data-mt-toggle], a[href]')
    ).filter(function (el) {
      return !el.closest('[hidden]') && el.getClientRects().length > 0;
    });
  }

  function initMobileNavigation() {
    const drawer = document.getElementById('adminMobileDrawer');
    const tree = document.getElementById('adminMobileTree');
    const burger = document.getElementById('adminMenuBurger');
    const locRoot = document.getElementById('adminMobileLoc');
    const locToggle = document.getElementById('adminMobileLocToggle');
    const locPanel = document.getElementById('adminMobileLocPanel');
    const mainEl = document.querySelector('.main');
    const desktopSidebar = document.querySelector('.sidebar');

    let restoreFocusOnNextClose = true;

    function isDrawerOpen() {
      return Boolean(drawer && drawer.classList.contains('open'));
    }

    function setBackgroundInert(inert) {
      [mainEl, desktopSidebar].forEach(function (el) {
        if (!el) return;
        if (inert) {
          el.setAttribute('inert', '');
          el.setAttribute('aria-hidden', 'true');
        } else {
          el.removeAttribute('inert');
          el.removeAttribute('aria-hidden');
        }
      });
    }

    function requestCloseDrawer(opts) {
      const shouldRestore = !opts || opts.restoreFocus !== false;
      restoreFocusOnNextClose = shouldRestore;
      setBackgroundInert(false);
      document.body.classList.remove('admin-drawer-open');
      window.dispatchEvent(new CustomEvent('admin-drawer-close'));
    }

    function closeLocPanel(restoreFocus) {
      if (!locToggle || !locPanel) return;
      locToggle.setAttribute('aria-expanded', 'false');
      locPanel.hidden = true;
      if (restoreFocus) locToggle.focus({ preventScroll: true });
    }

    function handleToggleClick(event) {
      const btn = event.target.closest('button[data-mt-toggle]');
      if (!btn) return;
      const expanded = btn.getAttribute('aria-expanded') === 'true';
      setExpanded(btn, !expanded);
    }

    if (tree) {
      tree.addEventListener('click', handleToggleClick);
      tree.addEventListener('keydown', function (event) {
        const current = event.target.closest('button[data-mt-toggle], a[href]');
        if (!current) return;
        const controls = getVisibleTreeControls(tree);
        const idx = controls.indexOf(current);
        if (idx === -1) return;

        if (event.key === 'ArrowDown') {
          event.preventDefault();
          controls[(idx + 1) % controls.length].focus();
        } else if (event.key === 'ArrowUp') {
          event.preventDefault();
          controls[(idx - 1 + controls.length) % controls.length].focus();
        } else if (event.key === 'Home') {
          event.preventDefault();
          controls[0].focus();
        } else if (event.key === 'End') {
          event.preventDefault();
          controls[controls.length - 1].focus();
        } else if (event.key === 'ArrowLeft' && current.hasAttribute('data-mt-toggle')) {
          const isOpen = current.getAttribute('aria-expanded') === 'true';
          if (!isOpen) {
            event.preventDefault();
            setExpanded(current, true);
          } else {
            const panelId = current.getAttribute('data-mt-toggle');
            const panel = panelId ? document.getElementById(panelId) : null;
            const firstChild = panel ? panel.querySelector('button[data-mt-toggle], a[href]') : null;
            if (firstChild) {
              event.preventDefault();
              firstChild.focus();
            }
          }
        } else if (event.key === 'ArrowRight') {
          if (current.hasAttribute('data-mt-toggle') && current.getAttribute('aria-expanded') === 'true') {
            event.preventDefault();
            setExpanded(current, false);
          } else {
            const parentPanel = current.closest('.mt-sublist, .mt-tabs');
            if (parentPanel && parentPanel.id) {
              const parentBtn = tree.querySelector('[aria-controls="' + parentPanel.id + '"]');
              if (parentBtn) {
                event.preventDefault();
                parentBtn.focus();
              }
            }
          }
        }
      });
    }

    // Full focus trap while mobile drawer is open (R02)
    document.addEventListener('keydown', function (event) {
      if (event.key !== 'Tab' || !isDrawerOpen() || !drawer) return;
      const focusables = getFocusableElements(drawer);
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (!drawer.contains(document.activeElement)) {
        event.preventDefault();
        first.focus();
        return;
      }
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });

    if (locRoot && locToggle && locPanel) {
      locToggle.addEventListener('click', function () {
        const next = locToggle.getAttribute('aria-expanded') !== 'true';
        locToggle.setAttribute('aria-expanded', next ? 'true' : 'false');
        locPanel.hidden = !next;
      });
      locPanel.addEventListener('click', handleToggleClick);
    }

    // Resize / breakpoint crossing handler: close drawer & unlock scroll on >= 861px (R03)
    function handleDesktopCross() {
      if (window.innerWidth >= 861 && (isDrawerOpen() || document.body.classList.contains('admin-drawer-open'))) {
        requestCloseDrawer({ restoreFocus: false });
      }
    }
    if (typeof window.matchMedia === 'function') {
      const desktopMq = window.matchMedia('(min-width: 861px)');
      if (typeof desktopMq.addEventListener === 'function') {
        desktopMq.addEventListener('change', function (e) { if (e.matches) handleDesktopCross(); });
      } else if (typeof desktopMq.addListener === 'function') {
        desktopMq.addListener(function (e) { if (e.matches) handleDesktopCross(); });
      }
    }
    window.addEventListener('resize', handleDesktopCross);

    return {
      isDrawerOpen: isDrawerOpen,
      requestCloseDrawer: requestCloseDrawer,
      isLocOpen: function () { return Boolean(locToggle && locToggle.getAttribute('aria-expanded') === 'true'); },
      closeLocPanel: closeLocPanel,
      onDrawerOpen: function () {
        if (!drawer) return;
        restoreFocusOnNextClose = true;
        setBackgroundInert(true);
        window.setTimeout(function () {
          if (!isDrawerOpen()) return;
          const active = drawer.querySelector('.mt-sub-link.active, .mt-tab-link.is-active, .mt-sec-btn.is-active, .mobile-drawer-close');
          const focusables = getFocusableElements(drawer);
          const target = (active && focusables.indexOf(active) !== -1) ? active : focusables[0];
          if (target) target.focus({ preventScroll: true });
        }, 40);
      },
      onDrawerClose: function () {
        setBackgroundInert(false);
        const shouldRestore = restoreFocusOnNextClose;
        restoreFocusOnNextClose = true;
        if (shouldRestore && burger && burger.getClientRects().length > 0) {
          burger.focus({ preventScroll: true });
        }
      }
    };
  }

  function initCommandPalette(drawerHooks) {
    const overlay = document.getElementById('adminV2CommandPalette');
    const input = document.getElementById('adminV2CommandInput');
    const results = document.getElementById('adminV2CommandResults');
    const trigger = document.getElementById('adminV2SearchTrigger');
    if (!overlay || !input || !results) return;

    const items = readIndex();
    let visible = [];
    let activeIndex = 0;
    let previouslyFocused = null;

    function isPaletteShortcut(event) {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return false;
      if (event.code === 'KeyK') return true;
      const key = typeof event.key === 'string' ? event.key.toLowerCase() : '';
      return key === 'k' || key === 'ن';
    }

    function canFocusNode(el) {
      if (!el || !el.isConnected || el.disabled) return false;
      if (typeof el.closest === 'function' && el.closest('[inert], [aria-hidden="true"]')) return false;
      return typeof el.getClientRects === 'function' && el.getClientRects().length > 0;
    }

    function escapeHtml(value) {
      return String(value).replace(/[&<>'"]/g, function (char) {
        return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' })[char];
      });
    }

    function render() {
      visible = rankItems(items, input.value);
      activeIndex = Math.min(activeIndex, Math.max(visible.length - 1, 0));
      if (!visible.length) {
        results.innerHTML = '<div class="admin-v2-command-empty">چیزی پیدا نشد. نام کار را ساده بنویسید؛ مثلاً «پیامک»، «لوگو»، «مالیات» یا «کالا».</div>';
        return;
      }
      results.innerHTML = visible.map((item, index) => (
        '<button type="button" class="admin-v2-command-item' + (index === activeIndex ? ' active' : '') + '" data-index="' + index + '">' +
          '<span class="cmd-icon" aria-hidden="true">' + (item.iconUrl ?
            '<img src="' + escapeHtml(item.iconUrl) + '" width="16" height="16" alt="">' :
            escapeHtml(item.icon)) + '</span>' +
          '<span class="cmd-copy"><b>' + escapeHtml(item.title) + '</b><small>' + escapeHtml(item.path) + '</small></span>' +
          '<span aria-hidden="true">↵</span>' +
        '</button>'
      )).join('');
    }

    function hasOpenNativeDialog() {
      return Boolean(document.querySelector('dialog[open]'));
    }

    function openPalette(seed) {
      if (hasOpenNativeDialog()) return;
      if (!overlay.classList.contains('open')) {
        const active = document.activeElement;
        previouslyFocused = (active && active !== document.body && !overlay.contains(active)) ? active : null;
      }
      if (drawerHooks && drawerHooks.isDrawerOpen()) {
        drawerHooks.requestCloseDrawer({ restoreFocus: false });
      }
      overlay.classList.add('open');
      overlay.setAttribute('aria-hidden', 'false');
      input.value = seed || '';
      activeIndex = 0;
      render();
      window.setTimeout(function () { input.focus(); input.select(); }, 0);
    }

    function closePalette() {
      overlay.classList.remove('open');
      overlay.setAttribute('aria-hidden', 'true');
      const target = previouslyFocused;
      previouslyFocused = null;
      if (canFocusNode(target)) {
        target.focus({ preventScroll: true });
        return;
      }
      const openModal = document.querySelector('dialog[open], .overlay.open');
      if (openModal) {
        const modalFocusables = getFocusableElements(openModal);
        if (modalFocusables.length) {
          modalFocusables[0].focus({ preventScroll: true });
          return;
        }
      }
      if (canFocusNode(trigger)) {
        trigger.focus({ preventScroll: true });
      }
    }

    function go(index) {
      if (document.body.hasAttribute('data-product-image-uploading')) return;
      const item = visible[index];
      if (!item) return;
      window.location.assign(item.href);
    }

    input.addEventListener('input', function () { activeIndex = 0; render(); });
    results.addEventListener('click', function (event) {
      const button = event.target.closest('[data-index]');
      if (!button) return;
      go(parseInt(button.dataset.index, 10));
    });
    overlay.addEventListener('click', function (event) {
      if (event.target === overlay) closePalette();
    });
    if (trigger) {
      trigger.addEventListener('click', function () { openPalette(''); });
      trigger.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); openPalette(''); }
      });
    }

    // Coordinated Escape and keyboard-layout-independent Ctrl+K (capture phase so browser/IME layouts never hijack KeyK)
    document.addEventListener('keydown', function (event) {
      if (isPaletteShortcut(event)) {
        event.preventDefault();
        event.stopPropagation();
        if (hasOpenNativeDialog()) return;
        overlay.classList.contains('open') ? closePalette() : openPalette('');
        return;
      }
      if (overlay.classList.contains('open')) {
        if (hasOpenNativeDialog()) return;
        if (event.key === 'Tab') {
          const focusables = getFocusableElements(overlay);
          if (focusables.length) {
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            const active = document.activeElement;
            if (event.shiftKey) {
              if (!overlay.contains(active) || active === first) {
                event.preventDefault();
                last.focus({ preventScroll: true });
              }
            } else if (!overlay.contains(active) || active === last) {
              event.preventDefault();
              first.focus({ preventScroll: true });
            }
          }
          return;
        }
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          closePalette();
        } else if (event.key === 'ArrowDown') {
          event.preventDefault();
          activeIndex = Math.min(activeIndex + 1, Math.max(visible.length - 1, 0));
          render();
          const activeBtn = results.querySelector('[data-index="' + activeIndex + '"]');
          if (activeBtn && typeof activeBtn.scrollIntoView === 'function') {
            activeBtn.scrollIntoView({ block: 'nearest' });
          }
        } else if (event.key === 'ArrowUp') {
          event.preventDefault();
          activeIndex = Math.max(activeIndex - 1, 0);
          render();
          const activeBtn = results.querySelector('[data-index="' + activeIndex + '"]');
          if (activeBtn && typeof activeBtn.scrollIntoView === 'function') {
            activeBtn.scrollIntoView({ block: 'nearest' });
          }
        } else if (event.key === 'Enter') {
          const focusedItem = document.activeElement && document.activeElement.closest
            ? document.activeElement.closest('#adminV2CommandResults [data-index]')
            : null;
          event.preventDefault();
          if (focusedItem) {
            go(parseInt(focusedItem.dataset.index, 10));
          } else {
            go(activeIndex);
          }
        }
        return;
      }
      if (event.key === 'Escape') {
        if (drawerHooks && drawerHooks.isDrawerOpen()) {
          event.preventDefault();
          drawerHooks.requestCloseDrawer({ restoreFocus: true });
        } else if (drawerHooks && drawerHooks.isLocOpen()) {
          event.preventDefault();
          drawerHooks.closeLocPanel(true);
        }
      }
    }, true);

    window.RastiSiAdminV2 = {
      openSearch: openPalette,
      closeSearch: closePalette,
      normalizeSearch: normalize,
      collectNavigationItems: collectNavigationItems,
      rankItems: rankItems,
      isEmbedded: isEmbedded,
      onDrawerOpen: drawerHooks ? drawerHooks.onDrawerOpen : function () {},
      onDrawerClose: drawerHooks ? drawerHooks.onDrawerClose : function () {},
    };
  }

  function initSetupChecklistRouting() {
    const appEl = document.querySelector('.app');
    const isSetupPage = Boolean(appEl && appEl.classList.contains('is-setup-page'));
    const hash = window.location.hash || '';

    if (isSetupPage) {
      const dashDesktop = document.querySelector('.sidebar .nav-item[data-section="dashboard"]');
      if (dashDesktop) {
        dashDesktop.classList.remove('active');
        dashDesktop.removeAttribute('aria-current');
      }
      const dashMobSec = document.querySelector('#adminMobileDrawer .mt-sec[data-mt-section="dashboard"]');
      if (dashMobSec) dashMobSec.classList.remove('is-active-sec');
      const dashMobLink = document.querySelector('#adminMobileDrawer .mt-sec-link[data-mt-section-link="dashboard"]');
      if (dashMobLink) {
        dashMobLink.classList.remove('is-active');
        dashMobLink.removeAttribute('aria-current');
      }
      if (hash.indexOf('#setup-group-') === 0) {
        const grp = document.getElementById(hash.slice(1));
        if (grp && grp.tagName === 'DETAILS') {
          grp.open = true;
          grp.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      }
      return;
    }

    if (
      document.querySelector('.wp04-kpi-grid') &&
      (hash === '#setup-checklist' || hash.indexOf('#setup-group-') === 0)
    ) {
      const params = new URLSearchParams(window.location.search);
      params.set('checklist', 'all');
      window.location.replace(window.location.pathname + '?' + params.toString() + hash);
    }
  }

  function boot() {
    initEmbeddedMode();
    initSetupChecklistRouting();
    const drawerHooks = initMobileNavigation();
    initCommandPalette(drawerHooks);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
