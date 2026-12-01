(function () {
  'use strict';
  const launch = document.querySelector('[data-composition-open]');
  const tools = document.querySelector('[data-composition-tools]');
  const dialog = document.querySelector('[data-composition-dialog]');
  const R4 = window.RastiSiR4;
  if (!launch || !tools || !dialog || !R4) return;

  const picker = tools.querySelector('[data-composition-selection]');
  const viewport = tools.querySelector('[data-composition-viewport]');
  const status = tools.querySelector('[data-composition-status]');
  const form = dialog.querySelector('form');
  const create = tools.querySelector('[data-composition-action="create"]');
  let tree = {}, draftId, selection, attached, dragged, busy = false;

  function selected() {
    for (const [regionId, region] of Object.entries(tree)) {
      if (region.nodes[selection]) return { regionId, region, node: region.nodes[selection] };
    }
    return {};
  }

  function parentOf(region, id) {
    return Object.entries(region.nodes).find(([, node]) => node.children && node.children.includes(id));
  }

  function setSelection(id) {
    selection = id;
    picker.value = id || '';
    const doc = attached;
    if (!doc) return;
    doc.querySelectorAll('[data-composition-selected]').forEach(node => node.removeAttribute('data-composition-selected'));
    const node = doc.querySelector('[data-composition-node="' + CSS.escape(id || '') + '"]');
    if (node) node.setAttribute('data-composition-selected', '');
    drawHandles();
  }

  async function load() {
    try {
      const url = new URL(tools.dataset.treeUrl, location.href);
      url.searchParams.set('page', document.querySelector('[data-r4-page-type]').dataset.r4PageType);
      const response = await fetch(url, { cache: 'no-store', credentials: 'same-origin' });
      if (!response.ok) throw new Error();
      const data = await response.json();
      tree = (data.composition || {}).regions || {};
      draftId = data.draft_id;
      create.disabled = !draftId;
      picker.replaceChildren(new Option('انتخاب عنصر', ''));
      for (const region of Object.values(tree)) {
        const labels = { container: 'کانتینر', cell: 'خانه', text: 'متن', link: 'پیوند', button: 'دکمه', icon: 'آیکون', image: 'تصویر' };
        function add(id, depth) {
          const node = region.nodes[id];
          picker.add(new Option('  '.repeat(depth) + labels[node.type] + ((node.props || {}).text ? ' · ' + node.props.text : ''), id));
          (node.children || []).forEach(child => add(child, depth + 1));
        }
        add(region.root, 0);
      }
      if (!selected().node) selection = Object.values(tree)[0]?.root;
      attach();
      setSelection(selection);
    } catch (error) {
      draftId = undefined;
      create.disabled = true;
      status.textContent = 'خواندن ترکیب امکان‌پذیر نبود. پنل را دوباره باز کنید.';
    }
  }

  async function send(command, fields, regionId = selected().regionId) {
    if (busy || !draftId) return;
    busy = true;
    tools.setAttribute('aria-busy', 'true');
    status.textContent = 'در حال ذخیره…';
    try {
      const result = await R4.enqueueMutation({
        type: 'composition.' + command,
        draft_id: draftId,
        operation_id: crypto.randomUUID(),
        region_id: regionId,
        ...fields,
      });
      if (result && result.ok) {
        await R4.reloadPreview();
        await load();
      }
      status.textContent = result && result.ok ? 'ذخیره شد.' : 'تغییر ذخیره نشد. وضعیت پیش‌نویس را بررسی کنید.';
    } catch (error) {
      status.textContent = 'ذخیرهٔ تغییر امکان‌پذیر نبود.';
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
    const { region, regionId } = selected();
    const cell = cellFor(target, region);
    if (!cell) return;
    const defaults = {
      text: { text: 'متن جدید' },
      icon: { key: 'RS-0102' },
      button: { text: 'دکمه', link: { kind: 'internal_path', value: '/' } },
      link: { text: 'پیوند', link: { kind: 'internal_path', value: '/' } },
    };
    if (defaults[kind]) send('insert', { parent_cell_id: cell, element_type: kind, props: defaults[kind] }, regionId);
  }

  function move(direction) {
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
        send('move', { node_id: selection, parent_cell_id: cell, before_id: anchor || null });
        return;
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
    if (target) send('move', { node_id: selection, parent_cell_id: target });
  }

  function tab(name) {
    dialog.querySelectorAll('[data-composition-tab]').forEach(el => {
      const active = name === el.dataset.compositionTab;
      el.setAttribute('aria-selected', String(active));
      el.tabIndex = active ? 0 : -1;
    });
    dialog.querySelectorAll('[data-composition-panel]').forEach(el => { el.hidden = name !== el.dataset.compositionPanel; });
  }

  function edit() {
    const { node } = selected();
    if (!node) return;
    form.reset();
    const mode = viewport.value;
    const props = node.props || {};
    const style = mode === 'base' ? node.style || {} : node.overrides?.[mode]?.style || {};
    const types = {
      text: mode === 'base' && ['text', 'link', 'button'].includes(node.type),
      link: mode === 'base' && ['link', 'button'].includes(node.type),
      icon: mode === 'base' && node.type === 'icon',
      axis: node.type === 'container',
    };
    form.querySelectorAll('[data-composition-field]').forEach(el => { el.hidden = !types[el.dataset.compositionField]; });
    form.elements.text.value = props.text || '';
    form.elements.link.value = props.link?.value || '';
    form.elements.icon.value = props.key || '';
    form.elements.axis.value = node.overrides?.[mode]?.layout?.axis || node.layout?.axis || 'inline';
    for (const key of ['foreground', 'background', 'font_size_px', 'font_weight', 'gap_px']) {
      form.elements[key].value = style[key] ?? '';
    }
    tab('content');
    dialog.showModal();
  }

  function save() {
    const { node } = selected();
    if (!node) return;
    const mode = viewport.value;
    const style = { ...(mode === 'base' ? node.style : node.overrides?.[mode]?.style) };
    for (const key of ['foreground', 'background', 'font_size_px', 'font_weight', 'gap_px']) {
      const input = form.elements[key];
      if (!input.value) delete style[key];
      else style[key] = input.type === 'number' ? input.valueAsNumber : input.value;
    }
    const fields = { node_id: selection, breakpoint: mode, style };
    if (mode === 'base' && ['text', 'link', 'button', 'icon'].includes(node.type)) {
      fields.props = node.type === 'icon' ? { ...node.props, key: form.elements.icon.value } : { text: form.elements.text.value };
      if (node.type !== 'icon' && node.type !== 'text') {
        const value = form.elements.link.value;
        fields.props.link = { kind: value.startsWith('/') ? 'internal_path' : 'external_https', value };
      }
    }
    if (node.type === 'container') fields.axis = form.elements.axis.value;
    send('update', fields);
  }

  function drawHandles() {
    if (!attached) return;
    attached.querySelectorAll('[data-composition-handle]').forEach(el => el.remove());
    const { node, region } = selected();
    if (tools.hidden || !node) return;
    const regions = node.type === 'container' ? [selection] : node.type === 'cell' ? [parentOf(region, selection)?.[0]] : [];
    for (const id of regions) {
      if (!id) continue;
      const element = attached.querySelector('[data-composition-node="' + CSS.escape(id) + '"]');
      if (!element) continue;
      const container = region.nodes[id];
      const layout = container.overrides?.[viewport.value]?.layout || container.layout;
      if (layout.axis !== 'inline') continue;
      const rtl = attached.documentElement.dir === 'rtl';
      const tracks = layout.tracks;
      for (let index = 0; index < tracks.length - 1; index++) {
        const leading = tracks[index], trailing = tracks[index + 1];
        const child = element.querySelector('[data-composition-node="' + CSS.escape(leading.cell) + '"]');
        if (!child) continue;
        const handle = attached.createElement('button');
        handle.type = 'button';
        handle.dataset.compositionHandle = '';
        handle.setAttribute('aria-label', 'تغییر عرض ستون‌ها');
        child.append(handle);
        const sum = leading.weight + trailing.weight;
        const clamp = weight => Math.max(1, Math.min(sum - 1, weight));
        const percentage = weight => Math.round(weight / 100) * 100;
        const change = weight => send('resize', {
          container_id: id, leading_cell: leading.cell, trailing_cell: trailing.cell,
          leading_weight: clamp(weight), breakpoint: viewport.value,
        });
        handle.addEventListener('keydown', event => {
          if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
          event.preventDefault();
          change(percentage(leading.weight) + (event.key === (rtl ? 'ArrowLeft' : 'ArrowRight') ? 100 : -100));
        });
        handle.addEventListener('pointerdown', event => {
          if (busy || event.button !== 0) return;
          event.stopPropagation();
          const start = event.clientX;
          const style = element.style.gridTemplateColumns;
          const width = Math.max(1, element.clientWidth - (parseFloat(attached.defaultView.getComputedStyle(element).columnGap) || 0) * (tracks.length - 1));
          let weight = leading.weight;
          handle.setPointerCapture(event.pointerId);
          const preview = drag => {
            const raw = leading.weight + Math.round((drag.clientX - start) * 10000 / width * (rtl ? -1 : 1));
            const whole = percentage(raw);
            weight = clamp(Math.abs(whole - raw) <= Math.max(20, 10000 / width) ? whole : raw);
            element.style.gridTemplateColumns = tracks.map((track, n) =>
              'minmax(0,' + (n === index ? weight : n === index + 1 ? sum - weight : track.weight) + 'fr)'
            ).join(' ');
          };
          const finish = end => {
            handle.removeEventListener('pointermove', preview);
            handle.removeEventListener('pointerup', finish);
            handle.removeEventListener('pointercancel', finish);
            handle.removeEventListener('lostpointercapture', finish);
            element.style.gridTemplateColumns = style;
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

  function attach() {
    const frame = document.getElementById('r4PreviewFrame');
    const doc = frame?.contentDocument;
    if (!doc || doc === attached) return;
    attached = doc;
    doc.addEventListener('click', event => {
      if (tools.hidden || event.target.closest('[data-composition-handle]')) return;
      const node = event.target.closest('[data-composition-node]');
      if (node) {
        setSelection(node.dataset.compositionNode);
        event.preventDefault();
      }
    });
    doc.addEventListener('dragover', event => {
      if (dragged && event.target.closest('.sfb-composition-cell')) event.preventDefault();
    });
    doc.addEventListener('drop', event => {
      const cell = event.target.closest('.sfb-composition-cell[data-composition-node]');
      if (!cell || !dragged) return;
      event.preventDefault();
      setSelection(cell.dataset.compositionNode);
      insert(dragged);
      dragged = null;
    });
    setSelection(selection);
  }

  function setOpen(open) {
    tools.hidden = !open;
    launch.setAttribute('aria-expanded', String(open));
    if (open) {
      status.textContent = 'در حال خواندن ترکیب…';
      load();
    } else {
      setSelection(null);
      launch.focus();
    }
  }

  launch.addEventListener('click', () => setOpen(tools.hidden));
  picker.addEventListener('change', () => setSelection(picker.value));
  viewport.addEventListener('change', () => {
    const device = viewport.value === 'base' ? 'desktop' : viewport.value;
    document.querySelector('[data-rastisi-preview-device="' + device + '"]')?.click();
    drawHandles();
  });
  tools.querySelector('[data-composition-split]').addEventListener('change', event => {
    const [axis, count] = event.target.value.split('-');
    const { region } = selected();
    const id = cellFor(selection, region);
    if (id && count) send('split', { cell_id: id, axis, count: Number(count) });
    event.target.value = '';
  });
  tools.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.compositionElement) insert(button.dataset.compositionElement);
    if (button.dataset.compositionMove) move(button.dataset.compositionMove);
    switch (button.dataset.compositionAction) {
      case 'close': setOpen(false); break;
      case 'create': send('create', {}); break;
      case 'place': if (selected().region) send('place', { placement: 'before_header' }); break;
      case 'edit': edit(); break;
      case 'remove':
        if (selection && selected().node.type !== 'cell' && confirm('این عنصر حذف شود؟')) {
          const command = selection === selected().region.root ? 'remove_region' : 'remove';
          send(command, { node_id: selection, confirm_subtree: true });
        }
        break;
    }
  });
  tools.addEventListener('dragstart', event => {
    dragged = event.target.dataset.compositionElement;
    if (dragged) event.dataTransfer.setData('text/plain', dragged);
  });
  tools.addEventListener('dragend', () => { dragged = null; });
  dialog.addEventListener('click', event => {
    if (event.target.dataset.compositionTab) tab(event.target.dataset.compositionTab);
  });
  form.addEventListener('submit', event => {
    if (event.submitter?.value === 'save') save();
  });
  const shell = document.querySelector('[data-r4-shell]');
  shell.addEventListener('r4:history', () => { if (!tools.hidden) load(); });
  shell.addEventListener('r4:structure-refreshed', () => { if (!tools.hidden && !busy) load(); });
  shell.addEventListener('load', event => { if (event.target.id === 'r4PreviewFrame' && !tools.hidden) attach(); }, true);
  new MutationObserver(() => { if (!tools.hidden) attach(); }).observe(
    document.querySelector('.preview-viewport'), { childList: true }
  );
  launch.disabled = false;
})();
