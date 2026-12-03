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
  const frame = document.createElement('iframe');
  frame.title = 'بوم فروشگاه';
  frame.style.cssText = 'display:block;width:100%;height:100%;border:0';
  el('canvasRoot').append(frame);
  // The R4 iframe remains clipped to the artboard. Its sibling HUD must
  // receive pointer events when a handle extends just beyond an edge.
  el('artboardFrame').style.overflow = 'visible';
  el('canvasRoot').style.overflow = 'hidden';

  let rail = 'layers';
  let zoom = 1;
  let selection = null;
  let selectedSection = null;
  let busy = false;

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

  async function write(key, fields, endpoint = data.urls[key]) {
    if (busy) return;
    busy = true;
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
        status.textContent = messages[result.code] || result.message || 'تغییر ذخیره نشد.';
        return;
      }
      location.reload();
    } catch {
      status.textContent = 'نتیجهٔ درخواست مشخص نیست. پیش‌نویس را دوباره بررسی کنید.';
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

  const elements = {
    container: ['کانتینر', {}],
    text: ['متن', {text: 'متن جدید'}],
    button: ['دکمه', {text: 'دکمه', link: {kind: 'internal_path', value: '/'}}],
    icon: ['آیکون', {key: 'RS-0466'}],
    link: ['پیوند', {text: 'پیوند', link: {kind: 'internal_path', value: '/'}}],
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
    composition('insert', {parent_cell_id: cell, element_type: kind, props: elements[kind][1]}, target.region);
  }

  const titles = {
    pages: 'صفحات و هدر/فوتر مشترک', layers: 'ساختار لایه‌ها (Drag & Drop)',
    design_system: 'سیستم طراحی مرکزی',
    elements: 'Element Library (عناصر مستقل)', sections: 'Section Library (بخش‌های آماده)',
  };

  function goToPage(page) {
    const url = new URL(location.href);
    url.searchParams.set('page', page);
    url.searchParams.delete('resource');
    location.assign(url);
  }

  function appendSections(entries) {
    for (const item of entries) {
      row(item.label, () => mutate({type: 'section.add', page_type: data.page, section_key: item.key}));
    }
  }

  function heading(label) {
    const title = document.createElement('strong');
    title.textContent = label;
    panel.append(title);
  }

  function renderPanel() {
    panel.replaceChildren();
    el('leftPanelTitle').textContent = titles[rail];
    if (rail === 'pages') {
      for (const [key, label] of data.pages) row(label, () => goToPage(key), key === data.page ? '✓' : 'باز کردن');
    } else if (rail === 'sections') {
      const save = button('+ ذخیره انتخاب فعلی در Section Library', () => {}, 'btn-primary');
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
      const grid = document.createElement('div');
      grid.className = 'lib-grid';
      for (const [kind, [label]] of Object.entries(elements)) {
        const card = button(label, () => insert(kind), 'lib-card');
        card.draggable = true;
        card.addEventListener('dragstart', event => event.dataTransfer.setData('application/x-rastisi-element', kind));
        grid.append(card);
      }
      panel.append(grid);
    } else {
      for (const node of frame.contentDocument?.querySelectorAll('[data-section-id], [data-composition-node]') || []) {
        const entry = nodeFor(node.dataset.compositionNode);
        const label = node.dataset.sectionLabel || elements[entry?.node.type]?.[0] || 'خانه';
        const item = row(label, () => {
          node.scrollIntoView({block: 'nearest'});
          select(node);
        }, entry?.id === selection?.id && entry ? '✓' : '');
        item.dataset.v4Layer = entry?.id || node.dataset.sectionId;
      }
    }
  }

  function select(target) {
    selection = nodeFor(target?.dataset.compositionNode);
    const sectionId = Number(target?.dataset.sectionId);
    selectedSection = !selection && Number.isSafeInteger(sectionId) && sectionId > 0 ? sectionId : null;
    const hud = el('selectionHud');
    const toolbar = hud.querySelector('.hud-toolbar');
    const selected = Boolean(selection || selectedSection);
    hud.classList.toggle('visible', selected);
    toolbar.classList.toggle('is-visible', selected);
    if (selected) {
      const box = target.getBoundingClientRect();
      Object.assign(hud.style, {left: box.left + 'px', top: box.top + 'px', width: box.width + 'px', height: box.height + 'px'});
      el('hudTag').textContent = selectedSection ? target.dataset.sectionLabel : elements[selection.node.type]?.[0] || 'خانه';
      el('hudDims').textContent = Math.round(box.width) + ' × ' + Math.round(box.height);
      const kind = selection?.node.type;
      el('hudDuplicate').disabled = Boolean(selection && (!selection.parent || kind === 'cell'));
      el('hudDelete').disabled = kind === 'cell';
      for (const id of ['hudMoveLeft', 'hudMoveRight', 'hudMoveUp', 'hudMoveDown']) {
        el(id).disabled = ['cell', 'container'].includes(kind) ||
          Boolean(selectedSection && ['hudMoveLeft', 'hudMoveRight'].includes(id));
      }
      for (const handle of hud.querySelectorAll('[data-handle]')) handle.hidden = !selection || kind === 'cell';
      el('hudLayout').disabled = !['cell', 'container'].includes(kind);
    }
    if (rail === 'layers') renderPanel();
  }

  function breakpoint() {
    const width = Number(viewport.value);
    return width <= 480 ? 'mobile' : width <= 900 ? 'tablet' : 'base';
  }

  function selectedStyle(target, mode) {
    return mode === 'base' ? target.node.style || {} : target.node.overrides?.[mode]?.style || {};
  }

  function field(parent, label, value, options = {}) {
    const row = document.createElement('label');
    row.className = 'field-row';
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
    row.append(label, input);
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
    tabs.replaceChildren();
    body.replaceChildren(form);
    const groups = [];

    function group(title) {
      const area = document.createElement('section');
      const control = button(title, () => {
        for (const [pane, tab] of groups) {
          pane.hidden = pane !== area;
          tab.classList.toggle('active', pane === area);
          tab.setAttribute('aria-selected', String(pane === area));
        }
      }, '');
      control.setAttribute('role', 'tab');
      area.setAttribute('role', 'tabpanel');
      form.append(area);
      tabs.append(control);
      groups.push([area, control]);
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
    for (const [key, label] of [['foreground', 'رنگ متن'], ['background', 'رنگ پس‌زمینه'], ['border_color', 'رنگ خط دور']]) {
      const input = field(appearance, label, style[key]);
      input.placeholder = '#RRGGBB';
      input.pattern = '#[a-fA-F0-9]{6}';
      styleInputs[key] = input;
    }
    for (const [key, label, min, max] of [
      ['font_size_px', 'اندازه متن', 10, 72], ['font_weight', 'وزن متن', 100, 900],
      ['border_width_px', 'ضخامت خط دور', 0, 32], ['radius_px', 'گردی گوشه', 0, 256],
      ['padding_px', 'فاصله داخلی', 0, 256], ['margin_px', 'فاصله بیرونی', 0, 256],
      ['gap_px', 'فاصله عناصر', 0, 64], ['opacity_pct', 'شفافیت', 0, 100],
    ]) styleInputs[key] = field(appearance, label, style[key], {type: 'number', min, max});
    styleInputs.align = field(appearance, 'تراز', style.align, {
      choices: [['', 'پیش‌فرض'], ['start', 'ابتدا'], ['center', 'مرکز'], ['end', 'انتها']],
    });
    styleInputs.shadow = field(appearance, 'سایه', style.shadow, {
      choices: [['', 'پیش‌فرض'], ['none', 'بدون سایه'], ['soft', 'ملایم'], ['strong', 'قوی']],
    });

    const props = target.node.props || {};
    const content = mode === 'base' && (props.text !== undefined || props.key)
      ? group('محتوا و لینک') : null;
    const text = content && props.text !== undefined ? field(content, 'متن', props.text) : null;
    const link = content && props.link ? field(content, 'نشانی پیوند', props.link.value) : null;
    const icon = content && props.key ? field(content, 'شناسه آیکون', props.key) : null;
    groups[0][1].click();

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
    zoom = 1;
    select(null);
    sizeCanvas();
    if (frame.contentDocument) showTrackHandles(frame.contentDocument);
  });
  function sizeCanvas() {
    const width = Number(viewport.value);
    const scale = Math.min(zoom, Math.max(0.25, (el('canvasViewport').clientWidth - 32) / width));
    wrapper.style.width = width + 'px';
    wrapper.style.transform = 'scale(' + scale + ')';
    scaleBox.style.width = width * scale + 'px';
    el('artboardDimsText').textContent = width + 'px';
    el('zoomVal').textContent = Math.round(scale * 100) + '%';
    const height = frame.contentDocument?.documentElement?.scrollHeight || 600;
    el('canvasRoot').style.height = Math.max(600, height) + 'px';
    scaleBox.style.height = wrapper.offsetHeight * scale + 'px';
  }

  const moveType = 'application/x-rastisi-node';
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
          const weightAt = pointer => bounded(leading.weight + Math.round(forward *
            (coordinate(pointer) - start) * 10000 / Math.max(1, length)));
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
    doc.addEventListener('click', event => {
      if (event.target.closest('[data-v4-track-handle]')) return;
      const target = event.target.closest('[data-composition-node], [data-section-id]');
      if (target || event.target.closest('a,button,form')) event.preventDefault();
      select(target);
      if (event.target.closest('[data-composition-cell-add]')) {
        document.querySelector('.rail [data-rail="elements"]').click();
      }
    }, true);
    doc.addEventListener('submit', event => event.preventDefault(), true);
    doc.addEventListener('dragstart', event => {
      const source = event.target.closest('[data-composition-movable]');
      if (source) event.dataTransfer.setData(moveType, source.dataset.compositionNode);
    });
    doc.addEventListener('dragover', event => {
      if (event.dataTransfer.types.some(type => type === 'application/x-rastisi-element' || type === moveType)) {
        event.preventDefault();
      }
    });
    doc.addEventListener('drop', event => {
      const moving = nodeFor(event.dataTransfer.getData(moveType));
      const target = nodeFor(event.target.closest('[data-composition-node]')?.dataset.compositionNode);
      if (moving) {
        event.preventDefault();
        if (target?.node.type === 'cell' && moving.region === target.region) {
          composition('move', {node_id: moving.id, parent_cell_id: target.id}, moving.region);
        }
        return;
      }
      const kind = event.dataTransfer.getData('application/x-rastisi-element');
      if (!Object.hasOwn(elements, kind)) return;
      event.preventDefault();
      insert(kind, target);
    });
    sizeCanvas();
    showTrackHandles(doc);
    renderPanel();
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


  function renderGallery() {
    const query = el('gallerySearch').value.trim().toLowerCase();
    const grid = el('galleryTemplateGrid');
    grid.replaceChildren();
    for (const template of data.templates) {
      if (!query || (template.label + ' ' + template.description).toLowerCase().includes(query)) {
        const card = document.createElement('article');
        card.className = 'tpl-market-card';
        const body = document.createElement('div');
        body.className = 'tpl-card-body';
        const title = document.createElement('strong');
        title.textContent = template.label;
        const description = document.createElement('p');
        description.textContent = template.description;
        body.append(title, description);
        const actions = document.createElement('div');
        actions.className = 'tpl-card-actions';
        actions.append(button('شخصی‌سازی', () => modal('جایگزینی طراحی صفحه‌های قالب با نسخهٔ انتخاب‌شده',
          button('تأیید اعمال به پیش‌نویس', () => write('template', {
            template_key: template.key, template_version: template.version, confirm_replace: true,
          }), 'btn-primary'))));
        card.append(body, actions);
        grid.append(card);
      }
    }
  }

  function showGallery(open) {
    el('viewGallery').classList.toggle('active', open);
    el('viewStudio').classList.toggle('active', !open);
    el('envBtnGallery').classList.toggle('active', open);
    el('envBtnCustomer').classList.toggle('active', !open);
    if (open) renderGallery();
    else sizeCanvas();
  }

  el('galleryCountBadge').textContent = data.templates.length + ' قالب قابل انتخاب';
  el('gallerySearch').addEventListener('input', renderGallery);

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
    envBtnGallery: () => showGallery(true),
    envBtnCustomer: () => showGallery(false),
    btnGoToActiveStore: () => showGallery(false),
    btnUndo: () => history('undo'),
    btnRedo: () => history('redo'),
    btnCloseLeft: () => { el('leftPanel').classList.add('collapsed'); sizeCanvas(); },
    btnZoomIn: () => { zoom = Math.min(2, zoom + 0.1); sizeCanvas(); },
    btnZoomOut: () => { zoom = Math.max(0.25, zoom - 0.1); sizeCanvas(); },
    zoomVal: () => { zoom = 1; sizeCanvas(); },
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
      const options = ['inline', 'block'].flatMap(axis => [2, 3, 4].map(count =>
        button(count + (axis === 'inline' ? ' ستون' : ' ردیف'),
          () => composition('split', {cell_id: cell, axis, count}))));
      if (selection.group.placement === 'unplaced') {
        options.push(button('قرار دادن پیش از هدر', () => composition('place', {placement: 'before_header'})));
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
      modal('چیدمان', ...options);
    },
    btnCustomerPublish: () => modal('انتشار فروشگاه',
      button('تأیید انتشار', () => write('publish', {draft_id: data.draft}), 'btn-primary')),
    btnStudioPreview: openPreview,
    btnExitPreview: closePreview,
  };

  for (const [id, handler] of Object.entries(bindings)) el(id)?.addEventListener('click', handler);
  for (const id of [
    'btnQuickClearHeader', 'btnQuickClearFooter', 'btnIsolationLab', 'btnToggleLang',
    'btnStudioExport', 'envBtnMaster', 'btnOpenIsolationFromGallery', 'galleryIndustryFilter',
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
  el('studioCtxLeft').textContent = 'Customer Studio — ' + data.store;
  const legacy = document.createElement('a');
  legacy.className = 'btn-secondary';
  legacy.href = data.urls.editor;
  legacy.textContent = 'تنظیمات کامل در R4';
  el('studioCtxRight').append(legacy);
  el('btnUndo').disabled = !data.history.can_undo;
  el('btnRedo').disabled = !data.history.can_redo;
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      if (el('previewOverlay').classList.contains('open')) closePreview();
      else if (el('elementEditor').classList.contains('open')) el('closeElementEditor').click();
      else if (el('modalBackdrop').classList.contains('open')) closeModal();
      else select(null);
    }
  });
  status.textContent = 'پیش‌نویس R4';
  frame.src = urlFor('canvas');
  window.addEventListener('resize', sizeCanvas);
  sizeCanvas();
})();
