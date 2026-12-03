(function () {
  'use strict';
  const launch = document.querySelector('[data-composition-open]');
  const tools = document.querySelector('[data-composition-tools]');
  const dialog = document.querySelector('[data-composition-dialog]');
  const R4 = window.RastiSiR4;
  if (!launch || !tools || !dialog || !R4) return;

  const status = document.querySelector('[data-composition-status]');
  const form = dialog.querySelector('form');
  const styleFields = [
    'foreground', 'background', 'font_size_px', 'font_weight', 'gap_px', 'align',
    'border_color', 'border_width_px', 'radius_px', 'padding_px', 'margin_px', 'opacity_pct', 'shadow',
  ];
  const dimensions = ['width', 'height'];
  const visualControls = Array.from(form.querySelectorAll('[data-composition-control]'));
  const layoutDialog = document.querySelector('[data-composition-layout-dialog]');
  const shell = document.querySelector('[data-r4-shell]');
  const actions = document.getElementById('r4-composition-actions');
  const labels = {container: 'کانتینر', cell: 'خانه', text: 'متن', link: 'پیوند', button: 'دکمه', icon: 'آیکون', image: 'تصویر'};
  const viewport = {get value() {
    const device = R4.getDevice();
    return device === 'mobile' || device === 'tablet' ? device : 'base';
  }};
  let tree = {}, draftId, selection, attached, dragged, moving, busy = false;
  let generation = 0, dropTarget;

  function selected() {
    for (const [regionId, region] of Object.entries(tree)) {
      if (region.nodes[selection]) return { regionId, region, node: region.nodes[selection] };
    }
    return {};
  }

  function parentOf(region, id) {
    return Object.entries(region.nodes).find(([, node]) => node.children?.includes(id));
  }

  function feedback(state, message) {
    status.dataset.state = state;
    status.textContent = message;
  }

  function layoutMenu(node) {
    const panel = document.createElement('div');
    panel.className = 'r4-composition-layout-menu';
    for (const axis of ['inline', 'block']) {
      for (const count of [2, 3, 4]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.compositionSplit = axis + ':' + count;
        button.disabled = node.type === 'container' && count < node.children.length;
        button.setAttribute('role', 'menuitem');
        const diagram = document.createElement('span');
        diagram.className = 'r4-composition-diagram';
        diagram.dataset.axis = axis;
        diagram.setAttribute('aria-hidden', 'true');
        for (let i = 0; i < count; i++) diagram.append(document.createElement('i'));
        button.append(diagram, count + (axis === 'inline' ? ' ستون' : ' ردیف'));
        panel.append(button);
      }
    }
    if (node.type === 'container' && node.children.length < 4) {
      const add = document.createElement('button');
      add.type = 'button';
      add.dataset.compositionAction = 'add-cell';
      add.textContent = '＋ افزودن خانه';
      panel.append(add);
    }
    return panel;
  }

  function setSelection(id) {
    selection = id;
    const {node, region} = selected();
    const composer = R4.composer;
    composer.setVisualLayers(renderLayers);
    if (!node) {
      composer.showVisualSelection(null);
      drawHandles();
      return;
    }
    const controls = actions.content.firstElementChild.cloneNode(true);
    const isRoot = id === region.root;
    for (const button of controls.querySelectorAll('button')) {
      const action = button.dataset.compositionAction;
      if ((action === 'layout' && !['container', 'cell'].includes(node.type)) ||
          (action === 'parent' && isRoot) ||
          (action === 'place' && (!isRoot || region.placement === 'before_header')) ||
          (['remove', 'duplicate'].includes(action) && (node.type === 'cell' || (isRoot && action === 'duplicate'))) ||
          (['up', 'down', 'left', 'right'].includes(action) && !moveTarget(action))) button.remove();
    }
    composer.showVisualSelection({
      key: ['composition', id, viewport.value, controls.childElementCount, generation, region.placement].join(':'),
      title: labels[node.type],
      element: doc => doc.querySelector('[data-composition-node="' + CSS.escape(id) + '"]'),
      controls,
      clear() { selection = null; composer.setVisualLayers(renderLayers); drawHandles(); },
    });
    drawHandles();
  }

  function renderLayers() {
    const list = document.createDocumentFragment();
    if (!Object.keys(tree).length) return list;
    const heading = document.createElement('div');
    heading.className = 'rs-cmp-sec';
    heading.textContent = 'عناصر ترکیب';
    list.append(heading);
    function add(region, id, depth, position) {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'rs-cmp-node';
      row.style.setProperty('--d', depth);
      const node = region.nodes[id];
      const name = node.props?.text || node.props?.label || node.props?.key;
      const title = name ? labels[node.type] + ' · ' + name : labels[node.type] + ' ' + position;
      const badge = document.createElement('span');
      badge.className = 'layer-dot';
      badge.setAttribute('aria-hidden', 'true');
      badge.textContent = {container: 'C', cell: 'C', text: 'T', icon: 'I', button: 'B', link: 'L', image: 'I'}[node.type] || '';
      row.setAttribute('aria-label', title);
      row.append(badge, document.createTextNode(title));
      if (id === selection) row.setAttribute('aria-current', 'true');
      row.addEventListener('click', () => {
        attached?.querySelector('[data-composition-node="' + CSS.escape(id) + '"]')?.scrollIntoView({block: 'nearest'});
        setSelection(id);
      });
      list.append(row);
      node.children?.forEach((child, index) => add(region, child, depth + 1, index + 1));
    }
    Object.values(tree).forEach((region, index) => add(region, region.root, 0, index + 1));
    return list;
  }

  async function load(ready = true) {
    try {
      const url = new URL(tools.dataset.treeUrl, location.href);
      url.searchParams.set('page', document.querySelector('[data-r4-page-type]').dataset.r4PageType);
      const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', signal: AbortSignal.timeout(12000)});
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (!data.draft_id) throw new Error();
      tree = data.composition?.regions || {};
      draftId = data.draft_id;
      generation++;
      for (const button of tools.querySelectorAll('[data-composition-element]')) button.disabled = false;
      attach();
      setSelection(selected().node ? selection : null);
      if (ready) feedback('ready', 'آماده');
      return true;
    } catch (error) {
      draftId = undefined;
      for (const button of tools.querySelectorAll('[data-composition-element]')) button.disabled = true;
      feedback('error', 'خواندن ترکیب ممکن نشد. کتابخانه را دوباره باز کنید.');
      return false;
    }
  }

  async function send(command, fields, regionId = selected().regionId) {
    if (busy || !draftId) return;
    busy = true;
    tools.setAttribute('aria-busy', 'true');
    feedback('saving', 'در حال ذخیره…');
    try {
      const oldRoots = new Set(Object.keys(tree));
      const result = await R4.enqueueMutation({
        type: 'composition.' + command, draft_id: draftId,
        operation_id: crypto.randomUUID(), region_id: regionId, ...fields,
      });
      if (!result?.ok) {
        feedback(result?.code === 'stale_revision' ? 'conflict' : 'error',
          result?.code === 'stale_revision' ? 'پیش‌نویس تغییر کرده است. صفحه را تازه کنید.' : 'تغییر ذخیره نشد.');
        R4.notify?.(status.textContent);
        return;
      }
      await R4.reloadPreview();
      if (!await load(false)) return;
      if (command === 'create') {
        const added = Object.keys(tree).find(key => !oldRoots.has(key));
        if (added) {
          openLibrary(false);
          setSelection(tree[added].root);
        }
      }
      feedback('saved', 'ذخیره شد.');
    } catch (error) {
      feedback('error', 'ارتباط با ویرایشگر قطع شد.');
    } finally {
      busy = false;
      tools.setAttribute('aria-busy', 'false');
    }
  }

  function cellFor(target, region) {
    if (!target || !region) return;
    if (region.nodes[target].type === 'cell') return target;
    if (region.nodes[target].type === 'container') return region.nodes[target].children[0];
    return parentOf(region, target)?.[0];
  }

  function insert(kind, target = selection) {
    const { region, regionId, node } = selected();
    if (kind === 'container') {
      if (node?.type === 'cell' && target === selection) {
        send('insert', {parent_cell_id: target, element_type: 'container'}, regionId);
      } else {
        send('create', {});
      }
      return;
    }
    const cell = cellFor(target, region);
    if (!cell) { feedback('ready', 'یک خانه روی بوم انتخاب کنید.'); return; }
    const defaults = {
      text: { text: 'متن جدید' },
      icon: { key: 'RS-0466' },
      button: { text: 'دکمه', link: { kind: 'internal_path', value: '/' } },
      link: { text: 'پیوند', link: { kind: 'internal_path', value: '/' } },
    };
    if (defaults[kind]) send('insert', { parent_cell_id: cell, element_type: kind, props: defaults[kind] }, regionId);
  }

  function moveTarget(direction) {
    const { region, node } = selected();
    if (!node || node.type === 'cell' || selection === region.root) return;
    const parent = parentOf(region, selection);
    if (!parent) return;
    const [cell, from] = parent;
    const index = from.children.indexOf(selection);
    if (direction === 'up' || direction === 'down') {
      const next = index + (direction === 'up' ? -1 : 1);
      if (next >= 0 && next < from.children.length) {
        const anchor = from.children[direction === 'up' ? next : next + 1];
        return {node_id: selection, parent_cell_id: cell, before_id: anchor || null};
      }
    }
    const group = parentOf(region, cell)?.[1];
    if (!group) return;
    const layout = group.overrides?.[viewport.value]?.layout || group.layout;
    const horizontal = direction === 'left' || direction === 'right';
    if ((layout.axis === 'inline') !== horizontal) return;
    const rtl = attached?.documentElement.dir === 'rtl';
    const forward = horizontal ? (direction === (rtl ? 'left' : 'right')) : direction === 'down';
    const target = group.children[group.children.indexOf(cell) + (forward ? 1 : -1)];
    if (target) return {node_id: selection, parent_cell_id: target};
  }

  function tab(name) {
    dialog.querySelectorAll('[data-composition-tab]').forEach(el => {
      const active = name === el.dataset.compositionTab;
      el.setAttribute('aria-selected', String(active));
      el.tabIndex = active ? 0 : -1;
    });
    dialog.querySelectorAll('[data-composition-panel]').forEach(el => { el.hidden = name !== el.dataset.compositionPanel; });
  }

  function syncVisualControl(control, value) {
    control.value = value ?? control.defaultValue;
  }

  for (const control of visualControls) {
    const field = form.elements[control.dataset.compositionControl];
    control.addEventListener('input', () => { field.value = control.value; });
    field.addEventListener('input', () => {
      if (field.validity.valid) syncVisualControl(control, field.value || undefined);
    });
  }

  function edit() {
    const { node } = selected();
    if (!node) return;
    form.reset();
    dialog.querySelector('h2').textContent = 'ویرایش عنصر — ' + labels[node.type];
    const mode = viewport.value;
    const props = node.props || {};
    const style = mode === 'base' ? node.style || {} : node.overrides?.[mode]?.style || {};
    const types = {
      text: mode === 'base' && ['text', 'link', 'button'].includes(node.type),
      link: mode === 'base' && ['link', 'button'].includes(node.type),
      icon: mode === 'base' && node.type === 'icon',
      axis: node.type === 'container',
      gap: ['container', 'cell'].includes(node.type),
      typography: ['text', 'link', 'button'].includes(node.type),
    };
    form.querySelectorAll('[data-composition-field]').forEach(el => { el.hidden = !types[el.dataset.compositionField]; });
    form.elements.text.value = props.text || '';
    form.elements.link.value = props.link?.value || '';
    form.elements.icon.value = props.key || '';
    const layoutPatch = mode === 'base' ? node.layout : node.overrides?.[mode]?.layout;
    form.elements.axis.value = layoutPatch?.axis || node.layout?.axis || 'inline';
    form.elements.row_sizing.value = layoutPatch?.row_sizing || '';
    updateRowControls();
    for (const axis of dimensions) {
      form.elements[axis + '_mode'].value = style[axis]?.mode || '';
      for (const key of ['px', 'min_px', 'max_px']) {
        const input = form.elements[axis + '_' + key];
        input.value = style[axis]?.[key] ?? '';
        input.placeholder = node.style?.[axis]?.[key] ?? '';
        input.setCustomValidity('');
      }
      updateSizeControls(axis);
    }
    for (const key of styleFields) {
      form.elements[key].value = style[key] ?? '';
    }
    for (const control of visualControls) {
      const key = control.dataset.compositionControl;
      syncVisualControl(control, style[key] ?? node.style?.[key]);
    }
    const content = types.text || types.icon || types.link;
    const layout = types.axis || types.gap;
    dialog.querySelector('[data-composition-tab="content"]').hidden = !content;
    dialog.querySelector('[data-composition-device-note]').textContent = ({
      base: 'چیدمان رایانه', tablet: 'چیدمان تبلت', mobile: 'چیدمان موبایل',
    })[mode];
    tab(content ? 'content' : layout ? 'layout' : 'style');
    dialog.showModal();
  }

  function updateRowControls() {
    form.elements.row_sizing.disabled = form.elements.axis.value !== 'block';
  }

  function updateSizeControls(axis) {
    const mode = form.elements[axis + '_mode'].value;
    for (const key of ['px', 'min_px', 'max_px']) {
      const input = form.elements[axis + '_' + key];
      input.disabled = key === 'px' ? mode !== 'fixed' : !mode;
      input.required = key === 'px' && mode === 'fixed';
      input.setCustomValidity('');
    }
  }

  form.elements.axis.addEventListener('change', updateRowControls);
  for (const axis of dimensions) {
    form.elements[axis + '_mode'].addEventListener('change', () => updateSizeControls(axis));
    for (const key of ['min_px', 'max_px']) {
      form.elements[axis + '_' + key].addEventListener('input', () => updateSizeControls(axis));
    }
  }

  function save() {
    const { node } = selected();
    if (!node) return;
    const mode = viewport.value;
    const style = { ...(mode === 'base' ? node.style : node.overrides?.[mode]?.style) };
    for (const key of styleFields) {
      const input = form.elements[key];
      if (input.closest('[hidden]:not([role=tabpanel])')) continue;
      if (!input.value) delete style[key];
      else style[key] = input.type === 'number' ? input.valueAsNumber : input.value;
    }
    for (const axis of dimensions) {
      const sizeMode = form.elements[axis + '_mode'].value;
      if (!sizeMode) {
        delete style[axis];
        continue;
      }
      const sizing = {mode: sizeMode};
      for (const key of ['px', 'min_px', 'max_px']) {
        const input = form.elements[axis + '_' + key];
        if (!input.disabled && input.value !== '') sizing[key] = input.valueAsNumber;
      }
      if (sizing.min_px > sizing.max_px) {
        const input = form.elements[axis + '_max_px'];
        tab('layout');
        input.setCustomValidity('حداکثر باید برابر یا بیشتر از حداقل باشد.');
        input.reportValidity();
        return false;
      }
      style[axis] = sizing;
    }
    const fields = { node_id: selection, breakpoint: mode, style };
    if (mode === 'base' && ['text', 'link', 'button', 'icon'].includes(node.type)) {
      fields.props = node.type === 'icon' ? { ...node.props, key: form.elements.icon.value } : { text: form.elements.text.value };
      if (node.type !== 'icon' && node.type !== 'text') {
        const value = form.elements.link.value;
        fields.props.link = { kind: value.startsWith('/') ? 'internal_path' : 'external_https', value };
      }
    }
    if (node.type === 'container') {
      const layout = mode === 'base' ? node.layout : node.overrides?.[mode]?.layout;
      if (form.elements.axis.value !== (layout?.axis || node.layout.axis)) fields.axis = form.elements.axis.value;
      const rowSizing = form.elements.row_sizing.value || null;
      if (!form.elements.row_sizing.disabled && rowSizing !== (layout?.row_sizing || null)) fields.row_sizing = rowSizing;
    }
    send('update', fields);
    return true;
  }

  function drawSizeHandles(node, regionId) {
    const id = selection;
    const element = attached.querySelector('[data-composition-node="' + CSS.escape(id) + '"]');
    if (!element || node.type === 'image') return;
    const breakpoint = viewport.value;
    const style = (breakpoint === 'base' ? node.style : node.overrides?.[breakpoint]?.style) || {};
    const rtl = attached.defaultView.getComputedStyle(element).direction === 'rtl';
    for (const axes of [['width'], ['height'], dimensions]) {
      const dimension = axes.length === 2 ? 'corner' : axes[0];
      const controls = axes.map(axis => {
        const horizontal = axis === 'width';
        const previous = style[axis] || node.style?.[axis] || {};
        return {
          axis, previous,
          property: horizontal ? 'inline-size' : 'block-size',
          measure: () => horizontal ? element.offsetWidth : element.offsetHeight,
          coordinate: event => horizontal ? event.clientX : event.clientY,
          sign: horizontal && rtl ? -1 : 1,
          keys: horizontal ? ['ArrowLeft', 'ArrowRight'] : ['ArrowUp', 'ArrowDown'],
          clamp: value => Math.max(previous.min_px || 1, Math.min(previous.max_px || 4096, value)),
        };
      });
      const change = updates => {
        const next = {...style};
        for (const [control, px] of updates) {
          next[control.axis] = {...control.previous, mode: 'fixed', px};
        }
        send('update', {node_id: id, breakpoint, style: next}, regionId);
      };
      const handle = attached.createElement('button');
      handle.type = 'button';
      handle.dataset.compositionSizeHandle = '';
      handle.dataset.dimension = dimension;
      handle.draggable = false;
      const label = {width: 'تغییر عرض عنصر', height: 'تغییر ارتفاع عنصر', corner: 'تغییر عرض و ارتفاع عنصر'}[dimension];
      handle.setAttribute('aria-label', label);
      handle.title = label;
      element.append(handle);
      handle.addEventListener('keydown', event => {
        const control = controls.find(item => item.keys.includes(event.key));
        if (!control) return;
        event.preventDefault();
        const step = (event.key === control.keys[1] ? 1 : -1) * control.sign * (event.shiftKey ? 10 : 1);
        const value = control.clamp(control.measure() + step);
        if (value !== control.measure()) change([[control, value]]);
      });
      handle.addEventListener('dragstart', event => event.preventDefault());
      handle.addEventListener('pointerdown', event => {
        if (busy || event.button !== 0 || !event.isPrimary) return;
        event.preventDefault();
        event.stopPropagation();
        const draggable = element.getAttribute('draggable');
        if (draggable === 'true') element.draggable = false;
        handle.focus({preventScroll: true});
        const gesture = controls.map(control => ({
          control, start: control.coordinate(event), initial: control.measure(),
          original: element.style.getPropertyValue(control.property),
          priority: element.style.getPropertyPriority(control.property),
        }));
        const indicator = attached.createElement('span');
        indicator.className = 'sfb-composition-resize-value';
        indicator.textContent = element.offsetWidth + ' × ' + element.offsetHeight;
        handle.append(indicator);
        handle.setPointerCapture(event.pointerId);
        const preview = drag => {
          for (const item of gesture) {
            const {control, initial, start} = item;
            item.value = control.clamp(initial + Math.round((control.coordinate(drag) - start) * control.sign));
            element.style.setProperty(control.property, item.value + 'px');
          }
          indicator.textContent = element.offsetWidth + ' × ' + element.offsetHeight;
        };
        const cancel = key => {
          if (key.key !== 'Escape') return;
          key.preventDefault();
          key.stopPropagation();
          finish(key);
          if (handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId);
        };
        const finish = end => {
          element.ownerDocument.removeEventListener('keydown', cancel, true);
          handle.removeEventListener('pointermove', preview);
          handle.removeEventListener('pointerup', finish);
          handle.removeEventListener('pointercancel', finish);
          handle.removeEventListener('lostpointercapture', finish);
          indicator.remove();
          const updates = gesture
            .filter(({control, initial, value}) => value !== undefined && control.measure() !== initial)
            .map(({control, value}) => [control, value]);
          for (const {control, original, priority} of gesture) {
            element.style.setProperty(control.property, original, priority);
          }
          if (draggable === 'true') element.draggable = true;
          if (end.type === 'pointerup' && updates.length && selection === id && viewport.value === breakpoint) {
            change(updates);
          }
        };
        element.ownerDocument.addEventListener('keydown', cancel, true);
        handle.addEventListener('pointermove', preview);
        handle.addEventListener('pointerup', finish);
        handle.addEventListener('pointercancel', finish);
        handle.addEventListener('lostpointercapture', finish);
      });
    }
  }

  function drawHandles() {
    if (!attached) return;
    attached.querySelectorAll('[data-composition-handle], [data-composition-size-handle]').forEach(el => el.remove());
    const { node, region, regionId } = selected();
    if (!node) return;
    drawSizeHandles(node, regionId);
    const regions = node.type === 'container' ? [selection] : node.type === 'cell' ? [parentOf(region, selection)?.[0]] : [];
    for (const id of regions) {
      if (!id) continue;
      const element = attached.querySelector('[data-composition-node="' + CSS.escape(id) + '"]');
      if (!element) continue;
      const container = region.nodes[id];
      const layout = container.overrides?.[viewport.value]?.layout || container.layout;
      const horizontal = layout.axis === 'inline';
      const rowSizing = attached.defaultView.getComputedStyle(element).getPropertyValue('--sfbc-row-sizing').trim();
      if (!horizontal && rowSizing === 'content') continue;
      const property = horizontal ? 'gridTemplateColumns' : 'gridTemplateRows';
      const rtl = attached.documentElement.dir === 'rtl';
      const tracks = layout.tracks;
      for (let index = 0; index < tracks.length - 1; index++) {
        const leading = tracks[index], trailing = tracks[index + 1];
        const child = element.querySelector('[data-composition-node="' + CSS.escape(leading.cell) + '"]');
        if (!child) continue;
        const handle = attached.createElement('button');
        handle.type = 'button';
        handle.dataset.compositionHandle = '';
        handle.dataset.axis = layout.axis;
        handle.setAttribute('aria-label', horizontal ? 'تغییر عرض ستون‌ها' : 'تغییر ارتفاع ردیف‌ها');
        handle.title = Math.round(leading.weight / 100) + '٪ / ' + Math.round(trailing.weight / 100) + '٪';
        const share = attached.createElement('span');
        share.className = 'sfb-composition-track-share';
        share.setAttribute('aria-hidden', 'true');
        share.textContent = Math.round(leading.weight / 100) + '% ↔ ' + Math.round(trailing.weight / 100) + '%';
        handle.append(share);
        child.append(handle);
        const sum = leading.weight + trailing.weight;
        const clamp = weight => Math.max(1, Math.min(sum - 1, weight));
        const percentage = weight => Math.round(weight / 100) * 100;
        const change = weight => send('resize', {
          container_id: id, leading_cell: leading.cell, trailing_cell: trailing.cell,
          leading_weight: clamp(weight), breakpoint: viewport.value,
        });
        handle.addEventListener('keydown', event => {
          if (!(horizontal ? ['ArrowLeft', 'ArrowRight'] : ['ArrowUp', 'ArrowDown']).includes(event.key)) return;
          event.preventDefault();
          change(percentage(leading.weight) + (event.key === (horizontal ? (rtl ? 'ArrowLeft' : 'ArrowRight') : 'ArrowDown') ? 100 : -100));
        });
        handle.addEventListener('pointerdown', event => {
          if (busy || event.button !== 0) return;
          event.stopPropagation();
          const coordinate = pointer => horizontal ? pointer.clientX : pointer.clientY;
          const start = coordinate(event);
          const style = element.style[property];
          const dimension = horizontal ? element.clientWidth : element.clientHeight;
          const gap = attached.defaultView.getComputedStyle(element)[horizontal ? 'columnGap' : 'rowGap'];
          const width = Math.max(1, dimension - (parseFloat(gap) || 0) * (tracks.length - 1));
          const indicator = attached.createElement('span');
          indicator.className = 'sfb-composition-resize-value';
          handle.append(indicator);
          let weight = leading.weight;
          handle.setPointerCapture(event.pointerId);
          const preview = drag => {
            const raw = leading.weight + Math.round((coordinate(drag) - start) * 10000 / width * (horizontal && rtl ? -1 : 1));
            const whole = percentage(raw);
            weight = clamp(Math.abs(whole - raw) <= Math.max(20, 10000 / width) ? whole : raw);
            const weights = tracks.map((track, n) => n === index ? weight : n === index + 1 ? sum - weight : track.weight);
            indicator.textContent = weights.map(item => (item / 100).toFixed(1) + '٪').join(' / ');
            element.style[property] = weights.map(item => 'minmax(0,' + item + 'fr)').join(' ');
          };
          const finish = end => {
            handle.removeEventListener('pointermove', preview);
            handle.removeEventListener('pointerup', finish);
            handle.removeEventListener('pointercancel', finish);
            handle.removeEventListener('lostpointercapture', finish);
            indicator.remove();
            element.style[property] = style;
            if (end.type === 'pointerup' && weight !== leading.weight) change(weight);
          };
          handle.addEventListener('pointermove', preview);
          handle.addEventListener('pointerup', finish);
          handle.addEventListener('pointercancel', finish);
          handle.addEventListener('lostpointercapture', finish);
        });
      }
    }
  }

  function indicateDrop(target) {
    if (dropTarget === target) return;
    dropTarget?.removeAttribute('data-composition-drop');
    dropTarget = target;
    dropTarget?.setAttribute('data-composition-drop', '');
  }

  function attach() {
    const frame = document.getElementById('r4PreviewFrame');
    const doc = frame?.contentDocument;
    if (!doc || doc === attached) return;
    attached = doc;
    doc.defaultView.addEventListener('click', event => {
      if (doc.documentElement.dataset.sfbBuilderMode === 'preview') return;
      if (event.target.closest('[data-composition-handle], [data-composition-size-handle]')) return;
      const element = event.target.closest('[data-composition-node]');
      if (!element) {
        if (selection) setSelection(null);
        return;
      }
      const id = element.dataset.compositionNode;
      if (event.target.closest('[data-composition-cell-add]')) {
        setSelection(id);
        openLibrary(true);
      } else {
        setSelection(id);
      }
      event.preventDefault();
      event.stopPropagation();
    }, true);
    function destination(event) {
      const cell = event.target.closest('.sfb-composition-cell[data-composition-node]');
      if (!cell || !moving) return cell;
      const region = Object.values(tree).find(item => item.nodes[moving]);
      const origin = doc.querySelector('[data-composition-node="' + CSS.escape(moving) + '"]');
      return region?.nodes[cell.dataset.compositionNode] && !origin?.contains(cell) ? cell : null;
    }
    doc.addEventListener('dragstart', event => {
      const element = event.target.closest('[data-composition-movable]');
      if (!element || busy) return;
      moving = element.dataset.compositionNode;
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', moving);
    });
    doc.addEventListener('dragend', () => { moving = null; indicateDrop(null); });
    doc.addEventListener('dragover', event => {
      const cell = destination(event);
      if (dragged === 'container' || ((dragged || moving) && cell)) event.preventDefault();
      indicateDrop(dragged || moving ? cell : null);
    });
    doc.addEventListener('drop', event => {
      const cell = destination(event);
      indicateDrop(null);
      if (moving && cell) {
        event.preventDefault();
        const id = moving;
        moving = null;
        setSelection(id);
        const target = cell.dataset.compositionNode;
        const {region} = selected();
        const [from, parent] = parentOf(region, id);
        if (from !== target || parent.children.at(-1) !== id) {
          send('move', {node_id: id, parent_cell_id: target});
        }
      } else if (dragged && (cell || dragged === 'container')) {
        event.preventDefault();
        setSelection(cell?.dataset.compositionNode || null);
        insert(dragged);
        dragged = null;
      }
    });
    doc.addEventListener('keydown', event => {
      if (event.key === 'Escape' && selection) setSelection(null);
    });
  }

  function openLibrary(open) {
    if (open) R4.composer.closePanel();
    tools.hidden = !open;
    launch.setAttribute('aria-expanded', String(open));
    if (open && !draftId) {
      for (const button of tools.querySelectorAll('[data-composition-element]')) button.disabled = true;
      feedback('loading', 'در حال خواندن ترکیب…');
      load();
    }
  }

  shell.addEventListener('r4:layers-opened', () => openLibrary(false));
  shell.addEventListener('r4:sections-opened', () => openLibrary(false));
  launch.addEventListener('click', () => openLibrary(tools.hidden));
  tools.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.compositionElement) insert(button.dataset.compositionElement);
    if (button.dataset.compositionAction === 'library-close') {
      openLibrary(false);
      launch.focus();
    }
  });
  layoutDialog.addEventListener('click', event => {
    if (event.target.closest('[data-composition-layout-close]')) layoutDialog.close();
  });
  shell.addEventListener('click', event => {
    const split = event.target.closest('[data-composition-split]');
    if (split) {
      layoutDialog.close();
      const [axis, count] = split.dataset.compositionSplit.split(':');
      const {node, region} = selected();
      if (node?.type === 'container') send('layout', {container_id: selection, axis, count: Number(count)});
      else {
        const cell = cellFor(selection, region);
        if (cell) send('split', {cell_id: cell, axis, count: Number(count)});
      }
      return;
    }
    const action = event.target.closest('[data-composition-action]')?.dataset.compositionAction;
    const {node, region} = selected();
    if (!action || !node) return;
    if (action === 'layout') {
      layoutDialog.querySelector('[data-composition-layout-options]').replaceChildren(layoutMenu(node));
      layoutDialog.showModal();
    }
    else if (action === 'close') setSelection(null);
    else if (action === 'parent') setSelection(parentOf(region, selection)?.[0]);
    else if (action === 'edit') edit();
    else if (action === 'place') send('place', {placement: 'before_header'});
    else if (action === 'add-cell') {
      layoutDialog.close();
      send('add_cell', {container_id: selection});
    }
    else if (action === 'duplicate') send('duplicate', {node_id: selection});
    else if (action === 'remove' && confirm('این عنصر حذف شود؟')) {
      send(selection === region.root ? 'remove_region' : 'remove', {node_id: selection, confirm_subtree: true});
    } else if (['up', 'down', 'left', 'right'].includes(action)) {
      const target = moveTarget(action);
      if (target) send('move', target);
    }
  });
  tools.addEventListener('dragstart', event => {
    dragged = event.target.closest('[data-composition-element]')?.dataset.compositionElement;
    if (dragged) event.dataTransfer.setData('text/plain', dragged);
  });
  tools.addEventListener('dragend', () => { dragged = null; indicateDrop(null); });
  dialog.addEventListener('click', event => {
    if (event.target.dataset.compositionTab) tab(event.target.dataset.compositionTab);
  });
  dialog.addEventListener('keydown', event => {
    if (!event.target.matches('[data-composition-tab]')) return;
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const tabs = Array.from(dialog.querySelectorAll('[data-composition-tab]:not([hidden])'));
    const direction = getComputedStyle(dialog).direction;
    const step = event.key === (direction === 'rtl' ? 'ArrowLeft' : 'ArrowRight') ? 1 : -1;
    const index = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 :
      (tabs.indexOf(event.target) + step + tabs.length) % tabs.length;
    event.preventDefault();
    tab(tabs[index].dataset.compositionTab);
    tabs[index].focus();
  });
  form.addEventListener('invalid', event => {
    const panel = event.target.closest('[data-composition-panel]');
    if (panel?.hidden) tab(panel.dataset.compositionPanel);
  }, true);
  form.addEventListener('submit', event => {
    if (event.submitter?.value === 'save' && !save()) event.preventDefault();
  });
  shell.addEventListener('r4:history', () => { if (draftId) load(); });
  shell.addEventListener('r4:structure-refreshed', () => { if (draftId && !busy) load(); });
  shell.addEventListener('load', event => {
    if (event.target.id === 'r4PreviewFrame') attach();
  }, true);
  new MutationObserver(() => attach()).observe(document.querySelector('.preview-viewport'), {childList: true});
  shell.addEventListener('r4:device', () => requestAnimationFrame(() => setSelection(selection)));
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented && !dialog.open && !layoutDialog.open && selection) setSelection(null);
  });
  attach();
  launch.disabled = false;
  load();
})();
