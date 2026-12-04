/* Approved V4 presentation. The server owns documents, rendering and history. */
(() => {
  'use strict';
  const data = JSON.parse(document.getElementById('r4-v4-data').textContent);
  const el = id => document.getElementById(id);
  const status = el('storageQuotaInfo');
  status.setAttribute('role', 'status');
  const panel = el('leftPanelBody');
  const viewport = el('deviceSelect');
  const wrapper = el('artboardWrapper');
  const scaleBox = el('artboardScaleBox');
  const toolbar = document.querySelector('.hud-toolbar');
  document.body.append(toolbar);
  const frame = document.createElement('iframe');
  frame.title = 'بوم فروشگاه';
  frame.style.cssText = 'display:block;width:100%;height:100%;border:0';
  el('canvasRoot').append(frame);
  // The R4 iframe remains clipped to the artboard. Its sibling HUD must
  // receive pointer events when a handle extends just beyond an edge.
  el('artboardFrame').style.overflow = 'visible';
  el('canvasRoot').style.overflow = 'hidden';

  let rail = 'layers';
  let zoom = null;
  let selection = null;
  let selectedSection = null;
  let busy = false;
  let activeDrag = null;
  let dragDestination;
  let applyDrop;
  let highlighted = null;
  let selectedElement = null;
  const collapsedLayers = new Set();
  const savedWorkspace = window.history.state?.v4Workspace;

  function workspacePosition() {
    const viewport = el('canvasViewport');
    return {node: selection?.id, section: selectedSection, top: viewport.scrollTop, left: viewport.scrollLeft};
  }

  function restoreCanvasPosition(doc, position) {
    const target = position.node
      ? doc.querySelector('[data-composition-node="' + CSS.escape(position.node) + '"]')
      : position.section && doc.querySelector('[data-section-id="' + position.section + '"]');
    el('canvasViewport').scrollTo(position.left, position.top);
    select(target || null);
  }
  const sectionTools = [
    ['نمایش یا مخفی کردن بخش', 'section.toggle_active', '◉'],
    ['قفل یا بازکردن قفل بخش', 'section.toggle_locked', '🔒'],
  ].map(([label, type, symbol]) => {
    const control = document.createElement('button');
    control.type = 'button';
    control.textContent = symbol;
    control.title = label;
    control.setAttribute('aria-label', label);
    control.hidden = true;
    control.addEventListener('click', () => {
      if (selectedSection) mutate({type, section_id: selectedSection});
    });
    el('hudDelete').before(control);
    return control;
  });

  function clearDrop() {
    highlighted?.classList.remove('rs-drop-inside', 'rs-drop-before', 'rs-drop-after');
    highlighted = null;
  }

  function endDrag() {
    activeDrag = null;
    clearDrop();
    const marker = frame.contentDocument?.querySelector('[data-v4-before-header]');
    if (marker) marker.hidden = true;
  }

  function bindPointerDrag(source, drag) {
    source.draggable = false;
    source.addEventListener('dragstart', event => event.preventDefault());
    source.addEventListener('pointerdown', event => {
      if (event.button !== 0 || !event.isPrimary || activeDrag || busy) return;
      const owner = source.ownerDocument;
      const gesture = new AbortController();
      const options = {signal: gesture.signal};
      const start = [event.clientX, event.clientY];
      let ghost;
      let target;
      let started = false;
      let cancelled = false;
      source.setPointerCapture(event.pointerId);

      function finish() {
        gesture.abort();
        ghost?.remove();
        endDrag();
      }

      function updatePointer(move) {
        if (cancelled || move.pointerId !== event.pointerId) return;
        if (!started && Math.hypot(move.clientX - start[0], move.clientY - start[1]) < 5) return;
        if (!started) {
          started = true;
          activeDrag = drag;
          ghost = document.createElement('span');
          ghost.className = 'layer-item selected';
          ghost.style.cssText = 'position:fixed;z-index:10000;pointer-events:none;background:var(--ui-surface)';
          ghost.textContent = drag.label;
          document.body.append(ghost);
          const marker = frame.contentDocument?.querySelector('[data-v4-before-header]');
          if (marker && drag.kind === 'container') marker.hidden = headerPlacementOccupied();
        }
        const rect = frame.getBoundingClientRect();
        const scaleX = rect.width / frame.offsetWidth;
        const scaleY = rect.height / frame.offsetHeight;
        const x = owner === document ? move.clientX : rect.x + move.clientX * scaleX;
        const y = owner === document ? move.clientY : rect.y + move.clientY * scaleY;
        ghost.style.left = (x + 12) + 'px';
        ghost.style.top = (y + 10) + 'px';
        clearDrop();
        target = null;
        if (document.elementFromPoint(x, y) !== frame) return;
        const localX = (x - rect.x) / scaleX;
        const localY = (y - rect.y) / scaleY;
        const hit = frame.contentDocument.elementFromPoint(localX, localY);
        target = hit && dragDestination?.(hit, localY);
        if (target) {
          highlighted = target.element;
          highlighted.classList.add('rs-drop-' + target.hint);
        }
      }

      source.addEventListener('pointermove', updatePointer, options);
      source.addEventListener('pointerup', up => {
        if (up.pointerId !== event.pointerId) return;
        if (started) {
          if (!cancelled) updatePointer(up);
          // A pointer drag must not also invoke the card's click insertion.
          const suppressClick = click => {
            click.preventDefault();
            click.stopImmediatePropagation();
          };
          owner.defaultView.addEventListener('click', suppressClick, {capture: true, once: true});
          setTimeout(() => owner.defaultView.removeEventListener('click', suppressClick, true), 0);
          if (!cancelled && target) applyDrop(drag, target);
        }
        finish();
      }, options);
      source.addEventListener('lostpointercapture', finish, options);
      source.addEventListener('pointercancel', finish, options);
      for (const doc of new Set([document, owner])) {
        doc.addEventListener('keydown', key => {
          if (key.key === 'Escape' && started) {
            key.preventDefault();
            cancelled = true;
            ghost?.remove();
            endDrag();
          }
        }, options);
      }
    });
  }

  function headerPlacementOccupied() {
    return Object.values(data.regions).some(group => group.placement === 'before_header');
  }


  function urlFor(key, page = data.page) {
    const url = new URL(data.urls[key], location.origin);
    url.searchParams.set('page', page);
    return url;
  }

  function button(label, action, className = 'btn-secondary') {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = className;
    item.textContent = label;
    item.addEventListener('click', action);
    return item;
  }

  function row(label, action, suffix = '+ درج') {
    const item = button('', action);
    item.style.cssText = 'width:100%;justify-content:space-between;padding:9px 10px';
    const name = document.createElement('span');
    const hint = document.createElement('span');
    name.textContent = label;
    hint.textContent = suffix;
    hint.style.color = 'var(--ui-accent)';
    item.append(name, hint);
    panel.append(item);
    return item;
  }

  function unsupported(control) {
    control.disabled = true;
    control.title = 'در این نسخه از ادغام V4 هنوز متصل نشده است';
  }

  function reportWriteError(message) {
    status.textContent = message;
    const dialog = document.querySelector('#elementEditor.open, #modalBackdrop.open');
    if (!dialog) return;
    let alert = dialog.querySelector('[data-v4-write-error]');
    if (!alert) {
      alert = document.createElement('p');
      alert.dataset.v4WriteError = '';
      alert.setAttribute('role', 'alert');
      dialog.querySelector('.modal-foot').prepend(alert);
    }
    alert.textContent = message;
  }

  let canvasRefresh = null;
  let workspaceRestored = false;

  async function refreshCanvas() {
    const url = new URL(location.href);
    url.searchParams.set('v4_state', '1');
    const response = await fetch(url);
    if (!response.ok) throw new Error('Workspace refresh failed');
    const snapshot = await response.json();
    if (snapshot.draft !== data.draft) throw new Error('Draft changed');
    Object.assign(data, snapshot);
    el('btnUndo').disabled = !data.history.can_undo;
    el('btnRedo').disabled = !data.history.can_redo;
    await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        canvasRefresh = null;
        reject(new Error('Canvas refresh timed out'));
      }, 12000);
      canvasRefresh = {
        ...workspacePosition(),
        resolve: () => { clearTimeout(timeout); resolve(); },
      };
      frame.src = frame.src;
    });
  }

  async function write(key, fields, endpoint = data.urls[key]) {
    if (busy) return;
    busy = true;
    document.querySelectorAll('[data-v4-write-error]').forEach(alert => alert.remove());
    status.textContent = 'در حال ذخیره…';
    try {
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': data.csrf},
        body: JSON.stringify({base_revision: data.revision, ...fields}),
      });
      const result = await response.json();
      if (!response.ok || !result.ok) {
        const messages = {
          stale_revision: 'پیش‌نویس تغییر کرده است. صفحه را تازه کنید.',
          composition_unplaced: 'محل قرارگیری ترکیب را از منوی چیدمان انتخاب کنید.',
        };
        reportWriteError(messages[result.code] || result.message || 'تغییر ذخیره نشد. مقدارهای واردشده را بررسی کنید.');
        return;
      }
      const saved = key === 'publish' ? 'نسخهٔ فروشگاه منتشر شد.' : 'تغییرات ذخیره شد.';
      if (key === 'mutate' && fields.mutation.type === 'composition.update') {
        data.revision = result.new_revision;
        try {
          await refreshCanvas();
          el('closeElementEditor').click();
          status.textContent = saved;
          return;
        } catch {
          // The write already succeeded. Recover from the canonical route
          // instead of asking the user to retry an accepted mutation.
        }
      }
      window.history.replaceState({
        ...window.history.state,
        v4Saved: saved,
        v4Workspace: {
          ...workspacePosition(), rail, zoom, collapsed: [...collapsedLayers],
          panelTop: panel.scrollTop, panelClosed: el('leftPanel').classList.contains('collapsed'),
        },
      }, '');
      location.reload();
    } catch {
      reportWriteError('نتیجهٔ درخواست مشخص نیست. پیش‌نویس را دوباره بررسی کنید.');
    } finally {
      busy = false;
    }
  }

  const mutate = mutation => write('mutate', {mutation});
  const history = command => write('history', {command, draft_id: data.draft});
  const composition = (command, fields = {}, region = selection?.region) => mutate({
    type: 'composition.' + command,
    draft_id: data.draft,
    operation_id: crypto.randomUUID(),
    region_id: region,
    ...fields,
  });

  function nodeFor(id) {
    for (const [region, group] of Object.entries(data.regions)) {
      if (!group.nodes[id]) continue;
      const parent = Object.entries(group.nodes).find(([, node]) => node.children?.includes(id));
      return {id, region, node: group.nodes[id], parent, group};
    }
    return null;
  }

  const placements = {
    before_header: 'پیش از هدر', shared_header: 'در سربرگ مشترک',
    home_start: 'در ابتدای صفحهٔ اصلی', home_end: 'در انتهای صفحهٔ اصلی',
    shared_footer: 'در پاورقی مشترک', unplaced: 'بدون جایگاه',
  };

  const elements = {
    container: ['کانتینر', {}],
    text: ['متن', {text: 'متن جدید'}],
    button: ['دکمه', {text: 'دکمه', link: {kind: 'internal_path', value: '/'}}],
    icon: ['آیکون', {key: 'RS-0466'}],
    link: ['پیوند', {text: 'پیوند', link: {kind: 'internal_path', value: '/'}}],
    image: ['تصویر', {}],
    heading: ['عنوان', {text: 'عنوان جدید'}],
    divider: ['جداکننده', {}],
    spacer: ['فاصله‌گذار', {}],
    shape: ['شکل', {}],
    logo: ['نشان فروشگاه', {}],
    menu: ['ناوبری فروشگاه', {}],
    menu_item: ['گزینهٔ منو', {text: 'گزینهٔ منو', link: {kind: 'internal_path', value: '/'}}],
    social_link: ['پیوند اجتماعی', {text: 'پیوند اجتماعی', link: {kind: 'internal_path', value: '/'}}],
    search: ['جستجو', {}],
    account: ['حساب مشتری', {}],
    cart: ['سبد خرید', {}],
    frame: ['قاب', {}],
    group: ['گروه', {}],
    section: ['بخش آزاد', {}],
  };

  function insert(kind, target = selection) {
    if (kind === 'container' && target?.node.type !== 'cell') {
      composition('create');
      return;
    }
    const cell = target?.node.type === 'cell' ? target.id :
      target?.node.type === 'container' ? target.node.children[0] : target?.parent?.[0];
    if (!cell) {
      status.textContent = 'ابتدا یک خانه روی بوم انتخاب کنید.';
      return;
    }
    insertInto(kind, cell, target.region);
  }

  function insertInto(kind, cell, region, anchor) {
    const submit = props => composition('insert', {
      parent_cell_id: cell, element_type: kind, props, before_id: anchor,
    }, region);
    if (kind !== 'image') {
      submit(elements[kind][1]);
      return;
    }
    const picker = document.createElement('div');
    const asset = field(picker, 'تصویر موجود فروشگاه', data.images[0]?.id, {
      choices: data.images.map(item => [String(item.id), item.label]),
    });
    const alt = field(picker, 'متن جایگزین', '');
    modal('درج تصویر', picker, button('درج تصویر انتخاب‌شده', () => {
      if (asset.value) submit({asset_id: Number(asset.value), alt: alt.value});
    }));
  }

  const titles = {
    pages: 'صفحات و هدر/فوتر مشترک', layers: 'ساختار لایه‌ها (Drag & Drop)',
    design_system: 'سیستم طراحی مرکزی',
    elements: '۲۹ عنصر مستقل موتور طراحی', sections: 'Section Library (بخش‌های آماده)',
  };

  function goToPage(page) {
    const url = new URL(location.href);
    url.searchParams.set('page', page);
    url.searchParams.delete('resource');
    location.assign(url);
  }

  function appendSections(entries) {
    for (const item of entries) {
      const card = row(item.label, () => mutate({type: 'section.add', page_type: data.page, section_key: item.key}));
      bindPointerDrag(card, {kind: 'ready-section', key: item.key, label: item.label});
    }
  }

  function heading(label) {
    const title = document.createElement('strong');
    title.textContent = label;
    panel.append(title);
  }

  function renderPanel() {
    const scrollTop = panel.scrollTop;
    const focusedLayer = panel.contains(document.activeElement) && document.activeElement.dataset.v4Layer;
    panel.replaceChildren();
    el('leftPanelTitle').textContent = titles[rail];
    if (rail === 'pages') {
      const legacy = document.createElement('a');
      legacy.className = 'btn-secondary';
      legacy.href = data.urls.editor;
      legacy.textContent = 'تنظیمات کامل در R4';
      panel.append(legacy);
      for (const [key, label] of data.pages) row(label, () => goToPage(key), key === data.page ? '✓' : 'باز کردن');
    } else if (rail === 'sections') {
      const save = button('+ ذخیره انتخاب فعلی در Section Library', () => {}, 'btn-primary');
      save.style.justifyContent = 'center';
      unsupported(save);
      panel.append(save);
      if (data.showcase.length) {
        heading('ویترین فروشگاه');
        appendSections(data.showcase);
      }
      for (const group of data.sections) {
        heading(group.category);
        appendSections(group.items);
      }
      heading('چیدمان');
      for (const [key, label] of data.layouts) {
        row(label, () => mutate({type: 'container.add', page_type: data.page, layout_key: key}));
      }
    } else if (rail === 'design_system') {
      for (const option of data.design) {
        const input = field(panel, option.label, option.value, {choices: option.choices});
        input.addEventListener('change', () => mutate({
          type: option.type, patch: {[option.key]: input.value},
        }));
      }
    } else if (rail === 'elements') {
      const groups = new Map();
      for (const [kind, label, group] of data.element_catalogue) {
        if (!groups.has(group)) {
          const title = document.createElement('div');
          title.style.cssText = 'font-size:10.5px;font-weight:700;color:var(--ui-text-muted);margin-top:4px;';
          title.textContent = group;
          const grid = document.createElement('div');
          grid.className = 'lib-grid';
          groups.set(group, grid);
          panel.append(title, grid);
        }
        const card = document.createElement('div');
        card.className = 'lib-card';
        card.dataset.elementType = kind;
        card.setAttribute('role', 'button');
        card.setAttribute('aria-label', elements[kind]?.[0] || label);
        const title = document.createElement('strong');
        title.style.fontSize = '11px';
        title.textContent = label;
        const type = document.createElement('span');
        type.style.cssText = 'font-size:9.5px;color:var(--ui-text-muted);';
        type.textContent = kind;
        card.append(title, type);
        if (!Object.hasOwn(elements, kind) || (kind === 'image' && !data.images.length)) {
          card.setAttribute('aria-disabled', 'true');
          card.title = kind === 'image' ? 'رسانه‌ای برای انتخاب در این فروشگاه وجود ندارد' : 'در مراحل بعد متصل می‌شود';
        } else {
          card.tabIndex = 0;
          card.style.cursor = 'grab';
          card.title = 'بکشید روی بوم یا برای افزودن کلیک کنید';
          card.addEventListener('click', () => insert(kind));
          card.addEventListener('keydown', event => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault();
              insert(kind);
            }
          });
          bindPointerDrag(card, {kind, label: elements[kind][0]});
        }
        groups.get(group).append(card);
      }
    } else {
      renderLayers(frame.contentDocument);
      if (focusedLayer) {
        panel.querySelector('[data-v4-layer="' + CSS.escape(focusedLayer) + '"]')?.focus({preventScroll: true});
      }
      panel.scrollTop = scrollTop;
    }
  }

  function renderLayers(doc) {
    if (!doc) return;
    const tree = document.createElement('div');
    tree.setAttribute('role', 'tree');
    panel.append(tree);
    const items = new Map(
      Array.from(doc.querySelectorAll('[data-composition-node]'), node => [node.dataset.compositionNode, node])
    );

    function layer(parent, id, label, badge, target, children = [], depth = 1) {
      const row = document.createElement('div');
      row.className = 'layer-item';
      row.setAttribute('role', 'treeitem');
      row.setAttribute('aria-level', String(depth));
      row.style.paddingInlineStart = (6 + (depth - 1) * 12) + 'px';
      const selected = id === selection?.id || String(selectedSection) === id;
      row.classList.toggle('selected', selected);
      row.setAttribute('aria-selected', String(selected));
      const name = button(label, () => {
        target.scrollIntoView({block: 'nearest'});
        select(target);
      }, '');
      name.className = 'layer-name';
      name.dataset.v4Layer = id;
      const type = document.createElement('span');
      type.className = 'layer-dot';
      type.textContent = badge;
      type.setAttribute('aria-hidden', 'true');
      row.append(type, name);
      parent.append(row);
      if (children.length) {
        const expanded = !collapsedLayers.has(id);
        const toggle = button(expanded ? '▾' : '▸', () => {
          if (collapsedLayers.has(id)) collapsedLayers.delete(id);
          else collapsedLayers.add(id);
          renderPanel();
        }, '');
        toggle.setAttribute('aria-label', expanded ? 'بستن زیرلایه‌ها' : 'باز کردن زیرلایه‌ها');
        toggle.setAttribute('aria-expanded', String(expanded));
        row.setAttribute('aria-expanded', String(expanded));
        row.append(toggle);
      }
      if (children.length && !collapsedLayers.has(id)) {
        const group = document.createElement('div');
        group.setAttribute('role', 'group');
        parent.append(group);
        for (const child of children) addNode(group, child, depth + 1);
      }
    }

    function addNode(parent, id, depth) {
      const target = items.get(id);
      const entry = nodeFor(id);
      if (!entry || !target) return;
      const node = entry.node;
      const type = elements[node.structure || node.type]?.[0] || 'خانه';
      const label = node.props?.text || (node.type === 'cell' && entry.parent
        ? 'خانه ' + (entry.parent[1].children.indexOf(id) + 1) : type);
      const badge = depth === 1 ? ({
        before_header: 'H', shared_header: 'H', shared_footer: 'F',
      })[entry.group.placement] || 'B' : (node.structure || node.type)[0].toUpperCase();
      layer(parent, id, label, badge, target, node.children || [], depth);
    }

    let number = 0;
    for (const group of Object.values(data.regions)) {
      if (!items.has(group.root)) continue;
      const title = document.createElement('strong');
      title.textContent = 'ترکیب ' + ++number + ' · ' +
        placements[group.placement];
      tree.append(title);
      addNode(tree, group.root, 1);
    }
    for (const target of doc.querySelectorAll('[data-section-id]')) {
      const id = target.dataset.sectionId;
      if (/^[1-9]\d*$/.test(id)) layer(tree, id, target.dataset.sectionLabel, 'B', target);
    }
  }

  function select(target) {
    if (target?.classList.contains('sfb-composition-unplaced')) {
      target = target.nextElementSibling;
    }
    selectedElement?.classList.remove('rs-selected');
    selection = nodeFor(target?.dataset.compositionNode);
    const sectionId = Number(target?.dataset.sectionId);
    selectedSection = !selection && Number.isSafeInteger(sectionId) && sectionId > 0 ? sectionId : null;
    const hud = el('selectionHud');
    const selected = Boolean(selection || selectedSection);
    hud.classList.toggle('visible', selected);
    toolbar.classList.toggle('is-visible', selected);
    selectedElement = selected ? target : null;
    const pageTitle = el('pageSelect').selectedOptions[0]?.textContent || '';
    const caption = selection?.node.props?.text || elements[selection?.node.structure || selection?.node.type]?.[0];
    const location = selection ? placements[selection.group.placement] : '';
    el('breadcrumbText').textContent = selected
      ? [pageTitle, caption || target.dataset.sectionLabel, location].filter(Boolean).join(' › ')
      : pageTitle;
    if (selected) {
      target.classList.add('rs-selected');
      for (let entry = selection?.parent; entry; entry = nodeFor(entry[0])?.parent) collapsedLayers.delete(entry[0]);
      const box = target.getBoundingClientRect();
      Object.assign(hud.style, {left: box.left + 'px', top: box.top + 'px', width: box.width + 'px', height: box.height + 'px'});
      el('hudTag').textContent = selectedSection ? target.dataset.sectionLabel : elements[selection.node.structure || selection.node.type]?.[0] || 'خانه';
      el('hudDims').textContent = Math.round(box.width) + ' × ' + Math.round(box.height);
      const kind = selection?.node.type;
      const legacyTools = selectedSection && target.querySelector(':scope > .sfb-rsec-toolbar');
      const locked = selectedSection && target.dataset.sectionLocked === '1';
      for (const control of sectionTools) control.hidden = !selectedSection;
      el('hudDuplicate').disabled = Boolean(
        (selection && (!selection.parent || kind === 'cell')) ||
        legacyTools?.querySelector('[data-cmd="duplicate"]')?.disabled
      );
      el('hudDelete').disabled = kind === 'cell' || Boolean(locked ||
        legacyTools?.querySelector('[data-cmd="remove"], [data-block-remove]')?.disabled);
      for (const id of ['hudMoveLeft', 'hudMoveRight', 'hudMoveUp', 'hudMoveDown']) {
        el(id).disabled = Boolean(locked) || ['cell', 'container'].includes(kind) ||
          Boolean(selectedSection && ['hudMoveLeft', 'hudMoveRight'].includes(id));
      }
      for (const handle of hud.querySelectorAll('[data-handle]')) handle.hidden = !selection || kind === 'cell';
      el('hudLayout').style.display = ['cell', 'container'].includes(kind) ? '' : 'none';
      positionToolbar();
    }
    if (rail === 'layers') renderPanel();
  }

  function positionToolbar() {
    if (!selectedElement) return;
    const frameBox = frame.getBoundingClientRect();
    const scale = frameBox.width / frame.offsetWidth;
    const box = selectedElement.getBoundingClientRect();
    const viewport = el('canvasViewport').getBoundingClientRect();
    const left = frameBox.left + box.left * scale;
    const top = frameBox.top + box.top * scale;
    const width = box.width * scale;
    const bottom = top + box.height * scale;
    const visible = left + width > viewport.left && left < viewport.right &&
      bottom > viewport.top && top < viewport.bottom;
    toolbar.classList.toggle('is-visible', visible);
    if (!visible) return;
    toolbar.style.maxWidth = Math.max(80, viewport.width - 16) + 'px';
    const x = Math.max(viewport.left + 8, Math.min(
      left + (width - toolbar.offsetWidth) / 2, viewport.right - toolbar.offsetWidth - 8,
    ));
    const above = top - toolbar.offsetHeight - 8;
    const below = bottom + 8;
    const last = viewport.bottom - toolbar.offsetHeight - 8;
    toolbar.style.left = x + 'px';
    toolbar.style.top = (above >= viewport.top + 8 ? above
      : below <= last ? below : Math.max(viewport.top + 8, Math.min(top + 8, last))) + 'px';
  }

  el('canvasViewport').addEventListener('scroll', positionToolbar);

  function breakpoint() {
    const width = Number(viewport.value);
    return width <= 480 ? 'mobile' : width <= 900 ? 'tablet' : 'base';
  }

  function selectedStyle(target, mode) {
    return mode === 'base' ? target.node.style || {} : target.node.overrides?.[mode]?.style || {};
  }

  function field(parent, label, value, options = {}) {
    const row = document.createElement('div');
    row.className = 'field-col';
    const caption = document.createElement('span');
    caption.className = 'field-label';
    caption.textContent = label;
    const input = document.createElement(options.choices ? 'select' : 'input');
    input.setAttribute('aria-label', label);
    input.className = options.choices ? 'ui-select' : 'ui-input';
    if (options.choices) {
      for (const [key, name] of options.choices) input.add(new Option(name, key));
    } else {
      input.type = options.type || 'text';
      if (options.type === 'number') {
        input.min = options.min ?? 0;
        input.max = options.max;
      }
    }
    input.value = value ?? '';
    row.append(caption, input);
    parent.append(row);
    return input;
  }

  async function editSection(section) {
    try {
      const url = new URL(data.inspector_base.replace(/0\/inspector\/$/, section + '/inspector/'), location.origin);
      url.searchParams.set('format', 'v4');
      const response = await fetch(url);
      if (!response.ok || !response.headers.get('Content-Type')?.includes('application/json')) {
        status.textContent = 'تنظیمات این نوع بخش هنوز در این پنل در دسترس نیست.';
        return;
      }
      const inspector = await response.json();
      if (section !== selectedSection) return;
      const form = document.createElement('form');
      const controls = inspector.fields.map(item => {
        const options = item.type === 'choice' ? {choices: item.choices} :
          item.type === 'integer' ? {type: 'number', min: item.min, max: item.max ?? ''} :
          item.type === 'boolean' ? {type: 'checkbox'} : {};
        const input = field(form, item.label, item.value, options);
        if (item.type === 'boolean') input.checked = Boolean(item.value);
        if (item.length && input.type === 'text') input.maxLength = item.length;
        return [item, input];
      });
      if (inspector.media_url) {
        const media = document.createElement('a');
        media.textContent = 'مدیریت رسانه‌های بخش';
        media.href = inspector.media_url;
        media.target = '_blank';
        media.rel = 'noopener';
        form.append(media);
      }
      form.append(button('ذخیره در پیش‌نویس', () => form.requestSubmit(), 'btn-primary'));
      form.addEventListener('submit', event => {
        event.preventDefault();
        const patch = {};
        for (const [item, input] of controls) {
          const value = input.type === 'checkbox' ? input.checked :
            input.type === 'number' && input.value !== '' ? input.valueAsNumber : input.value;
          if (value !== (item.value ?? '')) patch[item.key] = value;
        }
        if (Object.keys(patch).length) mutate({type: 'section.update_settings', section_id: section, patch});
      });
      modal(inspector.label, form);
    } catch {
      status.textContent = 'خواندن تنظیمات بخش ناموفق بود.';
    }
  }

  function editSelection() {
    const target = selection;
    if (!target) {
      if (selectedSection) editSection(selectedSection);
      return;
    }
    const mode = breakpoint();
    const style = selectedStyle(target, mode);
    const form = document.createElement('form');
    const tabs = el('elementEditorTabs');
    const body = el('inspectorBody');
    el('elementEditor').querySelector('[data-v4-write-error]')?.remove();
    tabs.replaceChildren();
    body.replaceChildren(form);
    const groups = [];

    function group(title) {
      const section = document.createElement('section');
      section.className = 'insp-section';
      const head = button(title, () => {
        const expanded = !section.classList.toggle('collapsed');
        head.setAttribute('aria-expanded', String(expanded));
      }, 'insp-section-head');
      head.style.width = '100%';
      head.setAttribute('aria-expanded', 'true');
      const chevron = document.createElement('span');
      chevron.textContent = '▾';
      chevron.setAttribute('aria-hidden', 'true');
      head.append(chevron);
      const area = document.createElement('div');
      area.className = 'insp-section-body';
      const control = button(title, () => {
        for (const [pane, tab] of groups) {
          pane.hidden = pane !== section;
          tab.classList.toggle('active', pane === section);
          tab.setAttribute('aria-selected', String(pane === section));
        }
      }, '');
      control.setAttribute('role', 'tab');
      section.setAttribute('role', 'tabpanel');
      section.append(head, area);
      form.append(section);
      tabs.append(control);
      groups.push([section, control]);
      return area;
    }

    const layout = group('چیدمان و موقعیت');
    const sizing = {};
    for (const [axis, label] of [['width', 'عرض'], ['height', 'ارتفاع']]) {
      const current = style[axis] || {};
      const choice = field(layout, label, current.mode, {
        choices: [['', 'پیش‌فرض'], ['hug', 'Auto'], ['fixed', 'Fixed'], ['fill', 'Fill']],
      });
      const px = field(layout, label + ' ثابت', current.px, {type: 'number', min: 1, max: 4096});
      const min = field(layout, 'حداقل ' + label, current.min_px, {type: 'number', min: 1, max: 4096});
      const max = field(layout, 'حداکثر ' + label, current.max_px, {type: 'number', min: 1, max: 4096});
      function updateMode() {
        px.disabled = choice.value !== 'fixed';
        px.required = !px.disabled;
        min.disabled = max.disabled = !choice.value;
      }
      choice.addEventListener('change', updateMode);
      updateMode();
      sizing[axis] = {choice, px, min, max};
    }

    const actualLayout = target.node.overrides?.[mode]?.layout || target.node.layout;
    const axisField = target.node.type === 'container'
      ? field(layout, 'جهت چیدمان', actualLayout.axis, {choices: [['inline', 'افقی'], ['block', 'عمودی']]})
      : null;
    const rowSizing = axisField ? field(layout, 'ارتفاع ردیف‌ها', actualLayout.row_sizing, {
      choices: [['', 'پیش‌فرض'], ['content', 'متناسب با محتوا'], ['proportional', 'تناسب ثابت']],
    }) : null;

    const appearance = group('ظاهر و تایپوگرافی');
    const styleInputs = {};
    const colors = document.createElement('div');
    colors.className = 'field-grid-2';
    appearance.append(colors);
    for (const [key, label] of [['foreground', 'رنگ متن'], ['background', 'رنگ پس‌زمینه'], ['border_color', 'رنگ خط دور']]) {
      const input = field(colors, label, style[key]);
      input.placeholder = '#RRGGBB';
      input.pattern = '#[a-fA-F0-9]{6}';
      const well = document.createElement('input');
      well.type = 'color';
      well.setAttribute('aria-label', 'انتخاب ' + label);
      well.value = style[key] || (key === 'background' ? '#FFFFFF' : '#222222');
      well.addEventListener('input', () => { input.value = well.value; });
      input.addEventListener('input', () => {
        if (input.value && input.validity.valid) well.value = input.value;
      });
      input.before(well);
      styleInputs[key] = input;
    }
    for (const [key, label, min, max] of [
      ['font_size_px', 'اندازه متن', 10, 72], ['font_weight', 'وزن متن', 100, 900],
      ['border_width_px', 'ضخامت خط دور', 0, 32], ['radius_px', 'گردی گوشه', 0, 256],
      ['padding_px', 'فاصله داخلی', 0, 256], ['margin_px', 'فاصله بیرونی', 0, 256],
      ['gap_px', 'فاصله عناصر', 0, 64], ['opacity_pct', 'شفافیت', 0, 100],
    ]) {
      const input = field(appearance, label, style[key], {type: 'number', min, max});
      styleInputs[key] = input;
      if (!['font_size_px', 'radius_px'].includes(key)) continue;
      const slider = document.createElement('input');
      slider.type = 'range';
      slider.className = 'ui-range';
      slider.min = min;
      slider.max = max;
      slider.value = style[key] ?? (key === 'font_size_px' ? 13 : 0);
      slider.setAttribute('aria-label', 'تنظیم ' + label);
      slider.addEventListener('input', () => { input.value = slider.value; });
      input.addEventListener('input', () => {
        if (input.value && input.validity.valid) slider.value = input.value;
      });
      const row = document.createElement('div');
      row.className = 'num-slider';
      input.before(row);
      row.append(slider, input);
    }
    styleInputs.align = field(appearance, 'تراز', style.align, {
      choices: [['', 'پیش‌فرض'], ['start', 'ابتدا'], ['center', 'مرکز'], ['end', 'انتها']],
    });
    styleInputs.shadow = field(appearance, 'سایه', style.shadow, {
      choices: [['', 'پیش‌فرض'], ['none', 'بدون سایه'], ['soft', 'ملایم'], ['strong', 'قوی']],
    });

    const props = target.node.props || {};
    const content = mode === 'base' && (props.text !== undefined || props.key || props.alt !== undefined)
      ? group('محتوا و لینک') : null;
    const text = content && props.text !== undefined ? field(content, 'متن', props.text) : null;
    const link = content && props.link ? field(content, 'نشانی پیوند', props.link.value) : null;
    const icon = content && props.key ? field(content, 'شناسه آیکون', props.key) : null;
    const alt = content && props.alt !== undefined ? field(content, 'متن جایگزین', props.alt) : null;
    if (icon) {
      const suggestions = document.createElement('datalist');
      suggestions.id = 'v4-icon-suggestions';
      suggestions.append(new Option('ارسال سفارش', 'RS-0169'));
      icon.setAttribute('list', suggestions.id);
      content.append(suggestions);
    }
    (groups.find(([, tab]) => tab.textContent === 'محتوا و لینک') || groups[0])[1].click();

    el('doneElementEditor').onclick = () => {
      // Reveal the tab containing invalid input before the browser reports it.
      const invalid = form.querySelector(':invalid');
      if (invalid) {
        groups.find(([pane]) => pane.contains(invalid))?.[1].click();
        invalid.reportValidity();
        return;
      }
      const next = {...style};
      for (const [key, input] of Object.entries(styleInputs)) {
        if (input.value === '') delete next[key];
        else next[key] = input.type === 'number' ? input.valueAsNumber : input.value;
      }
      for (const [axis, fields] of Object.entries(sizing)) {
        if (!fields.choice.value) {
          delete next[axis];
          continue;
        }
        next[axis] = {mode: fields.choice.value};
        for (const [key, input] of [['px', fields.px], ['min_px', fields.min], ['max_px', fields.max]]) {
          if (!input.disabled && input.value !== '') next[axis][key] = input.valueAsNumber;
        }
      }
      const fields = {node_id: target.id, breakpoint: mode, style: next};
      if (content) {
        fields.props = {...props};
        if (text) fields.props.text = text.value;
        if (icon) fields.props.key = icon.value;
        if (alt) fields.props.alt = alt.value;
        if (link) fields.props.link = {
          kind: link.value.startsWith('/') ? 'internal_path' : 'external_https', value: link.value,
        };
      }
      if (axisField && axisField.value !== actualLayout.axis) fields.axis = axisField.value;
      if (rowSizing && rowSizing.value !== (actualLayout.row_sizing || '')) fields.row_sizing = rowSizing.value || null;
      composition('update', fields, target.region);
    };
    form.addEventListener('submit', event => { event.preventDefault(); el('doneElementEditor').click(); });
    el('elementEditor').classList.add('open');
    el('closeElementEditor').focus();
  }

  for (const handle of el('selectionHud').querySelectorAll('[data-handle]')) {
    handle.addEventListener('pointerdown', event => {
      if (!selection || selection.node.type === 'cell' || event.button !== 0) return;
      const target = selection;
      const mode = breakpoint();
      const hud = el('selectionHud');
      const scale = wrapper.getBoundingClientRect().width / wrapper.offsetWidth;
      const axes = handle.dataset.handle === 'se' ? ['width', 'height'] :
        [handle.dataset.handle === 'e' ? 'width' : 'height'];
      const starting = {width: hud.offsetWidth, height: hud.offsetHeight};
      const next = {...selectedStyle(target, mode)};
      const step = move => {
        for (const axis of axes) {
          const delta = axis === 'width' ? move.clientX - event.clientX : move.clientY - event.clientY;
          const px = Math.max(1, Math.min(4096, Math.round(starting[axis] + delta / scale)));
          next[axis] = {...next[axis], mode: 'fixed', px};
          hud.style[axis] = px + 'px';
        }
      };
      const restore = () => {
        for (const axis of axes) hud.style[axis] = starting[axis] + 'px';
      };
      event.preventDefault();
      const gesture = new AbortController();
      handle.setPointerCapture(event.pointerId);
      handle.addEventListener('pointermove', step);
      handle.addEventListener('lostpointercapture', () => {
        gesture.abort();
        handle.removeEventListener('pointermove', step);
        restore();
      }, {once: true});
      handle.addEventListener('pointerup', move => {
        if (move.clientX === event.clientX && move.clientY === event.clientY) return;
        step(move);
        composition('update', {node_id: target.id, breakpoint: mode, style: next}, target.region);
      }, {once: true, signal: gesture.signal});
    });
  }

  const device = new URL(location.href).searchParams.get('device');
  if (Array.from(viewport.options).some(option => option.value === device)) viewport.value = device;
  viewport.addEventListener('change', () => {
    const url = new URL(location.href);
    url.searchParams.set('device', viewport.value);
    window.history.replaceState(null, '', url);
    zoom = null;
    select(null);
    sizeCanvas();
    if (frame.contentDocument) showTrackHandles(frame.contentDocument);
  });
  function sizeCanvas() {
    const width = Number(viewport.value);
    const available = Math.max(300, el('canvasViewport').clientWidth - 48);
    const scale = zoom ?? Math.min(1, Math.max(0.45, Math.floor(available / width * 100) / 100));
    wrapper.style.width = width + 'px';
    wrapper.style.transform = 'scale(' + scale + ')';
    scaleBox.style.width = Math.round(width * scale) + 'px';
    el('artboardDimsText').textContent = width + 'px';
    el('zoomVal').textContent = Math.round(scale * 100) + '%';
    const height = frame.contentDocument?.documentElement?.scrollHeight || 600;
    el('canvasRoot').style.height = Math.max(600, height) + 'px';
    scaleBox.style.height = wrapper.offsetHeight * scale + 'px';
    positionToolbar();
  }

  function changeZoom(delta) {
    const current = Number.parseInt(el('zoomVal').textContent, 10) / 100;
    zoom = Math.max(0.35, Math.min(1.6, Number((current + delta).toFixed(2))));
    sizeCanvas();
  }

  function moveSelection(direction) {
    const target = selection;
    if (selectedSection && ['up', 'down'].includes(direction)) {
      mutate({type: 'section.move', direction, section_id: selectedSection});
      return;
    }
    if (!target?.parent || target.node.type === 'cell' || target.node.type === 'container') return;
    const [cell, from] = target.parent;
    if (direction === 'up' || direction === 'down') {
      const index = from.children.indexOf(target.id);
      const next = index + (direction === 'up' ? -1 : 1);
      if (next >= 0 && next < from.children.length) {
        const before = from.children[direction === 'up' ? next : next + 1] || null;
        composition('move', {node_id: target.id, parent_cell_id: cell, before_id: before}, target.region);
        return;
      }
    }
    const group = nodeFor(cell)?.parent?.[1];
    if (!group) return;
    const layout = group.overrides?.[breakpoint()]?.layout || group.layout;
    const horizontal = direction === 'left' || direction === 'right';
    if ((layout.axis === 'inline') !== horizontal) return;
    const rtl = frame.contentDocument.documentElement.dir === 'rtl';
    const forward = horizontal ? direction === (rtl ? 'left' : 'right') : direction === 'down';
    const destination = group.children[group.children.indexOf(cell) + (forward ? 1 : -1)];
    if (destination) composition('move', {node_id: target.id, parent_cell_id: destination}, target.region);
  }

  function resizeTracks(container, leading, trailing, weight, mode) {
    composition('resize', {
      container_id: container.id, leading_cell: leading.cell, trailing_cell: trailing.cell,
      leading_weight: weight, breakpoint: mode,
    }, container.region);
  }

  function showTrackHandles(doc) {
    doc.querySelectorAll('[data-v4-track-handle]').forEach(handle => handle.remove());
    const mode = breakpoint();
    for (const element of doc.querySelectorAll('.sfb-composition-container[data-composition-node]')) {
      const container = nodeFor(element.dataset.compositionNode);
      if (!container) continue;
      const layout = container.node.overrides?.[mode]?.layout || container.node.layout;
      const inline = layout.axis === 'inline';
      if (!inline && doc.defaultView.getComputedStyle(element).getPropertyValue('--sfbc-row-sizing').trim() === 'content') continue;
      for (const [index, leading] of layout.tracks.slice(0, -1).entries()) {
        const trailing = layout.tracks[index + 1];
        const child = element.querySelector('[data-composition-node="' + CSS.escape(leading.cell) + '"]');
        if (!child) continue;
        const handle = doc.createElement('button');
        handle.type = 'button';
        handle.dataset.v4TrackHandle = '';
        handle.dataset.compositionHandle = '';
        handle.dataset.axis = layout.axis;
        handle.setAttribute('aria-label', inline ? 'تغییر عرض ستون‌ها' : 'تغییر ارتفاع ردیف‌ها');
        const sum = leading.weight + trailing.weight;
        const bounded = weight => Math.max(1, Math.min(sum - 1, weight));
        const forward = inline && doc.documentElement.dir === 'rtl' ? -1 : 1;
        handle.addEventListener('pointerdown', event => {
          if (busy || event.button !== 0) return;
          event.stopPropagation();
          event.preventDefault();
          const gesture = new AbortController();
          const coordinate = pointer => inline ? pointer.clientX : pointer.clientY;
          const start = coordinate(event);
          const length = inline ? element.clientWidth : element.clientHeight;
          const weightAt = pointer => bounded(100 * Math.round(leading.weight / 100 + forward *
            (coordinate(pointer) - start) * 100 / Math.max(1, length)));
          handle.setPointerCapture(event.pointerId);
          handle.addEventListener('pointermove', pointer => {
            const weight = weightAt(pointer);
            status.textContent = weight / 100 + '% / ' + (sum - weight) / 100 + '%';
          }, {signal: gesture.signal});
          handle.addEventListener('lostpointercapture', () => gesture.abort(), {once: true});
          handle.addEventListener('pointerup', pointer => {
            const weight = weightAt(pointer);
            if (weight !== leading.weight) resizeTracks(container, leading, trailing, weight, mode);
          }, {once: true, signal: gesture.signal});
        });
        handle.addEventListener('click', event => event.preventDefault());
        child.append(handle);
      }
    }
  }

  frame.addEventListener('load', () => {
    const doc = frame.contentDocument;
    if (!doc) return;
    // The existing preview intercepts clicks at document capture. Handle
    // V4-owned canvas targets first, while leaving its navigation guards intact.
    doc.defaultView.addEventListener('click', event => {
      if (!event.target.closest || event.target.closest('[data-v4-track-handle]')) return;
      const target = event.target.closest('[data-composition-node], [data-section-id], .sfb-composition-unplaced');
      if (!target) {
        if (event.target.closest('a, area, button, form')) event.preventDefault();
        select(null);
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      select(target);
      if (event.target.closest('[data-composition-cell-add]')) {
        document.querySelector('.rail [data-rail="elements"]').click();
      }
    }, true);
    doc.addEventListener('submit', event => event.preventDefault(), true);
    doc.addEventListener('auxclick', event => {
      if (event.target.closest?.('a, area')) event.preventDefault();
    }, true);
    const css = doc.createElement('style');
    css.textContent = `
      .sfb-rsec-toolbar, .sfb-rcontainer-toolbar, .sfb-rsec-drag-handle { display:none !important; }
      [data-v4-section-drag] { position:absolute; inset-inline-end:4px; top:4px; z-index:4; cursor:grab; }
      ${data.canvas_interaction_css}
      [data-v4-before-header]:not([hidden]) { min-height: 28px; text-align:center; color:#5B5CE6; }
      .sfb-composition-unplaced { cursor:pointer; }
      [data-v4-container-select] {
        position:absolute; inset-inline-end:0; inset-block-start:0; z-index:3;
        border:0; border-radius:0 0 4px 4px; background:#5B5CE6; color:#fff;
        font:inherit; font-size:10px; padding:2px 6px; cursor:pointer;
      }
      .sfb-composition-container:not(:hover):not(:focus-within):not(.rs-selected) > [data-v4-container-select] {
        opacity:0;
      }
    `;
    doc.head.append(css);
    for (const node of doc.querySelectorAll('[data-composition-node], [data-section-id], [data-v4-before-header], .sfb-preview-sections, .rcontainer-cell')) {
      node.classList.add('rs-node');
    }
    for (const container of doc.querySelectorAll('.sfb-composition-container[data-composition-node]')) {
      const caption = doc.createElement('button');
      caption.type = 'button';
      caption.dataset.v4ContainerSelect = '';
      caption.textContent = 'کانتینر';
      container.append(caption);
    }

    const marker = doc.querySelector('[data-v4-before-header]');
    const experiments = [...doc.querySelectorAll('[data-composition-placement="unplaced"]')];
    const pageBody = doc.querySelector('.sfb-preview-sections');
    if (pageBody && experiments.length) pageBody.after(...experiments);
    for (const region of experiments) {
      const label = region.querySelector('.sfb-composition-unplaced');
      const root = label?.nextElementSibling;
      if (!root) continue;
      root.draggable = true;
      const index = Object.keys(data.regions).indexOf(region.dataset.compositionRegion);
      label.textContent = 'ترکیب ' + (index + 1) + ' · بدون جایگاه (فقط پیش‌نویس)';
      label.setAttribute('role', 'button');
      label.tabIndex = 0;
      label.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          select(root);
        }
      });
    }
    for (const source of doc.querySelectorAll('[data-composition-movable], [data-composition-node][draggable="true"]')) {
      const node = nodeFor(source.dataset.compositionNode);
      if (node) bindPointerDrag(source, {kind: node.node.type, id: node.id, label: node.node.props?.text || 'کانتینر'});
    }
    for (const section of doc.querySelectorAll('[data-section-id][data-cell-id][data-section-locked="0"]')) {
      if (section.closest('[data-container-locked="1"]') || section.dataset.sectionRowKey) continue;
      const handle = doc.createElement('button');
      handle.type = 'button';
      handle.dataset.v4SectionDrag = '';
      handle.textContent = '⠿';
      handle.setAttribute('aria-label', 'کشیدن بخش');
      section.append(handle);
      bindPointerDrag(handle, {kind: 'move-section', id: Number(section.dataset.sectionId), label: section.dataset.sectionLabel});
    }

    dragDestination = function (target, clientY) {
      if (!activeDrag || busy) return null;
      if (['ready-section', 'move-section'].includes(activeDrag.kind)) {
        const cell = target.closest('.rcontainer-cell[data-cell-id]');
        if (cell) {
          if (cell.closest('[data-container-locked="1"]')) return null;
          const anchor = target.closest('[data-section-id]');
          const blocks = [...cell.querySelectorAll(':scope > [data-section-id]')].filter(
            block => Number(block.dataset.sectionId) !== activeDrag.id
          );
          const index = blocks.indexOf(anchor);
          const bounds = anchor?.getBoundingClientRect();
          const before = index >= 0 && clientY < bounds.top + bounds.height / 2;
          return {kind: 'store-cell', cell: Number(cell.dataset.cellId),
            index: index < 0 ? blocks.length : index + (before ? 0 : 1),
            element: index >= 0 && activeDrag.id ? anchor : cell,
            hint: index >= 0 && activeDrag.id ? (before ? 'before' : 'after') : 'inside'};
        }
        const body = target.closest('.sfb-preview-sections');
        return body && activeDrag.kind === 'ready-section'
          ? {kind: 'page', element: body, hint: 'after'} : null;
      }
      const moving = nodeFor(activeDrag.id);
      const header = target.closest('header');
      const sharedHeader = header && !header.closest('.sfb-preview-sections, [data-composition-region]');
      if (activeDrag.kind === 'container' && !headerPlacementOccupied() &&
          ((marker && marker.contains(target)) || sharedHeader) &&
          (!moving || moving.group.root === moving.id && moving.group.placement === 'unplaced')) {
        return {kind: 'header', element: marker || target.closest('header'), hint: 'before'};
      }
      const nodeElement = target.closest('[data-composition-node]');
      const entry = nodeFor(nodeElement?.dataset.compositionNode);
      if (!entry || (moving && (moving.region !== entry.region || moving.id === moving.group.root ||
        moving.id === entry.id || nodeElement.closest('[data-composition-node="' + CSS.escape(moving.id) + '"]')))) return null;
      if (entry.node.type === 'cell') return {kind: 'cell', entry, element: nodeElement, hint: 'inside'};
      if (entry.node.type === 'container') {
        if (moving) return null;
        const cell = nodeFor(entry.node.children[0]);
        return {kind: 'cell', entry: cell, element: nodeElement, hint: 'inside'};
      }
      if (!entry.parent) return null;
      const box = nodeElement.getBoundingClientRect();
      const before = clientY < box.top + box.height / 2;
      const [cell, parent] = entry.parent;
      let anchor = before ? entry.id : parent.children[parent.children.indexOf(entry.id) + 1];
      if (anchor && anchor === moving?.id) anchor = parent.children[parent.children.indexOf(anchor) + 1];
      return {kind: 'cell', entry: nodeFor(cell), element: nodeElement, anchor, hint: before ? 'before' : 'after'};
    }

    applyDrop = function (drag, target) {
      if (target.kind === 'page') {
        mutate({type: 'section.add', page_type: data.page, section_key: drag.key});
        return;
      }
      if (target.kind === 'store-cell') {
        mutate(drag.kind === 'move-section'
          ? {type: 'section.move_to_cell', section_id: drag.id, cell_id: target.cell, at_index: target.index}
          : {type: 'cell.add_section', section_key: drag.key, cell_id: target.cell});
        return;
      }
      if (target.kind === 'header') {
        if (drag.id) composition('place', {placement: 'before_header'}, nodeFor(drag.id).region);
        else composition('create', {placement: 'before_header'});
      } else if (drag.id) {
        composition('move', {node_id: drag.id, parent_cell_id: target.entry.id, before_id: target.anchor}, target.entry.region);
      } else if (Object.hasOwn(elements, drag.kind)) {
        insertInto(drag.kind, target.entry.id, target.entry.region, target.anchor);
      }
    };
    sizeCanvas();
    showTrackHandles(doc);
    // Only layers read canvas DOM. Rebuilding an open library would detach
    // the card holding pointer capture if the canvas finishes loading mid-drag.
    if (canvasRefresh) {
      const refresh = canvasRefresh;
      canvasRefresh = null;
      restoreCanvasPosition(doc, refresh);
      refresh.resolve();
    } else if (savedWorkspace && !workspaceRestored) {
      workspaceRestored = true;
      restoreCanvasPosition(doc, savedWorkspace);
      panel.scrollTop = savedWorkspace.panelTop;
    } else if (rail === 'layers') renderPanel();
  });

  function modal(title, ...children) {
    el('modalTitle').textContent = title;
    el('modalBody').replaceChildren(...children);
    el('modalFoot').replaceChildren();
    el('modalBackdrop').classList.add('open');
    el('modalClose').focus();
  }

  function closeModal() { el('modalBackdrop').classList.remove('open'); }

  function publishedVersions() {
    const controls = [];
    if (data.published) {
      controls.push(button('باز کردن فروشگاه منتشرشده', () => window.open(data.published, '_blank', 'noopener')));
    }
    for (const version of data.versions) {
      const label = 'بازگردانی نسخه ' + version.number;
      controls.push(button(label, () => modal(label,
        button('جایگزینی پیش‌نویس با این نسخه', () => write('restore',
          {base_draft_id: data.draft}, version.url), 'btn-primary'))));
    }
    modal('نسخه منتشرشده', ...controls);
  }

  el('btnStudioPreview').after(button('نسخه منتشرشده', publishedVersions));


  function templateCard(template, master) {
    const card = document.createElement('div');
    card.className = 'tpl-market-card';
    // This markup comes from the checked-in reference. Registry data is
    // assigned separately as text or validated palette colors.
    const thumb = document.createElement('template');
    thumb.innerHTML = data.template_thumbnail;
    const thumbnail = thumb.content.querySelector('.tpl-thumb');
    thumbnail.querySelector('span').textContent = template.label.split('—')[0];
    for (const [key, color] of Object.entries(template.colors)) {
      if (/^#[0-9a-f]{6}$/i.test(color)) thumbnail.style.setProperty('--v4-thumb-' + key, color);
    }
    const body = document.createElement('div');
    body.className = 'tpl-card-body';
    const line = document.createElement('div');
    line.style.cssText = 'display:flex;justify-content:space-between;align-items:center;';
    const title = document.createElement('strong');
    title.style.fontSize = '12.5px';
    title.textContent = template.label;
    const version = document.createElement('span');
    version.className = 'status-pill st-pub';
    version.textContent = (master ? 'عمومی ' : '') + 'v' + template.version;
    line.append(title, version);
    const meta = document.createElement('div');
    meta.style.cssText = 'font-size:11px;color:var(--ui-text-muted)';
    meta.textContent = template.description + ' • ' + template.page_count + ' صفحه';
    body.append(line, meta);
    const actions = document.createElement('div');
    actions.className = 'tpl-card-actions';
    if (master) {
      for (const label of ['ویرایش Draft', 'پیش‌نمایش', 'کپی', 'JSON', 'آرشیو']) {
        const control = button(label, () => {});
        unsupported(control);
        actions.append(control);
      }
    } else {
      for (const label of ['پیش‌نمایش', 'استفاده مستقیم']) {
        const control = button(label, () => {});
        unsupported(control);
        actions.append(control);
      }
      const customize = button('شخصی‌سازی', () => modal('جایگزینی طراحی صفحه‌های قالب با نسخهٔ انتخاب‌شده',
        button('تأیید اعمال به پیش‌نویس', () => write('template', {
          template_key: template.key, template_version: template.version, confirm_replace: true,
        }), 'btn-primary')), 'btn-primary');
      customize.style.cssText = 'flex:1;justify-content:center;';
      actions.append(customize);
    }
    card.append(thumbnail, body, actions);
    return card;
  }

  function renderTemplates(master) {
    const query = el(master ? 'masterSearch' : 'gallerySearch').value.trim().toLowerCase();
    const grid = el(master ? 'masterTemplateGrid' : 'galleryTemplateGrid');
    const status = el('masterStatusFilter').value;
    grid.replaceChildren();
    if (master && !['all', 'published'].includes(status)) return;
    for (const template of data.templates) {
      if (!query || (template.label + ' ' + template.description).toLowerCase().includes(query)) {
        grid.append(templateCard(template, master));
      }
    }
  }

  function showEnvironment(name) {
    for (const [key, view, control] of [
      ['master', 'viewMasterManager', 'envBtnMaster'],
      ['gallery', 'viewGallery', 'envBtnGallery'],
      ['customer', 'viewStudio', 'envBtnCustomer'],
    ]) {
      el(view).classList.toggle('active', name === key);
      el(control).classList.toggle('active', name === key);
    }
    if (name === 'customer') sizeCanvas();
    else renderTemplates(name === 'master');
  }

  const stats = el('masterStatsRow');
  for (const [value, label] of [
    [data.templates.length, 'کل قالب‌های کارخانه'],
    [data.templates.length, 'منتشرشده در گالری عمومی'],
    ['—', 'دارای تغییرات پیش‌نویس منتشرنشده'],
    ['—', 'فروشگاه‌های آزمایشی مستقل'],
  ]) {
    const card = document.createElement('div');
    card.className = 'stat-card';
    const count = document.createElement('span');
    count.className = 'stat-val';
    count.textContent = value;
    const caption = document.createElement('span');
    caption.className = 'stat-lbl';
    caption.textContent = label;
    card.append(count, caption);
    stats.append(card);
  }
  el('galleryCountBadge').textContent = data.templates.length + ' قالب منتشرشده';
  el('gallerySearch').addEventListener('input', () => renderTemplates(false));
  el('masterSearch').addEventListener('input', () => renderTemplates(true));
  el('masterStatusFilter').addEventListener('change', () => renderTemplates(true));

  const cleanFrame = document.createElement('iframe');
  cleanFrame.title = 'پیش‌نمایش پیش‌نویس';
  cleanFrame.style.cssText = 'display:block;border:0;width:100%;height:80vh';
  const pagePicker = el('previewPageSelect');
  for (const [key, label] of data.pages) pagePicker.add(new Option(label, key));
  pagePicker.addEventListener('change', () => { cleanFrame.src = urlFor('preview', pagePicker.value); });
  el('previewFrame').append(cleanFrame);
  for (const control of el('previewOverlay').querySelectorAll('[data-prev-w]')) {
    control.addEventListener('click', () => setPreviewWidth(control.dataset.prevW));
  }

  function setPreviewWidth(width) {
    el('previewFrame').style.width = width + 'px';
    for (const control of el('previewOverlay').querySelectorAll('[data-prev-w]')) {
      control.classList.toggle('active', control.dataset.prevW === String(width));
    }
  }

  function openPreview() {
    pagePicker.value = data.page;
    cleanFrame.src = urlFor('preview');
    setPreviewWidth(viewport.value);
    el('previewTitle').textContent = 'پیش‌نمایش پیش‌نویس — ' + data.store;
    el('previewOverlay').classList.add('open');
    el('btnExitPreview').focus();
  }

  function closePreview() {
    el('previewOverlay').classList.remove('open');
    cleanFrame.removeAttribute('src');
    el('btnStudioPreview').focus();
  }

  const bindings = {
    envBtnMaster: () => showEnvironment('master'),
    envBtnGallery: () => showEnvironment('gallery'),
    envBtnCustomer: () => showEnvironment('customer'),
    btnGoToActiveStore: () => showEnvironment('customer'),
    btnUndo: () => history('undo'),
    btnRedo: () => history('redo'),
    btnCloseLeft: () => { el('leftPanel').classList.add('collapsed'); sizeCanvas(); },
    btnZoomIn: () => changeZoom(0.1),
    btnZoomOut: () => changeZoom(-0.1),
    zoomVal: () => { zoom = null; sizeCanvas(); },
    btnToggleGrid: () => {
      const visible = el('gridOverlay').classList.toggle('visible');
      el('btnToggleGrid').classList.toggle('active', visible);
      el('btnToggleGrid').setAttribute('aria-pressed', String(visible));
    },
    btnToggleTheme: () => {
      document.documentElement.dataset.theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    },
    modalClose: closeModal,
    closeElementEditor: () => el('elementEditor').classList.remove('open'),
    hudClose: () => select(null),
    hudEdit: editSelection,
    hudMoveLeft: () => moveSelection('left'),
    hudMoveRight: () => moveSelection('right'),
    hudMoveUp: () => moveSelection('up'),
    hudMoveDown: () => moveSelection('down'),
    hudDuplicate: () => {
      if (selectedSection) mutate({type: 'section.duplicate', section_id: selectedSection});
      else if (selection) composition('duplicate', {node_id: selection.id});
    },
    hudDelete: () => {
      if (selectedSection) modal('حذف بخش', button('حذف از پیش‌نویس', () => mutate({type: 'section.remove', section_id: selectedSection})));
      else if (selection) modal('حذف عنصر', button('حذف از پیش‌نویس', () => composition(selection.id === selection.group.root ? 'remove_region' : 'remove', {node_id: selection.id, confirm_subtree: true})));
    },
    hudLayout: () => {
      const cell = selection?.node.type === 'cell' ? selection.id : selection?.node.children[0];
      if (!cell) return;
      const instructions = document.createElement('div');
      instructions.style.cssText = 'font-size:12px;color:var(--ui-text-2)';
      instructions.textContent = 'تعداد خانه‌ها را انتخاب کنید. سپس مرز بین خانه‌ها را بکشید. محتوای موجود حفظ می‌شود.';
      const grid = document.createElement('div');
      grid.className = 'v4-layout-options';
      for (const axis of ['inline', 'block']) {
        for (const count of [2, 3, 4]) {
          const columns = axis === 'inline';
          const control = button(count + (columns ? ' ستون' : ' ردیف'),
            () => composition('split', {cell_id: cell, axis, count}), '');
          const ns = 'http://www.w3.org/2000/svg';
          const icon = document.createElementNS(ns, 'svg');
          icon.setAttribute('width', '74');
          icon.setAttribute('height', '40');
          icon.setAttribute('viewBox', '0 0 74 40');
          icon.setAttribute('aria-hidden', 'true');
          for (let index = 0; index < count; index++) {
            const bar = document.createElementNS(ns, 'rect');
            const attrs = {
              x: columns ? 2 + index * 70 / count : 2,
              y: columns ? 2 : 2 + index * 36 / count,
              width: columns ? 70 / count - 2 : 68,
              height: columns ? 34 : 36 / count - 2,
              rx: 2, fill: '#7770df33', stroke: '#635be6',
            };
            for (const [key, value] of Object.entries(attrs)) bar.setAttribute(key, value);
            icon.append(bar);
          }
          control.prepend(icon);
          grid.append(control);
        }
      }
      const options = [instructions, grid];
      if (selection.id === selection.group.root) {
        for (const [placement, title] of Object.entries(placements)) {
          if (placement === selection.group.placement) continue;
          if (placement.startsWith('home_') && data.page !== 'home') continue;
          if (placement !== 'unplaced' && Object.values(data.regions).some(group => group.placement === placement)) continue;
          options.push(button(placement === 'unplaced' ? 'انتقال به ترکیب‌های بدون جایگاه' : 'قرار دادن ' + title,
            () => composition('place', {placement})));
        }
      }
      const container = selection.node.type === 'container' ? selection : nodeFor(selection.parent?.[0]);
      const mode = breakpoint();
      const tracks = (container?.node.overrides?.[mode]?.layout || container?.node.layout)?.tracks || [];
      for (const [index, leading] of tracks.slice(0, -1).entries()) {
        const trailing = tracks[index + 1];
        const form = document.createElement('form');
        const input = field(form, 'درصد مسیر ' + (index + 1), leading.weight / 100, {
          type: 'number', min: 0.01, max: (leading.weight + trailing.weight - 1) / 100,
        });
        input.step = '0.01';
        input.required = true;
        form.append(button('اعمال نسبت', () => form.requestSubmit()));
        form.addEventListener('submit', event => {
          event.preventDefault();
          resizeTracks(container, leading, trailing, Math.round(input.valueAsNumber * 100), mode);
        });
        options.push(form);
      }
      modal('چیدمان ' + el('hudTag').textContent, ...options);
      el('modalFoot').append(button('بستن', closeModal));
    },
    btnCustomerPublish: () => {
      const description = document.createElement('p');
      description.textContent = 'یک نسخه مستقل و ثابت از پیش‌نویس فعلی فروشگاه ذخیره می‌شود.';
      modal('انتشار فروشگاه', description);
      el('modalFoot').append(
        button('انصراف', closeModal),
        button('تأیید انتشار', () => write('publish', {draft_id: data.draft}), 'btn-primary'),
      );
    },
    btnStudioPreview: openPreview,
    btnExitPreview: closePreview,
  };

  for (const [id, handler] of Object.entries(bindings)) el(id)?.addEventListener('click', handler);
  for (const id of [
    'btnQuickClearHeader', 'btnQuickClearFooter', 'btnIsolationLab', 'btnToggleLang',
    'btnStudioExport', 'btnOpenIsolationFromGallery',
    'btnImportTemplateJson', 'btnNewTplFromExisting', 'btnNewTplScratch', 'btnResetFactoryData', 'galleryIndustryFilter',
    'galleryStyleFilter', 'modeSimpleBtn', 'modeProBtn',
    'hudSaveComp',
  ]) if (el(id)) unsupported(el(id));

  for (const control of document.querySelectorAll('.rail [data-rail]')) {
    if (!Object.hasOwn(titles, control.dataset.rail)) {
      unsupported(control);
      continue;
    }
    control.addEventListener('click', () => {
      rail = control.dataset.rail;
      document.querySelector('.rail .active')?.classList.remove('active');
      control.classList.add('active');
      el('leftPanel').classList.remove('collapsed');
      renderPanel();
      sizeCanvas();
    });
  }

  for (const [key, label] of data.pages) el('pageSelect').add(new Option(label, key));
  el('pageSelect').value = data.page;
  el('pageSelect').addEventListener('change', event => goToPage(event.target.value));
  el('globalStoreSelect').add(new Option(data.store));
  el('globalStoreSelect').disabled = true;
  el('artboardPageTitle').textContent = el('pageSelect').selectedOptions[0].textContent;
  const contextTitle = document.createElement('strong');
  contextTitle.textContent = 'Customer Studio — ' + data.store;
  el('studioCtxLeft').replaceChildren(contextTitle);
  const galleryShortcut = button('تغییر قالب از گالری', () => showEnvironment('gallery'));
  galleryShortcut.id = 'ctxGoGal';
  el('studioCtxRight').append(galleryShortcut);
  el('btnUndo').disabled = !data.history.can_undo;
  el('btnRedo').disabled = !data.history.can_redo;
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      if (activeDrag) endDrag();
      if (el('previewOverlay').classList.contains('open')) closePreview();
      else if (el('elementEditor').classList.contains('open')) el('closeElementEditor').click();
      else if (el('modalBackdrop').classList.contains('open')) closeModal();
      else select(null);
    }
  });
  if (savedWorkspace && Object.hasOwn(titles, savedWorkspace.rail)) {
    rail = savedWorkspace.rail;
    zoom = savedWorkspace.zoom;
    for (const id of savedWorkspace.collapsed) collapsedLayers.add(id);
    document.querySelector('.rail .active')?.classList.remove('active');
    document.querySelector('.rail [data-rail="' + rail + '"]')?.classList.add('active');
    el('leftPanel').classList.toggle('collapsed', savedWorkspace.panelClosed);
    if (rail !== 'layers') renderPanel();
  }
  const {v4Saved, v4Workspace, ...viewState} = window.history.state || {};
  status.textContent = typeof v4Saved === 'string' ? v4Saved : 'پیش‌نویس R4';
  if (v4Saved) window.history.replaceState(viewState, '');
  const canvasUrl = urlFor('canvas');
  canvasUrl.searchParams.set('v4_canvas', '1');
  frame.src = canvasUrl;
  window.addEventListener('resize', sizeCanvas);
  sizeCanvas();
})();
