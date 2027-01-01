/* Approved V4 presentation. The server owns documents, rendering and history. */
(() => {
  'use strict';
  const data = JSON.parse(document.getElementById('r4-v4-data').textContent);
  const isPlatformMaster = Boolean(data.platform_master);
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
  let selectedRegisteredSection = null;
  let busy = false;
  let activeDrag = null;
  let dragDestination;
  let applyDrop;
  let invalidDropReason = '';
  let highlighted = null;
  let highlightedCell = null;
  let selectedElement = null;
  let canvasDocument = null;
  let pendingLayer = null;
  const selectedNodes = new Map();
  const collapsedLayers = new Set();
  const savedWorkspace = window.history.state?.v4Workspace;

  function workspacePosition() {
    const viewport = el('canvasViewport');
    return {node: selection?.id, section: selectedSection, registeredSection: selectedRegisteredSection,
      top: viewport.scrollTop, left: viewport.scrollLeft};
  }

  function restoreCanvasPosition(doc, position) {
    let identity = position.node;
    if (position.clearedPlacement) {
      identity = Object.values(data.regions).find(region => region.placement === position.clearedPlacement)?.root;
    }
    if (position.groupedMember) {
      const member = nodeFor(position.groupedMember);
      const group = member?.parent && nodeFor(member.parent[0])?.parent;
      if (group?.[1].structure === 'group') identity = group[0];
    }
    const target = identity
      ? doc.querySelector('[data-composition-node="' + CSS.escape(identity) + '"]')
      : position.registeredSection
        ? doc.querySelector('[data-master-section="' + CSS.escape(position.registeredSection) + '"]')
        : position.section && doc.querySelector('[data-section-id="' + position.section + '"]');
    const shouldOpenInspector = Boolean(
      position.openSectionInspector &&
      target &&
      Number(position.openSectionInspector) === Number(position.section)
    );
    if (shouldOpenInspector) {
      try { target.scrollIntoView({block: 'center', behavior: 'instant'}); } catch {}
    } else {
      el('canvasViewport').scrollTo(position.left, position.top);
    }
    select(target && target.getClientRects().length ? target : null);
    if (shouldOpenInspector && selectedSection) {
      if (window.history.state?.v4Workspace?.openSectionInspector) {
        const cleaned = {...window.history.state.v4Workspace};
        delete cleaned.openSectionInspector;
        window.history.replaceState({...window.history.state, v4Workspace: cleaned}, '', location.href);
      }
      editSection(selectedSection);
    }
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
    highlightedCell?.removeAttribute('data-v42-drop-cell');
    highlightedCell = null;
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
      if (event.button !== 0 || !event.isPrimary || activeDrag || busy || event.target.isContentEditable ||
          event.target.closest?.('[data-v4-container-select], [data-v42-cell-select], [data-composition-cell-add], [data-v4-track-handle], [data-composition-handle]')) return;
      event.stopPropagation();
      const owner = source.ownerDocument;
      const gesture = new AbortController();
      const options = {signal: gesture.signal};
      const start = [event.clientX, event.clientY];
      const bounds = source.getBoundingClientRect();
      const grab = drag.id && owner !== document ? [event.clientX - bounds.left, event.clientY - bounds.top] : [0, 0];
      let ghost;
      let target;
      let started = false;
      let cancelled = false;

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
          try { source.setPointerCapture(event.pointerId); } catch {}
          activeDrag = drag;
          ghost = document.createElement('span');
          ghost.className = 'layer-item selected rs-drag-ghost';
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
        invalidDropReason = '';
        const topEl = document.elementsFromPoint(x, y).find(item => !item.closest?.('#selectionHud, #selectionToolbar, .rs-drag-ghost'));
        if (topEl !== frame) {
          invalidDropReason = 'خارج از بوم رها شد؛ تغییری ذخیره نشد.';
          status.textContent = 'خارج از محدودهٔ بوم؛ روی یک خانهٔ قابل ویرایش بکشید.';
          return;
        }
        const localX = (x - rect.x) / scaleX;
        const localY = (y - rect.y) / scaleY;
        const doc = canvasDocument;
        const hit = doc?.elementsFromPoint(localX, localY).find(element =>
          !drag.id || !element.closest('[data-composition-node="' + CSS.escape(String(drag.id)) + '"]'));
        target = hit && dragDestination?.(hit, localY, localX);
        if (target?.kind === 'cell' && target.entry.parent) {
          const container = target.entry.parent[1];
          const mode = breakpoint();
          if ((container.overrides?.[mode]?.layout || container.layout)?.axis === 'free') {
            const cell = doc.querySelector('[data-composition-node="' + CSS.escape(target.entry.id) + '"]');
            const area = cell.getBoundingClientRect();
            const offset = value => Math.max(0, Math.min(4096, Math.round(value)));
            target.position = {breakpoint: mode, coordinates: {
              x_px: offset(localX - area.left - cell.clientLeft - grab[0]),
              y_px: offset(localY - area.top - cell.clientTop - grab[1]),
            }};
            target.anchor = nodeFor(drag.id)?.parent?.[0] === target.entry.id ? drag.id : undefined;
            target.hint = 'inside';
            target.element = cell;
          }
        }
        if (target) {
          highlighted = target.element;
          highlighted.classList.add('rs-drop-' + target.hint);
          if (target.kind === 'cell') {
            highlightedCell = doc.querySelector('[data-composition-node="' + CSS.escape(target.entry.id) + '"]');
            highlightedCell?.setAttribute('data-v42-drop-cell', '');
            status.textContent = 'مقصد رها کردن: ' + selectionPath(target.entry);
          } else if (target.label) {
            status.textContent = 'مقصد رها کردن: ' + target.label;
          }
        } else {
          status.textContent = invalidDropReason || 'این محل مقصد معتبر نیست؛ یک خانهٔ قابل ویرایش را انتخاب کنید.';
        }
      }

      const listenerTarget = owner.defaultView || source;
      listenerTarget.addEventListener('pointermove', updatePointer, options);
      listenerTarget.addEventListener('pointerup', up => {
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
          else if (!cancelled && !target) status.textContent = invalidDropReason || 'مقصد رها کردن معتبر نبود؛ تغییری ذخیره نشد.';
        }
        finish();
      }, options);
      source.addEventListener('lostpointercapture', finish, options);
      listenerTarget.addEventListener('pointercancel', finish, options);
      for (const doc of new Set([document, owner])) {
        doc.addEventListener('keydown', key => {
          if (key.key === 'Escape' && started) {
            key.preventDefault();
            cancelled = true;
            ghost?.remove();
            endDrag();
            status.textContent = 'کشیدن لغو شد؛ تغییری ذخیره نشد.';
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

  async function refreshCanvas(position) {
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
        ...position,
        resolve: () => { clearTimeout(timeout); resolve(); },
      };
      canvasDocument = null;
      loadCanvas();
    });
  }

  function setWorkspaceInert(inert) {
    el('app').inert = inert;
    toolbar.inert = inert;
  }

  async function write(key, fields, endpoint = data.urls[key], {refreshSection = false, keepEditorOpen = false} = {}) {
    if (busy) return false;
    busy = true;
    let reloading = false;
    setWorkspaceInert(true);
    document.querySelectorAll('[data-v4-write-error]').forEach(alert => alert.remove());
    status.textContent = 'در حال ذخیره…';
    try {
      let payload = {base_revision: (key === 'template' && data.master ? data.customer_revision : data.revision), ...fields};
      if (data.master && key !== 'template') {
        const action = {mutate: 'edit', history: fields.command, publish: 'publish', restore: 'restore', metadata: 'metadata'}[key];
        if (!action) throw new Error('Unsupported Master action');
        endpoint = data.urls.template_editor;
        payload = {...fields, id: data.draft, revision: data.revision, action};
      }
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': data.csrf},
        body: JSON.stringify(payload),
      });
      const result = await response.json();
      if (!response.ok || !result.ok) {
        const messages = {
          stale_revision: 'پیش‌نویس تغییر کرده است. صفحه را تازه کنید.',
          locked_layer: 'ابتدا قفل لایه را باز کنید.',
          composition_unplaced: 'محل قرارگیری ترکیب را از منوی چیدمان انتخاب کنید.',
          invalid_page_path: 'مسیر صفحه باید با / شروع شود و فقط حروف لاتین، عدد، خط فاصله و زیرخط داشته باشد.',
          page_path_in_use: 'این مسیر قبلاً استفاده شده است.',
          reserved_storefront_path: 'این مسیر برای فروشگاه یا پنل مدیریت رزرو شده است.',
          page_referenced: 'ابتدا پیوندهای این صفحه را از طراحی و کتابخانه‌ها حذف کنید.',
          design_conflict: 'صفحه یا ترکیبی با همین شناسه در پیش‌نویس وجود دارد.',
          template_product_mapping_required: 'برای هر جایگاه قالب، محصولی از همین فروشگاه انتخاب کنید.',
          unknown_product: 'محصول انتخاب‌شده در فهرست محصولات فروشگاه در دسترس نیست.',
          unavailable_template_media: 'یکی از تصاویر قالب در دسترس نیست.',
          confirmation_required: 'جایگزینی پیش‌نویس را تأیید کنید.',
          commercial_home_conflict: 'قالب دارای دو طراحی ناسازگار برای صفحهٔ اصلی است.',
        };
        const issue = result.code || result.error;
        const message = messages[issue] || result.message || (result.path ? issue : 'تغییر ذخیره نشد. مقدارهای واردشده را بررسی کنید.');
        reportWriteError([result.path, message].filter(Boolean).join(' · '));
        return false;
      }
      const installed = key === 'template' && fields.install_and_publish === true;
      const saved = key === 'publish' || installed ? 'نسخهٔ فروشگاه منتشر شد.' : 'تغییرات ذخیره شد.';
      const mutation = fields.mutation;
      const trackChange = [
        'composition.layout', 'composition.split', 'composition.resize',
        'composition.add_cell', 'composition.equalize_tracks', 'composition.remove_cell', 'composition.batch',
      ].includes(mutation?.type);
      const position = workspacePosition();
      if (mutation?.type === 'composition.remove_cell' && position.node === mutation.cell_id) {
        position.node = mutation.container_id;
      }
      if (mutation?.type === 'composition.group') {
        position.groupedMember = mutation.node_ids[0];
      } else if (mutation?.type === 'composition.ungroup') {
        const container = nodeFor(mutation.node_id);
        position.node = container.node.children.flatMap(cell => nodeFor(cell).node.children)[0] || container.parent[0];
      }
      const grouping = ['composition.group', 'composition.ungroup'].includes(mutation?.type);
      if (key === 'mutate' && (mutation?.type === 'composition.update' || refreshSection || trackChange || grouping)) {
        data.revision = result.new_revision;
        try {
          await refreshCanvas(position);
          if (refreshSection || trackChange) {
            closeModal();
            if (['composition.batch', 'section.update_settings', 'registered_section.update_settings', 'section.resize', 'registered_section.resize'].includes(mutation?.type) && el('elementEditor')?.classList.contains('open')) el('closeElementEditor').click();
          } else if (keepEditorOpen) {
            if (el('elementEditor')?.classList.contains('open')) {
              const prevTab = el('elementEditor').querySelector('[role="tab"][aria-selected="true"]')?.textContent;
              editSelection();
              if (prevTab) [...el('elementEditor').querySelectorAll('[role="tab"]')].find(t => t.textContent === prevTab)?.click();
            }
          } else el('closeElementEditor').click();
          status.textContent = saved;
          return true;
        } catch {
          // The write already succeeded. Recover from the canonical route
          // instead of asking the user to retry an accepted mutation.
        }
      }
      if (fields.mutation?.type === 'composition.clear_shared_region') {
        position.clearedPlacement = fields.mutation.placement;
      }
      if (
        key === 'mutate' &&
        (fields.mutation?.type === 'section.add' || fields.mutation?.type === 'cell.add_section') &&
        Number.isSafeInteger(result.created_section_id) &&
        result.created_section_id > 0
      ) {
        position.node = null;
        position.registeredSection = null;
        position.section = result.created_section_id;
        position.openSectionInspector = result.created_section_id;
      }
      const pageMutation = fields.mutation;
      const nextPage = {
        'composition.page_create': pageMutation?.path,
        'composition.page_update': pageMutation?.new_path,
        'composition.page_remove': 'home',
      }[pageMutation?.type];
      const nextUrl = nextPage ? studioPageUrl(nextPage) : location.href;
      window.history.replaceState({
        ...window.history.state,
        v4Saved: saved,
        v4Installed: installed,
        v4Workspace: {
          ...position, rail, zoom, collapsed: [...collapsedLayers],
          panelTop: panel.scrollTop, panelClosed: el('leftPanel').classList.contains('collapsed'),
        },
      }, '', nextUrl);
      reloading = true;
      if (key === 'template' && data.master) {
        location.assign(new URL(location.pathname, location.origin));
        return true;
      }
      location.reload();
      return true;
    } catch {
      reloading = false;
      reportWriteError('نتیجهٔ درخواست مشخص نیست. پیش‌نویس را دوباره بررسی کنید.');
      return false;
    } finally {
      busy = false;
      if (!reloading) setWorkspaceInert(false);
    }
  }

  const mutate = (mutation, options) => write('mutate', {mutation}, undefined, options);
  const history = command => write('history', {command, draft_id: data.draft});
  const composition = (command, fields = {}, region = selection?.region, options = {}) => mutate({
    type: 'composition.' + command,
    draft_id: data.draft,
    operation_id: crypto.randomUUID(),
    region_id: region,
    ...fields,
  }, options);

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

  const productElements = {
    product_image: ['تصویر محصول', {object_fit: 'cover'}],
    product_title: ['عنوان محصول', {}],
    product_price: ['قیمت محصول', {}],
    product_old_price: ['قیمت قبلی محصول', {}],
    product_discount: ['تخفیف محصول', {}],
    product_stock: ['موجودی محصول', {}],
    product_variants: ['تنوع محصول', {}],
    add_to_cart: ['افزودن به سبد خرید', {text: 'افزودن به سبد خرید'}],
    wishlist: ['علاقه‌مندی', {}],
  };

  function productPicker(parent, label, selected, emptyLabel = 'ارث‌بری از والد') {
    const choices = data.products.map(product => [String(product.id), product.name]);
    if (selected && !choices.some(([key]) => key === String(selected))) {
      choices.unshift([String(selected), 'محصول فعلی']);
    }
    return field(parent, label, selected ?? '', {choices: [['', emptyLabel], ...choices]});
  }

  const elements = {
    ...productElements,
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
    cart_items: ['فهرست اقلام سبد خرید', {}],
    cart_coupon: ['کد تخفیف سبد خرید', {}],
    cart_summary: ['خلاصه مبالغ سبد خرید', {}],
    cart_actions: ['دکمه‌های ادامه و تسویه سبد', {}],
    cart_empty_state: ['وضعیت خالی سبد خرید', {}],
    checkout_customer: ['اطلاعات گیرنده و نشانی', {}],
    checkout_shipping: ['انتخاب روش ارسال', {}],
    checkout_payment: ['انتخاب روش پرداخت', {}],
    checkout_coupon: ['کد تخفیف تسویه حساب', {}],
    checkout_summary: ['خلاصه مالی تسویه حساب', {}],
    checkout_submit: ['ثبت نهایی سفارش', {}],
    product_gallery: ['گالری تصاویر محصول', {}],
    product_description: ['توضیحات محصول', {}],
    product_attributes: ['ویژگی‌های دسته‌بندی محصول', {}],
    product_quantity: ['انتخاب تعداد محصول', {}],
    product_breadcrumbs: ['مسیر دسته‌بندی محصول', {}],
    related_products: ['محصولات مرتبط', {}],
    catalog_filters: ['فیلترهای کاتالوگ', {}],
    catalog_grid: ['شبکه محصولات کاتالوگ', {}],
    catalog_pagination: ['صفحه‌بندی کاتالوگ', {}],
    auth_form: ['فرم ورود و ثبت‌نام', {}],
    account_profile: ['پروفایل مشتری', {}],
    account_addresses: ['نشانی‌های مشتری', {}],
    account_orders: ['تاریخچه سفارش‌ها', {}],
    wishlist_items: ['فهرست علاقه‌مندی‌ها', {}],
    blog_posts: ['فهرست مقالات مجله', {}],
    blog_article_body: ['متن مقاله مجله', {}],
    contact_info: ['اطلاعات تماس فروشگاه', {}],
    legal_content: ['قوانین و حریم خصوصی', {}],
    not_found_state: ['وضعیت صفحه یافت نشد (۴۰۴)', {}],
    mobile_nav: ['منوی ناوبری موبایل', {}],
  };

  function cellEntry(target) {
    if (!target || target.node.type === 'container') return null;
    return target.node.type === 'cell' ? target : nodeFor(target.parent?.[0]);
  }

  function placementLabel(placement, doc = canvasDocument) {
    if (!placement) return '';
    if (Object.hasOwn(placements, placement)) return placements[placement];
    const match = /^(before|after)_section:(.+)$/.exec(placement);
    if (match) {
      const [, pos, anchor] = match;
      const sectionEl = doc?.querySelector('[data-section-anchor="' + CSS.escape(anchor) + '"]');
      const title = sectionEl?.dataset.sectionLabel || 'بخش';
      return (pos === 'before' ? 'پیش از بخش «' : 'پس از بخش «') + title + '»';
    }
    if (placement.startsWith('page:')) return el('pageSelect')?.selectedOptions[0]?.textContent || placement;
    return placement;
  }

  function canvasCommercialSections(doc = canvasDocument) {
    if (!doc) return [];
    return [...doc.querySelectorAll('[data-section-anchor]')].filter(
      el => el.dataset.sectionAnchor && !el.closest('[data-composition-region]')
    );
  }

  function orderedRegionsInPlacement(placement) {
    return Object.entries(data.regions)
      .map(([id, group], idx) => ({id, group, idx, order: Number.isInteger(group.order) ? group.order : 0}))
      .filter(item => item.group.placement === placement)
      .sort((a, b) => (a.order - b.order) || (a.idx - b.idx));
  }

  function isMultiRegionPlacement(placement) {
    return placement === 'unplaced' || /^(before|after)_section:/.test(placement || '');
  }

  function unifiedPageItems(doc = canvasDocument) {
    const sections = canvasCommercialSections(doc);
    const anchors = sections.map(s => s.dataset.sectionAnchor);
    const isHome = data.page === 'home';
    const items = [];
    const seen = new Set();
    const pushPlacement = placement => {
      for (const r of orderedRegionsInPlacement(placement)) {
        if (seen.has(r.id)) continue;
        seen.add(r.id);
        items.push({kind: 'region', id: r.id, placement, order: r.order, group: r.group});
      }
    };
    pushPlacement('before_header');
    if (isHome) pushPlacement('home_start');
    for (const sec of sections) {
      const anchor = sec.dataset.sectionAnchor;
      pushPlacement('before_section:' + anchor);
      items.push({kind: 'section', anchor, element: sec});
      pushPlacement('after_section:' + anchor);
    }
    if (isHome) pushPlacement('home_end');
    pushPlacement('unplaced');
    return {items, sections, anchors};
  }

  function rootPlaceInBucket(regionId, targetPlacement, insertAt = 'end', doc = canvasDocument) {
    const sibs = orderedRegionsInPlacement(targetPlacement).filter(item => item.id !== regionId);
    const ids = sibs.map(item => item.id);
    const pos = insertAt === 'start' ? 0 : (insertAt === 'end' ? ids.length : Math.max(0, Math.min(ids.length, insertAt)));
    ids.splice(pos, 0, regionId);
    const region_orders = {};
    ids.forEach((id, i) => { region_orders[id] = i * 10; });
    return {
      payload: {placement: targetPlacement, order: region_orders[regionId], region_orders},
      label: placementLabel(targetPlacement, doc),
    };
  }

  function rootPlaceRelativeToRegion(movingRegionId, targetRegionId, position, doc = canvasDocument) {
    if (!movingRegionId || !targetRegionId || movingRegionId === targetRegionId) return null;
    const movingGroup = data.regions[movingRegionId];
    const targetGroup = data.regions[targetRegionId];
    if (!movingGroup || !targetGroup) return null;
    const targetPlacement = targetGroup.placement || 'unplaced';
    const currentPlacement = movingGroup.placement || 'unplaced';
    if (isMultiRegionPlacement(targetPlacement)) {
      const sibs = orderedRegionsInPlacement(targetPlacement).filter(item => item.id !== movingRegionId);
      const tIdx = sibs.findIndex(item => item.id === targetRegionId);
      if (tIdx < 0) return null;
      const insertIdx = position === 'before' ? tIdx : tIdx + 1;
      return rootPlaceInBucket(movingRegionId, targetPlacement, insertIdx, doc);
    }
    // Target occupies a unique slot (before_header, home_start, home_end): swap atomically if safe
    if (isMultiRegionPlacement(currentPlacement)) {
      const curSibs = orderedRegionsInPlacement(currentPlacement).filter(item => item.id !== movingRegionId);
      const ids = curSibs.map(item => item.id);
      if (position === 'before') ids.unshift(targetRegionId);
      else ids.push(targetRegionId);
      const region_orders = {};
      ids.forEach((id, i) => { region_orders[id] = i * 10; });
      region_orders[movingRegionId] = 0;
      return {
        payload: {
          placement: targetPlacement,
          order: 0,
          region_placements: {[targetRegionId]: currentPlacement},
          region_orders,
        },
        label: placementLabel(targetPlacement, doc),
      };
    }
    return {
      payload: {
        placement: targetPlacement,
        order: 0,
        region_placements: {[targetRegionId]: currentPlacement},
        region_orders: {[movingRegionId]: 0, [targetRegionId]: 0},
      },
      label: placementLabel(targetPlacement, doc),
    };
  }

  function rootMovePlan(entry, direction, doc = canvasDocument) {
    if (!entry || entry.node.type !== 'container' || entry.parent) return null;
    const regionId = entry.region;
    const currentPlacement = entry.group.placement || 'unplaced';
    const {items, anchors} = unifiedPageItems(doc);
    const isHome = data.page === 'home';
    const step = direction === 'up' ? -1 : 1;

    if (currentPlacement === 'unplaced') {
      const unplacedSibs = orderedRegionsInPlacement('unplaced');
      const uIdx = unplacedSibs.findIndex(item => item.id === regionId);
      if (uIdx >= 0 && uIdx + step >= 0 && uIdx + step < unplacedSibs.length) {
        return rootPlaceRelativeToRegion(regionId, unplacedSibs[uIdx + step].id, direction === 'up' ? 'before' : 'after', doc);
      }
      if (direction === 'up') {
        if (anchors.length) return rootPlaceInBucket(regionId, 'after_section:' + anchors[anchors.length - 1], 'end', doc);
        const fallback = isHome ? 'home_start' : 'before_header';
        if (Object.entries(data.regions).some(([rid, g]) => rid !== regionId && g.placement === fallback)) return null;
        return {payload: {placement: fallback, order: 0}, label: placementLabel(fallback, doc)};
      }
      return null;
    }

    const placedItems = items.filter(it => it.kind === 'section' || it.placement !== 'unplaced');
    const idx = placedItems.findIndex(it => it.kind === 'region' && it.id === regionId);
    if (idx < 0) return null;
    const targetIdx = idx + step;

    // Top boundary of the page
    if (targetIdx < 0) {
      if (currentPlacement !== 'before_header' && !headerPlacementOccupied()) {
        return {payload: {placement: 'before_header', order: 0}, label: placementLabel('before_header', doc)};
      }
      return null;
    }
    // Bottom boundary of the page
    if (targetIdx >= placedItems.length) {
      if (currentPlacement === 'before_header' && isHome && !Object.values(data.regions).some(g => g.placement === 'home_start')) {
        return {payload: {placement: 'home_start', order: 0}, label: placementLabel('home_start', doc)};
      }
      return null;
    }

    const neighbor = placedItems[targetIdx];
    // 1. Neighbor is another root container: move strictly 1 step past ONLY this neighbor
    if (neighbor.kind === 'region') {
      if (currentPlacement === 'before_header' && direction === 'down') {
        if (isMultiRegionPlacement(neighbor.placement)) {
          return rootPlaceRelativeToRegion(regionId, neighbor.id, 'before', doc);
        }
        if (neighbor.placement === 'home_start' && anchors.length) {
          const destSibs = orderedRegionsInPlacement('before_section:' + anchors[0]);
          const region_orders = {[regionId]: 0, [neighbor.id]: 0};
          destSibs.forEach((item, i) => { region_orders[item.id] = (i + 1) * 10; });
          return {
            payload: {
              placement: 'home_start',
              order: 0,
              region_placements: {[neighbor.id]: 'before_section:' + anchors[0]},
              region_orders,
            },
            label: placementLabel('home_start', doc),
          };
        }
      }
      return rootPlaceRelativeToRegion(regionId, neighbor.id, direction === 'down' ? 'after' : 'before', doc);
    }

    // 2. Neighbor is a commercial section: cross ONLY this single commercial section
    if (neighbor.kind === 'section') {
      if (direction === 'down') {
        if (currentPlacement === 'before_header') {
          return rootPlaceInBucket(regionId, 'before_section:' + neighbor.anchor, 'start', doc);
        }
        return rootPlaceInBucket(regionId, 'after_section:' + neighbor.anchor, 'start', doc);
      }
      return rootPlaceInBucket(regionId, 'before_section:' + neighbor.anchor, 'end', doc);
    }
    return null;
  }

  function cellLabel(entry) {
    if (!entry || entry.node.type !== 'cell') return '';
    const parentNode = entry.parent?.[1];
    const siblings = parentNode?.children || [];
    const index = siblings.indexOf(entry.id);
    const mode = breakpoint();
    const layout = parentNode?.overrides?.[mode]?.layout ||
      (mode === 'mobile' ? parentNode?.overrides?.tablet?.layout : null) || parentNode?.layout;
    const axis = layout?.axis || 'inline';
    const rtl = (canvasDocument?.documentElement?.dir || 'rtl') === 'rtl';
    let base = 'خانه ' + (index + 1);
    if (axis === 'block' && siblings.length > 1) {
      if (siblings.length === 2) base = index === 0 ? 'ردیف 1 (بالا)' : 'ردیف 2 (پایین)';
      else if (siblings.length === 3) base = ['ردیف 1 (بالا)', 'ردیف 2 (وسط)', 'ردیف 3 (پایین)'][index] || ('ردیف ' + (index + 1));
      else base = 'ردیف ' + (index + 1);
    } else if (axis === 'inline' && siblings.length === 2) {
      base = index === 0
        ? (rtl ? 'خانه 1 (راست)' : 'خانه 1 (چپ)')
        : (rtl ? 'خانه 2 (چپ)' : 'خانه 2 (راست)');
    } else if (axis === 'inline' && siblings.length === 3) {
      base = rtl
        ? (['خانه 1 (راست)', 'خانه 2 (وسط)', 'خانه 3 (چپ)'][index] || base)
        : (['خانه 1 (چپ)', 'خانه 2 (وسط)', 'خانه 3 (راست)'][index] || base);
    }
    return base + (entry.node.name ? ' · ' + entry.node.name : '');
  }

  function selectionPath(entry) {
    const labels = [];
    for (let cur = entry; cur; cur = cur.parent && nodeFor(cur.parent[0])) {
      const node = cur.node;
      labels.unshift(node.type === 'cell' ? cellLabel(cur) :
        node.name || (node.type === 'container' ? (cur.parent ? 'کانتینر تودرتو' : 'کانتینر') : elements[node.structure || node.type]?.[0] || node.type));
    }
    if (entry) labels.unshift('ترکیب ' + (Object.keys(data.regions).indexOf(entry.region) + 1));
    return labels.join(' › ');
  }

  function updateInsertionContext() {
    const info = el('v42InsertionContext');
    if (!info) return;
    const dest = cellEntry(selection);
    info.textContent = dest && !layerLocked(dest) ?
      'مقصد درج: ' + selectionPath(dest) :
      'برای افزودن عنصر، خانهٔ مقصد را روی بوم یا در لایه‌ها انتخاب کنید.';
  }

  function insert(kind, target = pendingLayer ? nodeFor(pendingLayer.id) : selection) {
    if (kind === 'container' && !target) {
      composition('create');
      return;
    }
    const cell = cellEntry(target);
    if (!cell || layerLocked(cell)) {
      status.textContent = 'ابتدا یک خانهٔ قابل ویرایش روی بوم یا در لایه‌ها انتخاب کنید.';
      return;
    }
    insertInto(kind, cell.id, cell.region);
  }

  function insertInto(kind, cell, region, anchor, position) {
    const submit = props => composition('insert', {
      parent_cell_id: cell, element_type: kind, props, before_id: anchor, ...position,
      ...(kind === 'menu' ? {authored_menu: true} : {}),
    }, region);
    if (kind !== 'image') {
      submit(elements[kind][1]);
      return;
    }
    const picker = document.createElement('div');
    const asset = imagePicker(picker);
    const alt = field(picker, 'متن جایگزین', '');
    modal('درج تصویر', picker, button('درج تصویر انتخاب‌شده', () => {
      if (asset.value) submit({asset_id: Number(asset.value), alt: alt.value});
    }));
  }

  function imagePicker(parent, current, label = 'تصویر موجود فروشگاه', empty = 'انتخاب تصویر') {
    const choices = data.images.map(item => [String(item.id), item.label]);
    if (current && !choices.some(([key]) => key === String(current))) {
      choices.unshift([String(current), 'تصویر فعلی']);
    }
    const asset = field(parent, label, current ?? '', {choices: [['', empty], ...choices]});
    if (!data.urls.media_upload) return asset;
    const upload = field(asset.parentElement, 'بارگذاری تصویر', '', {type: 'file'});
    upload.accept = 'image/*';
    upload.addEventListener('change', async () => {
      const file = upload.files[0];
      if (!file) return;
      const body = new FormData();
      body.append('image', file);
      upload.disabled = true;
      status.textContent = 'در حال بارگذاری تصویر…';
      try {
        const response = await fetch(data.urls.media_upload, {
          method: 'POST', headers: {'X-CSRFToken': data.csrf}, body,
        });
        if (!response.ok) throw new Error('Image upload failed');
        const image = await response.json();
        if (!Number.isSafeInteger(image.id) || typeof image.name !== 'string') throw new Error('Invalid image receipt');
        data.images.unshift({id: image.id, label: image.name});
        asset.add(new Option(image.name, image.id));
        asset.value = String(image.id);
        status.textContent = 'تصویر بارگذاری شد.';
      } catch {
        reportWriteError('بارگذاری تصویر انجام نشد.');
      } finally {
        upload.disabled = false;
        upload.value = '';
      }
    });
    return asset;
  }

  const titles = {
    pages: 'صفحات و هدر/فوتر مشترک', layers: 'ساختار لایه‌ها (Drag & Drop)',
    design_system: 'سیستم طراحی مرکزی',
    elements: '۲۹ عنصر مستقل موتور طراحی', sections: 'Section Library (بخش‌های آماده)',
    components: 'کامپوننت‌های قابل استفاده مجدد',
    store_data: 'اطلاعات و کاتالوگ فروشگاه (فقط خواندنی)',
    ...(data.master ? {meta: 'شناسنامه و نسخه‌های قالب'} : {}),
  };

  function studioPageUrl(page) {
    const url = new URL(location.href);
    url.searchParams.set('page', page);
    url.searchParams.delete('resource');
    return url;
  }

  function goToPage(page) {
    location.assign(studioPageUrl(page));
  }

  function pageDetails(page = null) {
    const fields = document.createElement('div');
    const name = field(fields, 'نام صفحه', page?.name);
    name.maxLength = 120;
    const path = field(fields, 'مسیر صفحه', page ? data.page : '');
    path.placeholder = '/about';
    path.maxLength = 128;
    path.disabled = page && data.page === '/';
    modal(page ? 'ویرایش مشخصات صفحه' : 'صفحه جدید', fields, button('ذخیره صفحه', () => {
      const values = {name: name.value.trim(), path: path.value.trim()};
      if (page) composition('page_update', {...values, path: data.page, new_path: values.path});
      else composition('page_create', values);
    }, 'btn-primary'));
  }

  function renderPageSettings(page) {
    const section = document.createElement('section');
    section.className = 'insp-section';
    const title = document.createElement('div');
    title.className = 'insp-section-head';
    title.textContent = 'وضعیت هدر و فوتر در این صفحه';
    const body = document.createElement('div');
    body.className = 'insp-section-body';
    for (const [slot, label] of [['header', 'هدر'], ['footer', 'فوتر']]) {
      const input = field(body, 'حالت ' + label, page[slot], {choices: [
        ['shared', label + ' مشترک مرکزی (همه صفحات)'],
        ['override', 'جداشده (Detach / Override این صفحه)'],
        ['hidden', 'مخفی در این صفحه'],
      ]});
      input.addEventListener('change', () => {
        const mode = input.value;
        input.value = page[slot];
        composition('page_region', {path: data.page, slot, mode});
      });
    }
    const operationalPaths = new Set(['/cart', '/checkout', '/login', '/account', '/orders', '/wishlist', '/404']);
    const currentPageMode = page.page_mode || (operationalPaths.has(data.page) ? 'standard' : 'custom_native');
    const modeSelect = field(body, 'سطح سفارشی‌سازی صفحه', currentPageMode, {choices: [
      ['standard', 'استاندارد راستی‌سی (سیستمی با تم سراسری)'],
      ['configurable', 'قابل پیکربندی (تنظیمات بصری تاییدشده)'],
      ['custom_native', 'طراحی سفارشی R4 (اجزای تجاری بومی)'],
    ]});
    modeSelect.addEventListener('change', () => {
      composition('page_update', {path: data.page, page_mode: modeSelect.value});
    });
    if (currentPageMode === 'configurable') {
      const cfg = page.configurable || {};
      const densitySel = field(body, 'تراکم چیدمان', cfg.density || 'normal', {choices: [
        ['compact', 'فشرده'], ['normal', 'متعادل'], ['spacious', 'باز و جادار'],
      ]});
      const widthSel = field(body, 'عرض محتوا', cfg.content_width || 'standard', {choices: [
        ['narrow', 'باریک (۹۲۰px)'], ['standard', 'استاندارد (۱۲۰۰px)'], ['wide', 'عریض (۱۳۸۰px)'],
      ]});
      const radiusSel = field(body, 'گردی کارت‌ها و دکمه‌ها', cfg.card_radius || 'soft', {choices: [
        ['sharp', 'تیز (۴px)'], ['soft', 'نرم (۱۴px)'], ['rounded', 'گرد (۲۲px)'],
      ]});
      const saveCfg = () => composition('page_update', {
        path: data.page,
        page_mode: 'configurable',
        configurable: {density: densitySel.value, content_width: widthSel.value, card_radius: radiusSel.value},
      });
      densitySel.addEventListener('change', saveCfg);
      widthSel.addEventListener('change', saveCfg);
      radiusSel.addEventListener('change', saveCfg);
    }
    section.append(title, body);
    panel.append(section);
    row('ویرایش مشخصات صفحه', () => pageDetails(page), 'باز کردن');
    if (data.page !== '/') {
      row('حذف صفحه', () => modal('حذف صفحه ' + page.name,
        button('تأیید حذف صفحه', () => composition('page_remove', {path: data.page, confirm_subtree: true}), 'btn-primary')), 'حذف');
    }
  }

  function appendSections(entries) {
    for (const item of entries) {
      const card = row(item.label, () => {
        mutate({type: 'section.add', page_type: data.page, section_key: item.key});
      });
      bindPointerDrag(card, {kind: 'ready-section', key: item.key, label: item.label});
    }
  }

  function heading(label) {
    const title = document.createElement('strong');
    title.textContent = label;
    panel.append(title);
  }

  function saveLibraryItem(kind) {
    const target = pendingLayer ? nodeFor(pendingLayer.id) : selection;
    if (!target || target.node.type === 'cell' || (!pendingLayer && selectedNodes.size !== 1)) {
      status.textContent = 'ابتدا یک عنصر یا کانتینر انتخاب کنید.';
      return;
    }
    const label = target.node.name || target.node.props?.text ||
      elements[target.node.structure || target.node.type][0];
    const libraryRail = kind === 'component' ? 'components' : 'sections';
    document.querySelector('.rail [data-rail="' + libraryRail + '"]').click();
    composition('library_save', {node_id: target.id, kind, name: label.trim().slice(0, 120)}, target.region);
  }

  function insertLibraryItem(item, product) {
    const target = pendingLayer ? nodeFor(pendingLayer.id) : selection;
    const cell = cellEntry(target);
    if (!cell || layerLocked(cell)) {
      status.textContent = 'ابتدا یک خانهٔ قابل ویرایش روی بوم یا در لایه‌ها انتخاب کنید.';
      return;
    }
    const fields = {item_id: item.id, parent_cell_id: cell.id};
    if (product?.value) fields.product_id = Number(product.value);
    composition('library_insert', fields, cell.region);
  }


  (function injectOwnerAcceptanceStyles() {
    if (document.getElementById('v4-owner-acceptance-css')) return;
    const styleEl = document.createElement('style');
    styleEl.id = 'v4-owner-acceptance-css';
    styleEl.textContent = `
      .v4-dropdown-wrap { position: relative; display: inline-flex; align-items: center; }
      .v4-dropdown-menu {
        position: absolute; top: calc(100% + 6px); inset-inline-end: 0; z-index: 900;
        min-width: 230px; background: var(--ui-surface, #fff); color: var(--ui-text, #1c1916);
        border: 1px solid var(--ui-border, #d8d5e8); border-radius: 10px; padding: 6px;
        box-shadow: 0 12px 30px rgba(15, 23, 42, .16); display: none; flex-direction: column; gap: 4px;
      }
      .v4-dropdown-menu.open { display: flex; }
      .v4-dropdown-menu button {
        width: 100%; justify-content: flex-start; text-align: start; font-size: 12px;
        padding: 7px 10px; border-radius: 7px; border: 0; background: transparent;
      }
      .v4-dropdown-menu button:hover { background: var(--ui-surface-2, #f3f2fa); }
      .v4-layer-toolbar {
        display: flex; flex-direction: column; gap: 6px; margin-bottom: 8px; padding-bottom: 8px;
        border-bottom: 1px solid var(--ui-border, #e5e7eb);
      }
      .v4-layer-search {
        width: 100%; padding: 6px 8px; font-size: 12px; border-radius: 7px;
        border: 1px solid var(--ui-border, #d1d5db); background: var(--ui-surface, #fff);
        color: var(--ui-text, #1c1916);
      }
      .v4-layer-actions-row { display: flex; gap: 6px; }
      .v4-layer-actions-row button { flex: 1 1 0; font-size: 11px; padding: 4px 6px; justify-content: center; }
      .v4-mode-pill {
        display: inline-flex; align-items: center; gap: 4px; font-size: 11px; font-weight: 700;
        padding: 2px 8px; border-radius: 999px; background: rgba(99, 91, 230, .12); color: #4338ca;
        margin-bottom: 8px;
      }
      .v4-region-danger-box {
        margin-top: 12px; padding-top: 10px; border-top: 1px dashed var(--ui-border, #d1d5db);
        display: flex; flex-direction: column; gap: 6px;
      }
      .v4-region-danger-box strong { font-size: 11.5px; color: var(--ui-text-2, #6b7280); }
      [data-studio-mode="simple"] .rail [data-rail="components"],
      [data-studio-mode="simple"] .rail [data-rail="meta"] { display: none !important; }
      [data-studio-mode="simple"] #hudSaveComp,
      [data-studio-mode="simple"] #hudLayout,
      [data-studio-mode="simple"] #hudParent,
      [data-studio-mode="simple"] #btnToggleGrid,
      [data-studio-mode="simple"] #btnStudioExport { display: none !important; }
      [data-studio-mode="simple"] .layer-acts { display: none !important; }
      [data-studio-mode="simple"] #studioCtxBanner {
        background: linear-gradient(90deg, rgba(16, 185, 129, .10), rgba(99, 91, 230, .06));
        border-bottom: 1px solid rgba(16, 185, 129, .24);
      }
      [data-studio-mode="pro"] #studioCtxBanner {
        background: linear-gradient(90deg, rgba(99, 91, 230, .10), rgba(15, 23, 42, .04));
        border-bottom: 1px solid rgba(99, 91, 230, .22);
      }
      .v4-simple-editor {
        display: flex; flex-direction: column; gap: 12px;
      }
      .v4-simple-card {
        background: var(--ui-surface-2, #f8fafc); border: 1px solid var(--ui-border, #e2e8f0);
        border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 8px;
      }
      .v4-simple-card-title {
        font-size: 12px; font-weight: 700; color: var(--ui-text, #1e293b);
        display: flex; align-items: center; justify-content: space-between;
      }
      .v4-simple-swatches {
        display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
      }
      .v4-simple-swatch {
        width: 24px; height: 24px; border-radius: 999px; border: 2px solid rgba(15,23,42,.16);
        cursor: pointer; padding: 0;
      }
      .v4-simple-swatch.active {
        border-color: #4f46e5; box-shadow: 0 0 0 2px rgba(79,70,229,.25);
      }
      .v4-simple-seg {
        display: flex; gap: 4px; flex-wrap: wrap;
      }
      .v4-simple-seg button {
        flex: 1 1 0; padding: 6px 8px; border-radius: 7px; font-size: 11.5px;
        border: 1px solid var(--ui-border, #cbd5e1); background: var(--ui-surface, #fff);
        color: var(--ui-text, #1e293b); cursor: pointer;
      }
      .v4-simple-seg button.active {
        background: #4f46e5; color: #fff; border-color: #4f46e5; font-weight: 700;
      }
      .v4-simple-actions-grid {
        display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px;
      }
      .v4-repair-list {
        margin: 8px 0; padding: 8px 12px; border-radius: 8px;
        background: var(--ui-surface-2, #f8fafc); border: 1px solid var(--ui-border, #e2e8f0);
        display: flex; flex-direction: column; gap: 6px; font-size: 12px;
      }
      .v4-repair-item {
        display: flex; justify-content: space-between; gap: 8px; padding-bottom: 4px;
        border-bottom: 1px dashed var(--ui-border, #e2e8f0);
      }
      .v4-repair-item:last-child { border-bottom: 0; padding-bottom: 0; }
      .v4-store-chip {
        display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
        border-radius: 999px; font-size: 12px; font-weight: 700;
        background: var(--ui-surface-2, #f1f5f9); color: var(--ui-text, #1e293b);
        border: 1px solid var(--ui-border, #e2e8f0);
      }
    `;
    document.head.append(styleEl);
  })();

  function renderPanel() {
    const scrollTop = panel.scrollTop;
    const focusedLayer = panel.contains(document.activeElement) && document.activeElement.dataset.v4Layer;
    panel.replaceChildren();
    const isSimpleUi = document.documentElement.dataset.studioMode === 'simple';
    el('leftPanelTitle').textContent = (isSimpleUi && rail === 'layers') ? 'بخش‌ها و محتوای صفحه' : titles[rail];
    if (rail === 'pages') {
      const legacy = document.createElement('a');
      legacy.className = 'btn-secondary';
      legacy.href = data.urls.editor;
      legacy.textContent = 'تنظیمات کامل در R4';
      if (!data.master) panel.append(legacy);
      for (const [key, label] of data.pages) row(label, () => goToPage(key), key === data.page ? '✓' : 'باز کردن');
      row('صفحه جدید', () => pageDetails());
      if (data.page_settings) renderPageSettings(data.page_settings);
      const regionDanger = document.createElement('div');
      regionDanger.className = 'v4-region-danger-box';
      const dangerTitle = document.createElement('strong');
      dangerTitle.textContent = 'مدیریت بخش‌های مشترک (سربرگ و پاورقی)';
      const clearH = button('خالی کردن سربرگ مشترک (هدر خالی)', () => confirmClearSharedRegion('shared_header'), 'btn-secondary');
      clearH.id = 'btnQuickClearHeader';
      const clearF = button('خالی کردن پاورقی مشترک (فوتر خالی)', () => confirmClearSharedRegion('shared_footer'), 'btn-secondary');
      clearF.id = 'btnQuickClearFooter';
      regionDanger.append(dangerTitle, clearH, clearF);
      panel.append(regionDanger);
    } else if (rail === 'sections') {
      const save = button('+ ذخیره انتخاب فعلی در Section Library', () => saveLibraryItem('section'), 'btn-primary');
      save.style.justifyContent = 'center';
      panel.append(save);
      for (const item of data.library.filter(item => item.kind === 'section')) {
        row('ذخیره‌شده: ' + item.name, () => insertLibraryItem(item), '+ درج');
      }
      if (data.showcase.length) {
        heading('ویترین فروشگاه');
        appendSections(data.showcase);
      }
      for (const group of data.sections) {
        heading(group.category);
        appendSections(group.items);
      }
      heading('چیدمان');
      for (const [preset, label] of [
        ['three_columns', 'کانتینر ۳ ستونه خالی (Grid)'],
        ['two_rows', 'کانتینر ۲ ردیفه (Flex Vertical)'],
      ]) {
        row(label, () => {
          const cell = selection?.node.type === 'cell' ? selection.id :
            selection?.node.type === 'container' ? selection.node.children[0] : selection?.parent?.[0];
          if (!cell) {
            status.textContent = 'ابتدا یک خانه روی بوم انتخاب کنید.';
            return;
          }
          composition('insert', {parent_cell_id: cell, element_type: 'container', preset});
        });
      }
      const isSimpleSections = document.documentElement.dataset.studioMode === 'simple';
      if (!isSimpleSections) {
        for (const [key, label] of data.layouts) {
          row(label, () => mutate({type: 'container.add', page_type: data.page, layout_key: key}));
        }
      }
    } else if (rail === 'components') {
      const save = button('❖ ذخیره عنصر/کارت انتخابی به‌عنوان کامپوننت', () => saveLibraryItem('component'), 'btn-primary');
      save.style.justifyContent = 'center';
      panel.append(save);
      for (const item of data.library.filter(item => item.kind === 'component')) {
        const card = document.createElement('section');
        card.className = 'insp-section';
        const title = document.createElement('div');
        title.className = 'insp-section-head';
        title.textContent = '❖ ' + item.name;
        const body = document.createElement('div');
        body.className = 'insp-section-body';
        const product = item.bindable ? productPicker(body, 'اتصال نمونه جدید به محصول') : null;
        body.append(button('+ درج نمونه در بوم', () => insertLibraryItem(item, product)));
        card.append(title, body);
        panel.append(card);
      }
    } else if (rail === 'design_system') {
      for (const [key, label, value] of data.composition_design.colors) {
        const input = field(panel, label, value.slice(0, 7), {type: 'color'});
        input.addEventListener('change', () => composition('design_system', {
          field: 'colors', patch: {[key]: input.value},
        }));
      }
      for (const [key, label] of [['body', 'قلم متن'], ['heading', 'قلم تیتر']]) {
        const input = field(panel, label, data.composition_design.typography[key] || '', {
          choices: [['', 'قلم فروشگاه'], ...data.composition_design.fonts],
        });
        input.addEventListener('change', () => composition('design_system', {
          field: 'typography', patch: {[key]: input.value || null},
        }));
      }
      for (const option of data.design) {
        const input = field(panel, option.label, option.value, {choices: option.choices});
        input.addEventListener('change', () => mutate({
          type: option.type, patch: {[option.key]: input.value},
        }));
      }
    } else if (rail === 'store_data') {
      const note = document.createElement('p');
      note.style.cssText = 'font-size:11.5px;color:var(--ui-text-2);margin:0 0 8px;';
      note.textContent = 'نمای فقط‌خواندنی محصولات منتشرشدهٔ فروشگاه برای اتصال امن عناصر. ویرایش قیمت و موجودی از مدیریت کاتالوگ انجام می‌شود.';
      panel.append(note);
      if (!data.products.length) {
        const empty = document.createElement('div');
        empty.style.cssText = 'font-size:12px;color:var(--ui-text-muted);';
        empty.textContent = 'محصول منتشرشده‌ای در این فروشگاه یافت نشد.';
        panel.append(empty);
      } else {
        for (const [idx, product] of data.products.slice(0, 50).entries()) {
          const item = document.createElement('div');
          item.className = 'insp-section';
          item.style.padding = '8px 10px';
          const title = document.createElement('strong');
          title.style.cssText = 'display:block;font-size:12px;';
          title.textContent = (idx + 1) + '. ' + product.name;
          const meta = document.createElement('span');
          meta.style.cssText = 'font-size:11px;color:var(--ui-text-muted);';
          meta.textContent = product.price !== null && product.price !== undefined
            ? 'قیمت: ' + Number(product.price).toLocaleString('fa-IR') + ' تومان'
            : 'شناسه: ' + product.id;
          item.append(title, meta);
          panel.append(item);
        }
      }
    } else if (rail === 'meta' && data.master_metadata) {
      const form = document.createElement('form');
      const fields = {};
      for (const [key, label, limit] of [['name', 'نام قالب', 120], ['industry', 'صنف', 60], ['style', 'سبک', 60]]) {
        fields[key] = field(form, label, data.master_metadata[key]);
        fields[key].maxLength = limit;
      }
      fields.name.required = true;
      const save = button('ذخیرهٔ مشخصات قالب', () => form.requestSubmit(), 'btn-primary');
      form.addEventListener('submit', event => {
        event.preventDefault();
        write('metadata', Object.fromEntries(Object.entries(fields).map(([key, input]) => [key, input.value])));
      });
      form.append(save);
      panel.append(form, button('انتشار نسخه جدید در گالری عمومی', confirmMasterPublication, 'btn-success'));
    } else if (rail === 'elements') {
      const simpleElementsMode = document.documentElement.dataset.studioMode === 'simple';
      const SIMPLE_ELEMENT_ALLOW = new Set([
        'heading', 'text', 'button', 'image', 'link', 'divider', 'spacer', 'icon',
        'catalog_grid', 'related_products', 'category_grid', 'brand_carousel',
        'product_card', 'product_image', 'product_title', 'product_price', 'add_to_cart',
        'search', 'cart', 'newsletter_form', 'testimonials', 'faq', 'promo_banner', 'social_link',
      ]);
      const context = document.createElement('div');
      context.id = 'v42InsertionContext';
      context.style.cssText = 'padding:8px;margin-bottom:8px;border:1px solid #99b4d9;border-radius:6px;color:var(--ui-text-1);font-size:11px;line-height:1.6';
      context.setAttribute('aria-live', 'polite');
      panel.append(context);
      updateInsertionContext();
      if (!simpleElementsMode) {
        const createRoot = button('ایجاد کانتینرِ مستقل (بدون جایگاه)', () => composition('create'), 'btn-secondary');
        createRoot.style.cssText = 'width:100%;margin-bottom:8px;font-size:11px';
        panel.append(createRoot);
      }
      const groups = new Map();
      for (const [kind, label, group] of data.element_catalogue) {
        if (simpleElementsMode && !SIMPLE_ELEMENT_ALLOW.has(kind)) continue;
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
        if (simpleElementsMode) {
          card.append(title);
        } else {
          const type = document.createElement('span');
          type.style.cssText = 'font-size:9.5px;color:var(--ui-text-muted);';
          type.textContent = kind;
          card.append(title, type);
        }
        if (!Object.hasOwn(elements, kind)) {
          card.setAttribute('aria-disabled', 'true');
          card.title = 'در این نسخه در دسترس نیست';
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
      renderLayers(canvasDocument);
      if (focusedLayer) {
        panel.querySelector('[data-v4-layer="' + CSS.escape(focusedLayer) + '"]')?.focus({preventScroll: true});
      }
      panel.scrollTop = scrollTop;
    }
  }

  function layerLocked(entry) {
    for (let current = entry; current; current = current.parent && nodeFor(current.parent[0])) {
      if (current.node.locked) return true;
    }
    return false;
  }

  function isNodeDescendant(ancestorId, candidateId) {
    if (!ancestorId || !candidateId) return false;
    if (ancestorId === candidateId) return true;
    const entry = nodeFor(ancestorId);
    if (!entry?.node?.children?.length) return false;
    const stack = [...entry.node.children];
    while (stack.length) {
      const next = stack.pop();
      if (next === candidateId) return true;
      const child = nodeFor(next);
      if (child?.node?.children?.length) stack.push(...child.node.children);
    }
    return false;
  }

  let dragLayerId = null;

  let layerSearchQuery = '';
  let layerDefaultsInitialized = false;

  const RAW_HTML_TAGS = new Set([
    'div', 'span', 'a', 'nav', 'section', 'header', 'footer', 'main', 'article',
    'aside', 'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'img', 'ul', 'ol', 'li',
    'form', 'button', 'input', 'figure', 'picture', 'figcaption', 'label',
    'small', 'strong', 'em', 'b', 'i', 'hr', 'br', 'table', 'tr', 'td', 'th',
  ]);
  const LAYER_TYPE_LABELS = {
    heading: 'تیتر',
    text: 'متن',
    image: 'تصویر',
    button: 'دکمه',
    link: 'پیوند',
    logo: 'لوگو',
    menu: 'منوی ناوبری',
    menu_item: 'آیتم منو',
    mobile_nav: 'منوی موبایل',
    search: 'جستجو',
    account: 'حساب کاربری',
    cart: 'سبد خرید',
    wishlist: 'علاقه‌مندی‌ها',
    social_link: 'شبکه اجتماعی',
    icon: 'آیکون',
    divider: 'جداکننده',
    spacer: 'فاصله‌گذار',
    shape: 'شکل',
    catalog_grid: 'شبکه محصولات',
    related_products: 'محصولات مرتبط',
    product_image: 'تصویر محصول',
    product_title: 'عنوان محصول',
    product_price: 'قیمت محصول',
    product_old_price: 'قیمت قبلی',
    product_discount: 'برچسب تخفیف',
    product_stock: 'وضعیت موجودی',
    product_variants: 'انتخابگر تنوع',
    add_to_cart: 'افزودن به سبد خرید',
    section: 'بخش محتوا',
    header: 'سربرگ',
    footer: 'پاورقی',
    container: 'گروه',
    cell: 'ستون',
  };
  const LAYER_TYPE_ICONS = {
    heading: 'H',
    text: 'T',
    image: '▣',
    button: '⬚',
    link: '↗',
    logo: '★',
    menu: '☰',
    menu_item: '•',
    mobile_nav: '☰',
    search: '⌕',
    account: '☺',
    cart: '⊞',
    wishlist: '♡',
    social_link: '◎',
    icon: '✦',
    divider: '—',
    spacer: '↕',
    catalog_grid: '▦',
    related_products: '▦',
    product_image: '▣',
    product_title: 'T',
    product_price: '﷼',
    add_to_cart: '＋',
    section: '▤',
    header: '⊤',
    footer: '⊥',
    container: '❐',
    cell: '▢',
  };

  const GENERIC_LAYER_NAMES = new Set([
    ...RAW_HTML_TAGS,
    'container', 'cell', 'row', 'col', 'column', 'wrapper', 'wrap', 'box', 'block',
    'inner', 'content', 'item', 'group', 'grid', 'flex', 'card', 'panel',
    'بخش محتوا', 'کانتینر', 'ستون', 'خانه', 'ردیف', 'بخش',
  ]);
  const SEMANTIC_NAME_MAP = {
    header: 'سربرگ',
    footer: 'پاورقی',
    hero: 'بنر اصلی',
    nav: 'منوی اصلی',
    navbar: 'منوی اصلی',
    menu: 'منوی اصلی',
    logo: 'لوگوی فروشگاه',
    brand: 'لوگوی فروشگاه',
    categories: 'دسته‌بندی‌ها',
    brands: 'برندهای منتخب',
    products: 'محصولات',
    newest: 'جدیدترین محصولات',
    bestsellers: 'پرفروش‌ترین محصولات',
    search: 'جستجوی محصولات',
    cart: 'سبد خرید',
    account: 'حساب کاربری',
    wishlist: 'علاقه‌مندی‌ها',
    announcement: 'نوار اطلاع‌رسانی',
    newsletter: 'خبرنامه',
    testimonials: 'دیدگاه مشتریان',
    faq: 'سوالات متداول',
  };

  function trimLayerText(str, maxLen = 28) {
    const clean = (str || '').replace(/\s+/g, ' ').trim();
    if (!clean) return '';
    return clean.length > maxLen ? clean.slice(0, maxLen) + '…' : clean;
  }

  function inferDescendantSummary(id, maxDepth = 4) {
    const info = {heading: '', text: '', button: '', imageAlt: '', menuCount: 0, commercial: '', hasLogo: false, hasSearch: false, hasCart: false, hasAccount: false};
    function scan(nid, d) {
      if (d > maxDepth) return;
      const e = nodeFor(nid);
      if (!e) return;
      const n = e.node;
      const t = n.type;
      const txt = trimLayerText(n.props?.text, 30);
      if (t === 'heading' && !info.heading && txt) info.heading = txt;
      else if (t === 'button' && !info.button && txt) info.button = txt;
      else if (t === 'text' && !info.text && txt) info.text = txt;
      else if (t === 'image' && !info.imageAlt) {
        const alt = trimLayerText(n.props?.alt, 26);
        const assetLabel = n.props?.asset_id ? trimLayerText(data.images?.find(im => im.id === n.props.asset_id)?.label, 26) : '';
        info.imageAlt = alt || assetLabel || 'تصویر';
      } else if (t === 'menu_item' || t === 'link') info.menuCount += 1;
      else if (t === 'logo') info.hasLogo = true;
      else if (t === 'search') info.hasSearch = true;
      else if (t === 'cart') info.hasCart = true;
      else if (t === 'account') info.hasAccount = true;
      else if (!info.commercial && ['catalog_grid', 'related_products', 'category_grid', 'brand_carousel', 'newsletter_form', 'testimonials', 'faq', 'mobile_nav'].includes(t)) {
        info.commercial = LAYER_TYPE_LABELS[t] || elements[t]?.[0] || '';
      }
      for (const cid of n.children || []) scan(cid, d + 1);
    }
    const rootEntry = nodeFor(id);
    for (const cid of rootEntry?.node?.children || []) scan(cid, 1);
    return info;
  }

  function semanticLayerLabel(entry, id, depth) {
    const node = entry.node;
    const rawName = (node.name || '').trim();
    const lowerRaw = rawName.toLowerCase();
    const isGeneric = !rawName || GENERIC_LAYER_NAMES.has(lowerRaw) || /^ستون\s*\d+$/.test(rawName);
    const mappedName = SEMANTIC_NAME_MAP[lowerRaw] || '';
    const textPreview = trimLayerText(node.props?.text, 28);
    const ariaLabel = trimLayerText(node.props?.aria_label || node.props?.label || node.props?.title, 28);
    let typeKey = node.structure || node.type;
    if (depth === 1 && (entry.group?.placement === 'shared_header' || entry.group?.placement?.endsWith(':header'))) typeKey = 'header';
    else if (depth === 1 && (entry.group?.placement === 'shared_footer' || entry.group?.placement?.endsWith(':footer'))) typeKey = 'footer';
    const typeLabel = LAYER_TYPE_LABELS[typeKey] || elements[typeKey]?.[0] || 'عنصر';

    let label;
    if (typeKey === 'header' && depth === 1) {
      label = 'سربرگ';
    } else if (typeKey === 'footer' && depth === 1) {
      label = 'پاورقی';
    } else if (mappedName) {
      label = mappedName;
    } else if (!isGeneric) {
      label = rawName;
    } else if (node.type === 'logo') {
      label = textPreview ? ('لوگوی ' + textPreview) : 'لوگوی فروشگاه';
    } else if (typeKey === 'menu' || node.type === 'menu') {
      label = 'منوی اصلی';
    } else if (node.type === 'mobile_nav') {
      label = 'منوی موبایل';
    } else if (node.type === 'search') {
      label = 'جستجوی محصولات';
    } else if (node.type === 'cart') {
      label = 'سبد خرید';
    } else if (node.type === 'account') {
      label = 'حساب کاربری';
    } else if (node.type === 'wishlist') {
      label = 'علاقه‌مندی‌ها';
    } else if (node.type === 'image') {
      const alt = trimLayerText(node.props?.alt, 26);
      const asset = node.props?.asset_id ? trimLayerText(data.images?.find(im => im.id === node.props.asset_id)?.label, 26) : '';
      label = alt ? (alt.startsWith('تصویر') ? alt : 'تصویر ' + alt) : (asset ? 'تصویر ' + asset : 'تصویر');
    } else if (node.type === 'button') {
      label = textPreview ? (textPreview.startsWith('دکمه') ? textPreview : 'دکمه ' + textPreview) : 'دکمه فراخوان';
    } else if (node.type === 'heading') {
      label = textPreview || 'عنوان بخش';
    } else if (node.type === 'menu_item' || node.type === 'link') {
      label = textPreview || ariaLabel || 'پیوند ناوبری';
    } else if (node.type === 'text') {
      label = textPreview || 'متن توضیحی';
    } else if (ariaLabel) {
      label = ariaLabel;
    } else if (node.type === 'container' || node.type === 'cell') {
      if (document.documentElement.dataset.studioMode !== 'simple') {
        label = node.type === 'container' ? (elements[node.structure || 'container']?.[0] || 'کانتینر') : 'خانه';
      } else {
      const desc = inferDescendantSummary(id);
      if (desc.heading && desc.imageAlt && desc.button && depth <= 3) {
        label = 'بنر اصلی · ' + trimLayerText(desc.heading, 20);
      } else if (desc.heading) {
        label = desc.heading;
      } else if (desc.commercial) {
        label = desc.commercial;
      } else if (desc.hasLogo && desc.menuCount >= 3) {
        label = 'نوار اصلی سربرگ';
      } else if (desc.menuCount >= 3 && !desc.hasLogo) {
        label = 'منوی اصلی';
      } else if (desc.hasLogo) {
        label = 'لوگوی فروشگاه';
      } else if (desc.hasSearch && (desc.hasCart || desc.hasAccount)) {
        label = 'ابزارهای جستجو و خرید';
      } else if (desc.hasSearch) {
        label = 'ناحیه جستجو';
      } else if (desc.hasCart || desc.hasAccount) {
        label = 'ابزارهای کاربر و سبد خرید';
      } else if (desc.button) {
        label = 'دکمه ' + desc.button;
      } else if (desc.imageAlt) {
        label = desc.imageAlt.startsWith('تصویر') ? desc.imageAlt : 'تصویر ' + desc.imageAlt;
      } else if (desc.text) {
        label = desc.text;
      } else if (!(node.children || []).length) {
        label = 'فضای خالی';
      } else {
        label = node.type === 'cell' ? 'بخش چیدمان' : 'گروه محتوا';
      }
      }
    } else if (textPreview) {
      label = typeLabel + ' · ' + textPreview;
    } else {
      label = typeLabel;
    }
    const badge = LAYER_TYPE_ICONS[typeKey] || '▪';
    return {label, badge, typeLabel};
  }

  function initDefaultCollapsedLayers() {
    if (layerDefaultsInitialized) return;
    layerDefaultsInitialized = true;
    if (savedWorkspace?.collapsed?.length) return;
    const totalNodes = Object.values(data.regions).reduce(
      (sum, group) => sum + Object.keys(group.nodes || {}).length, 0,
    );
    const collapseDepth = totalNodes >= 25 ? 2 : 3;
    function walk(id, depth) {
      const entry = nodeFor(id);
      if (!entry) return;
      const kids = entry.node.children || [];
      if (kids.length && depth >= collapseDepth) collapsedLayers.add(id);
      for (const child of kids) walk(child, depth + 1);
    }
    for (const group of Object.values(data.regions)) {
      if (group.root) walk(group.root, 1);
    }
  }

  function renderLayers(doc) {
    initDefaultCollapsedLayers();
    const simpleMode = document.documentElement.dataset.studioMode === 'simple';

    const toolbar = document.createElement('div');
    toolbar.className = 'v4-layer-toolbar';
    const searchInput = document.createElement('input');
    searchInput.id = 'v4LayerSearch';
    searchInput.type = 'search';
    searchInput.className = 'v4-layer-search';
    searchInput.placeholder = 'جستجو در لایه‌ها...';
    searchInput.value = layerSearchQuery;
    searchInput.setAttribute('aria-label', 'جستجو در لایه‌ها');
    searchInput.addEventListener('input', () => {
      layerSearchQuery = searchInput.value.trim().toLowerCase();
      renderPanel();
      const restored = el('v4LayerSearch');
      if (restored) {
        restored.focus();
        restored.setSelectionRange(restored.value.length, restored.value.length);
      }
    });
    const actRow = document.createElement('div');
    actRow.className = 'v4-layer-actions-row';
    const expandAllBtn = button('باز کردن همه', () => {
      collapsedLayers.clear();
      renderPanel();
    }, 'btn-secondary');
    expandAllBtn.id = 'v4LayersExpandAll';
    const collapseAllBtn = button('بستن همه', () => {
      for (const group of Object.values(data.regions)) {
        for (const [nid, n] of Object.entries(group.nodes || {})) {
          if (nid !== group.root && (n.children || []).length) collapsedLayers.add(nid);
        }
      }
      renderPanel();
    }, 'btn-secondary');
    collapseAllBtn.id = 'v4LayersCollapseAll';
    actRow.append(expandAllBtn, collapseAllBtn);
    toolbar.append(searchInput, actRow);
    panel.append(toolbar);

    const tree = document.createElement('div');
    tree.setAttribute('role', 'tree');
    panel.append(tree);

    function nodeMatchesQuery(id, depth) {
      if (!layerSearchQuery) return true;
      const entry = nodeFor(id);
      if (!entry) return false;
      const {label, typeLabel} = semanticLayerLabel(entry, id, depth);
      const hay = (label + ' ' + typeLabel + ' ' + cellLabel(entry) + ' ' + (entry.node.props?.text || '')).toLowerCase();
      if (hay.includes(layerSearchQuery)) return true;
      return (entry.node.children || []).some(cid => nodeMatchesQuery(cid, depth + 1));
    }

    function effectiveChildren(id) {
      const entry = nodeFor(id);
      if (!entry) return [];
      const kids = entry.node.children || [];
      if (!simpleMode) return kids;
      const out = [];
      for (const cid of kids) {
        const ce = nodeFor(cid);
        if (!ce) continue;
        const isWrapperCell = ce.node.type === 'cell';
        const isAnonContainer = ce.node.type === 'container' && !ce.node.structure &&
          (!ce.node.name || GENERIC_LAYER_NAMES.has(ce.node.name.toLowerCase())) &&
          (ce.node.children || []).length <= 2;
        if (isWrapperCell || isAnonContainer) {
          out.push(...effectiveChildren(cid));
        } else {
          out.push(cid);
        }
      }
      return out;
    }

    function layer(parent, id, label, badge, typeLabel, target, children = [], depth = 1) {
      const row = document.createElement('div');
      row.className = 'layer-item';
      row.setAttribute('role', 'treeitem');
      row.setAttribute('aria-level', String(depth));
      row.style.paddingInlineStart = (6 + (depth - 1) * 12) + 'px';
      const selected = id === selection?.id || String(selectedSection) === id || selectedRegisteredSection === id;
      row.classList.toggle('selected', selected);
      row.classList.toggle('multi-selected', !selected && selectedNodes.has(id));
      row.setAttribute('aria-selected', String(selected || selectedNodes.has(id)));
      const name = button(label, event => {
        if (!target && !canvasDocument) {
          pendingLayer = {id, extend: event.shiftKey};
          return;
        }
        target?.scrollIntoView({block: 'nearest'});
        if (target) select(target, event.shiftKey);
      }, '');
      name.className = 'layer-name';
      name.dataset.v4Layer = id;
      row.dataset.v4LayerId = id;
      row.title = simpleMode ? label : (label + ' (' + id + ')');
      const type = document.createElement('span');
      type.className = 'layer-dot';
      type.textContent = badge;
      type.title = typeLabel;
      type.setAttribute('aria-hidden', 'true');
      row.append(type, name);
      const entry = nodeFor(id);
      if (entry?.parent) {
        row.classList.toggle('is-hidden', entry.node.hidden === true);
        const actions = document.createElement('div');
        actions.className = 'layer-acts';
        const lock = button(entry.node.locked ? '🔒' : '○',
          () => composition('metadata', {node_id: id, locked: !entry.node.locked}, entry.region), 'layer-act');
        lock.setAttribute('aria-label', entry.node.locked ? 'باز کردن قفل لایه' : 'قفل لایه');
        lock.disabled = layerLocked(nodeFor(entry.parent[0]));
        const hide = button(entry.node.hidden ? '◌' : '◉',
          () => composition('metadata', {node_id: id, hidden: !entry.node.hidden}, entry.region), 'layer-act');
        hide.setAttribute('aria-label', entry.node.hidden ? 'نمایش لایه' : 'مخفی کردن لایه');
        hide.disabled = layerLocked(entry);
        actions.append(lock, hide);
        row.append(actions);
      }
      if (entry) {
        const canDragLayer = Boolean(entry.parent && entry.node.type !== 'cell' && !layerLocked(entry));
        if (canDragLayer) {
          row.draggable = true;
          row.dataset.v4LayerDraggable = '1';
          row.addEventListener('dragstart', event => {
            event.stopPropagation();
            dragLayerId = id;
            event.dataTransfer.effectAllowed = 'move';
            event.dataTransfer.setData('text/plain', id);
          });
          row.addEventListener('dragend', () => {
            dragLayerId = null;
            for (const item of tree.querySelectorAll('.drag-over-inside, .drag-over-before, .drag-over-after')) {
              item.classList.remove('drag-over-inside', 'drag-over-before', 'drag-over-after');
            }
          });
        }
        const layerDropSpec = event => {
          if (!dragLayerId || dragLayerId === id || isNodeDescendant(dragLayerId, id) || layerLocked(entry)) return null;
          const dragged = nodeFor(dragLayerId);
          if (!dragged) return null;
          const rect = row.getBoundingClientRect();
          const ratio = rect.height ? (event.clientY - rect.top) / rect.height : 0.5;
          if (!dragged.parent) {
            if (!entry.parent && dragged.region !== entry.region) {
              const plan = rootPlaceRelativeToRegion(dragged.region, entry.region, ratio < 0.5 ? 'before' : 'after', canvasDocument);
              if (plan) return {cls: ratio < 0.5 ? 'drag-over-before' : 'drag-over-after', rootPlan: plan};
            }
            return null;
          }
          if (entry.node.type === 'cell') {
            return {cls: 'drag-over-inside', parentCellId: id, beforeId: null};
          }
          if (entry.node.type === 'container' && entry.node.children?.length && ratio >= 0.25 && ratio <= 0.75) {
            const firstCell = entry.node.children[0];
            if (!layerLocked(nodeFor(firstCell))) {
              return {cls: 'drag-over-inside', parentCellId: firstCell, beforeId: null};
            }
          }
          if (entry.parent && nodeFor(entry.parent[0])?.node.type === 'cell' && !layerLocked(nodeFor(entry.parent[0]))) {
            const siblings = entry.parent[1].children || [];
            const idx = siblings.indexOf(id);
            if (ratio < 0.5) return {cls: 'drag-over-before', parentCellId: entry.parent[0], beforeId: id};
            return {cls: 'drag-over-after', parentCellId: entry.parent[0], beforeId: siblings[idx + 1] || null};
          }
          return null;
        };
        row.addEventListener('dragover', event => {
          const spec = layerDropSpec(event);
          row.classList.remove('drag-over-inside', 'drag-over-before', 'drag-over-after');
          if (!spec) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = 'move';
          row.classList.add(spec.cls);
        });
        row.addEventListener('dragleave', () => {
          row.classList.remove('drag-over-inside', 'drag-over-before', 'drag-over-after');
        });
        row.addEventListener('drop', event => {
          const spec = layerDropSpec(event);
          row.classList.remove('drag-over-inside', 'drag-over-before', 'drag-over-after');
          if (!spec) return;
          event.preventDefault();
          event.stopPropagation();
          const movingId = dragLayerId;
          dragLayerId = null;
          const draggedNode = nodeFor(movingId);
          if (spec.rootPlan && draggedNode) {
            composition('place', spec.rootPlan.payload, draggedNode.region);
            return;
          }
          const payload = {
            node_id: movingId,
            parent_cell_id: spec.parentCellId,
            before_id: spec.beforeId,
          };
          if (draggedNode && draggedNode.region !== entry.region) {
            payload.target_region_id = entry.region;
            composition('move', payload, draggedNode.region);
          } else {
            composition('move', payload, entry.region);
          }
        });
      }
      parent.append(row);
      const visibleChildren = children.filter(cid => nodeMatchesQuery(cid, depth + 1));
      if (visibleChildren.length) {
        const expanded = Boolean(layerSearchQuery) || !collapsedLayers.has(id);
        const toggle = button(expanded ? '▾' : '▸', () => {
          if (collapsedLayers.has(id)) collapsedLayers.delete(id);
          else collapsedLayers.add(id);
          renderPanel();
        }, '');
        toggle.setAttribute('aria-label', expanded ? 'بستن زیرلایه‌ها' : 'باز کردن زیرلایه‌ها');
        toggle.setAttribute('aria-expanded', String(expanded));
        row.setAttribute('aria-expanded', String(expanded));
        row.append(toggle);
        if (expanded) {
          const group = document.createElement('div');
          group.setAttribute('role', 'group');
          parent.append(group);
          for (const child of visibleChildren) addNode(group, child, depth + 1);
        }
      }
    }

    function addNode(parent, id, depth) {
      if (!nodeMatchesQuery(id, depth)) return;
      const target = doc?.querySelector('[data-composition-node="' + CSS.escape(id) + '"]');
      const entry = nodeFor(id);
      if (!entry) return;
      const {label, badge, typeLabel} = semanticLayerLabel(entry, id, depth);
      const kids = effectiveChildren(id);
      const visibleLabel = !simpleMode && entry.node.type === 'cell' ? cellLabel(entry) : label;
      layer(parent, id, visibleLabel, badge, typeLabel, target, kids, depth);
    }

    let number = 0;
    const {items: unifiedItems} = unifiedPageItems(doc);
    const orderedRegionPairs = [];
    const listedRegions = new Set();
    for (const item of unifiedItems) {
      if (item.kind === 'region' && data.regions[item.id] && !listedRegions.has(item.id)) {
        listedRegions.add(item.id);
        orderedRegionPairs.push([item.id, data.regions[item.id]]);
      }
    }
    for (const [rid, grp] of Object.entries(data.regions)) {
      if (!listedRegions.has(rid)) orderedRegionPairs.push([rid, grp]);
    }
    for (const [regionId, group] of orderedRegionPairs) {
      if (data.page !== 'home' && ['home_start', 'home_end'].includes(group.placement)) continue;
      if (layerSearchQuery && !nodeMatchesQuery(group.root, 1)) continue;
      const headerRow = document.createElement('div');
      headerRow.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:6px;margin-top:6px';
      const title = document.createElement('strong');
      const simpleRegions = {shared_header: 'سربرگ فروشگاه', shared_footer: 'پاورقی فروشگاه', unplaced: 'بخش‌های بدون جایگاه'};
      const pLabel = placementLabel(group.placement, doc);
      title.textContent = simpleMode
        ? (simpleRegions[group.placement] || (group.placement?.startsWith('page:') ? 'محتوای صفحه' : (pLabel || 'محتوای صفحه')))
        : ('ترکیب ' + ++number + ' · ' + (pLabel || el('pageSelect').selectedOptions[0]?.textContent || ''));
      headerRow.append(title);
      const rootEntry = nodeFor(group.root);
      if (rootEntry && !layerLocked(rootEntry)) {
        const upPlan = rootMovePlan(rootEntry, 'up', doc);
        const downPlan = rootMovePlan(rootEntry, 'down', doc);
        if (upPlan || downPlan) {
          const acts = document.createElement('div');
          acts.className = 'layer-acts';
          const upBtn = button('↑', () => upPlan && composition('place', upPlan.payload, regionId), 'layer-act');
          upBtn.disabled = !upPlan;
          upBtn.title = upPlan ? ('انتقال بالا: ' + upPlan.label) : 'در بالاترین جایگاه است';
          upBtn.setAttribute('aria-label', upBtn.title);
          const downBtn = button('↓', () => downPlan && composition('place', downPlan.payload, regionId), 'layer-act');
          downBtn.disabled = !downPlan;
          downBtn.title = downPlan ? ('انتقال پایین: ' + downPlan.label) : 'در پایین‌ترین جایگاه است';
          downBtn.setAttribute('aria-label', downBtn.title);
          acts.append(upBtn, downBtn);
          headerRow.append(acts);
        }
      }
      tree.append(headerRow);
      addNode(tree, group.root, 1);
    }
    for (const target of doc?.querySelectorAll('[data-section-id], [data-master-section]') || []) {
      const id = target.dataset.masterSection || target.dataset.sectionId;
      const lbl = target.dataset.sectionLabel || 'بخش';
      if (layerSearchQuery && !lbl.toLowerCase().includes(layerSearchQuery)) continue;
      if (target.dataset.masterSection || /^[1-9]\d*$/.test(id)) layer(tree, id, lbl, '▤', 'بخش', target);
    }
  }

  function select(target, extend = false) {
    if (target?.classList.contains('sfb-composition-unplaced')) {
      target = target.nextElementSibling;
    }
    selectedElement?.classList.remove('rs-selected');
    for (const element of canvasDocument?.querySelectorAll('[data-v42-selected-kind], [data-v42-active-cell]') || []) {
      delete element.dataset.v42SelectedKind;
      delete element.dataset.v42ActiveCell;
    }
    for (const element of selectedNodes.values()) element.classList.remove('rs-multi');
    const entry = nodeFor(target?.dataset.compositionNode);
    if (!extend || !entry?.parent || entry.node.type === 'cell') selectedNodes.clear();
    if (entry && extend && selectedNodes.has(entry.id)) {
      selectedNodes.delete(entry.id);
      target = selectedNodes.values().next().value || null;
    } else if (entry) {
      selectedNodes.set(entry.id, target);
      if (extend) target = selectedNodes.values().next().value;
    }
    selection = nodeFor(target?.dataset.compositionNode);
    if (selection) {
      for (let cur = selection; cur?.parent; cur = nodeFor(cur.parent[0])) {
        collapsedLayers.delete(cur.parent[0]);
      }
    }
    for (const [id, element] of selectedNodes) {
      if (id !== selection?.id) element.classList.add('rs-multi');
    }
    const sectionId = Number(target?.dataset.sectionId);
    selectedSection = !selection && Number.isSafeInteger(sectionId) && sectionId > 0 ? sectionId : null;
    selectedRegisteredSection = !selection && target?.dataset.masterSection || null;
    const hud = el('selectionHud');
    const selected = Boolean(selection || selectedSection || selectedRegisteredSection);
    hud.classList.toggle('visible', selected);
    toolbar.classList.toggle('is-visible', selected);
    selectedElement = selected ? target : null;
    const pageTitle = el('pageSelect').selectedOptions[0]?.textContent || '';
    const caption = selection ? selectionPath(selection) : '';
    const location = selection ? placementLabel(selection.group.placement) : '';
    el('breadcrumbText').textContent = selected
      ? [pageTitle, caption || target.dataset.sectionLabel, location].filter(Boolean).join(' › ')
      : pageTitle;
    if (selected) {
      target.classList.add('rs-selected');
      if (selection) {
        target.dataset.v42SelectedKind = selection.node.type;
        const activeCell = cellEntry(selection);
        if (activeCell && activeCell.id !== selection.id) {
          canvasDocument?.querySelector('[data-composition-node="' + CSS.escape(activeCell.id) + '"]')?.setAttribute('data-v42-active-cell', '');
        }
      }
      for (let entry = selection?.parent; entry; entry = nodeFor(entry[0])?.parent) collapsedLayers.delete(entry[0]);
      positionSelectionHud(target);
      if (selection) {
        const type = selection.node.structure || selection.node.type;
        const name = selection.node.name;
        const defaultLabel = selection.node.type === 'container' && selection.parent ? 'کانتینر تودرتو' : (elements[type]?.[0] || 'عنصر');
        const label = selection.node.type === 'cell' ? cellLabel(selection) : name ? name + ' (' + type + ')' : defaultLabel;
        el('hudTag').textContent = label + (selection.node.locked ? ' 🔒' : '');
      } else {
        el('hudTag').textContent = target.dataset.sectionLabel;
      }
      const kind = selection?.node.type;
      const multi = selectedNodes.size > 1;
      const legacyTools = selectedSection && target.querySelector(':scope > .sfb-rsec-toolbar');
      const locked = selection ? layerLocked(selection) : selectedSection && target.dataset.sectionLocked === '1';
      el('hudEdit').disabled = Boolean(selection && locked);
      el('hudSaveComp').disabled = !selection || multi || kind === 'cell';
      for (const control of sectionTools) control.hidden = !selectedSection;
      el('hudDuplicate').disabled = Boolean(selectedRegisteredSection ||
        (selection && (multi || locked || !selection.parent || kind === 'cell')) ||
        (selectedSection && target.dataset.sectionDuplicable === '0') ||
        legacyTools?.querySelector('[data-cmd="duplicate"]')?.disabled
      );
      el('hudDelete').disabled = multi || kind === 'cell' || Boolean(selectedRegisteredSection || locked ||
        (selectedSection && target.dataset.sectionRemovable === '0') ||
        legacyTools?.querySelector('[data-cmd="remove"], [data-block-remove]')?.disabled);
      const isRootContainer = Boolean(selection && kind === 'container' && !selection.parent);
      const isNestedContainer = Boolean(selection && kind === 'container' && selection.parent);
      const rootUpPlan = isRootContainer ? rootMovePlan(selection, 'up') : null;
      const rootDownPlan = isRootContainer ? rootMovePlan(selection, 'down') : null;
      for (const id of ['hudMoveLeft', 'hudMoveRight', 'hudMoveUp', 'hudMoveDown']) {
        const btn = el(id);
        let disabled = multi || Boolean(selectedRegisteredSection || locked) || kind === 'cell' ||
          Boolean(selectedSection && ['hudMoveLeft', 'hudMoveRight'].includes(id));
        let reason = '';
        if (isRootContainer) {
          if (id === 'hudMoveLeft' || id === 'hudMoveRight') {
            disabled = true;
            reason = 'جابه‌جایی افقی برای کانتینر ریشه کاربرد ندارد';
          } else if (id === 'hudMoveUp') {
            disabled = disabled || !rootUpPlan;
            reason = locked ? 'این کانتینر قفل است' : (rootUpPlan ? ('انتقال به بالا: ' + rootUpPlan.label) : 'در بالاترین جایگاه صفحه است');
          } else if (id === 'hudMoveDown') {
            disabled = disabled || !rootDownPlan;
            reason = locked ? 'این کانتینر قفل است' : (rootDownPlan ? ('انتقال به پایین: ' + rootDownPlan.label) : 'در پایین‌ترین جایگاه صفحه است');
          }
        } else if (isNestedContainer && parentLayout(selection, breakpoint())?.axis !== 'free') {
          disabled = multi || locked;
        }
        btn.disabled = disabled;
        if (reason) btn.title = reason;
      }
      let parentBtn = el('hudSelectParent');
      if (!parentBtn && el('hudLayout')?.parentElement) {
        parentBtn = document.createElement('button');
        parentBtn.id = 'hudSelectParent';
        parentBtn.type = 'button';
        parentBtn.className = 'tb-btn';
        parentBtn.style.cssText = 'font-size:11px;padding:3px 7px;white-space:nowrap';
        parentBtn.addEventListener('click', () => {
          if (!selection?.parent) return;
          const parentEl = canvasDocument?.querySelector('[data-composition-node="' + CSS.escape(selection.parent[0]) + '"]');
          if (parentEl) select(parentEl);
        });
        el('hudLayout').before(parentBtn);
      }
      if (parentBtn) {
        const parentEntry = selection?.parent ? nodeFor(selection.parent[0]) : null;
        parentBtn.style.display = !multi && parentEntry ? '' : 'none';
        if (parentEntry) {
          const pLbl = parentEntry.node.type === 'cell'
            ? cellLabel(parentEntry)
            : (parentEntry.node.name || (parentEntry.parent ? 'کانتینر تودرتو' : 'کانتینر'));
          parentBtn.textContent = '↑ والد: ' + pLbl;
          parentBtn.title = 'انتخاب والد (' + selectionPath(parentEntry) + ')';
          parentBtn.setAttribute('aria-label', 'انتخاب والد: ' + pLbl);
        }
      }
      const resizable = Boolean(
        !multi && !locked && (
          (selection && kind !== 'cell') ||
          selectedSection ||
          selectedRegisteredSection
        )
      );
      for (const handle of hud.querySelectorAll('[data-handle]')) handle.hidden = !resizable;
      el('hudLayout').style.display = !multi && !locked && ['cell', 'container'].includes(kind) ? '' : 'none';
      positionToolbar();
    }
    if (rail === 'layers') renderPanel();
    else if (rail === 'elements') updateInsertionContext();
  }

  function positionSelectionHud(element) {
    const {left, top, width, height} = element.getBoundingClientRect();
    Object.assign(el('selectionHud').style, {
      left: left + 'px', top: top + 'px', width: width + 'px', height: height + 'px',
    });
    el('hudDims').textContent = Math.round(width) + ' × ' + Math.round(height);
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
    const boundLeft = Math.max(viewport.left + 4, frameBox.left + 4);
    const boundRight = Math.min(viewport.right - 4, frameBox.right - 4);
    const availWidth = Math.max(120, boundRight - boundLeft);
    toolbar.style.maxWidth = availWidth + 'px';
    toolbar.classList.toggle('is-compact-artboard', frameBox.width <= 480);
    const tbWidth = Math.min(toolbar.offsetWidth, availWidth);
    const x = Math.max(boundLeft, Math.min(
      left + (width - tbWidth) / 2, boundRight - tbWidth,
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
    return width <= 767 ? 'mobile' : width <= 1023 ? 'tablet' : 'base';
  }

  function inheritedStyle(target, mode) {
    const base = target.node.style || {};
    if (mode === 'base') return {};
    if (mode === 'tablet') return base;
    return {...base, ...(target.node.overrides?.tablet?.style || {})};
  }

  function effectiveHidden(target, mode) {
    const base = Boolean(target.node.hidden);
    if (mode === 'base') return base;
    const tablet = target.node.overrides?.tablet?.hidden ?? base;
    if (mode === 'tablet') return tablet;
    return target.node.overrides?.mobile?.hidden ?? tablet;
  }

  function parentLayout(target, mode) {
    const parent = target?.parent && nodeFor(target.parent[0])?.parent?.[1];
    return parent?.overrides?.[mode]?.layout || parent?.layout;
  }

  function selectedStyle(target, mode) {
    return mode === 'base' ? target.node.style || {} : target.node.overrides?.[mode]?.style || {};
  }

  function field(parent, label, value, options = {}) {
    const row = document.createElement(options.type === 'checkbox' ? 'label' : 'div');
    row.className = options.type === 'checkbox' ? 'field-row field-checkbox' : 'field-col';
    const caption = document.createElement('span');
    caption.className = 'field-label';
    caption.textContent = label;
    const input = document.createElement(options.choices ? 'select' : options.type === 'textarea' ? 'textarea' : 'input');
    input.setAttribute('aria-label', label);
    input.className = options.choices ? 'ui-select' : 'ui-input';
    if (options.choices) {
      for (const [key, name] of options.choices) input.add(new Option(name, key));
    } else if (input.tagName === 'INPUT') {
      input.type = options.type || 'text';
      if (options.type === 'number') {
        input.min = options.min ?? 0;
        input.max = options.max;
      }
    }
    input.value = value ?? '';
    if (options.type === 'checkbox') { input.className = 'ui-checkbox'; row.append(input, caption); }
    else row.append(caption, input);
    parent.append(row);
    return input;
  }

  function sectionColor(parent, item, value) {
    const row = document.createElement('div');
    const custom = typeof value === 'string' && value !== '' && !value.startsWith('token:');
    const mode = field(row, item.label, custom ? 'custom' : value, {
      choices: [['', 'خودکار (پیش‌فرض قالب)'], ...item.palette, ['custom', 'رنگ دلخواه']],
    });
    const color = field(row, item.label + ' · رنگ دلخواه', custom ? value : '#808080', {type: 'color'});
    function update() {
      color.parentElement.hidden = mode.value !== 'custom';
    }
    mode.addEventListener('change', update);
    update();
    parent.append(row);
    return {row, read: () => mode.value === 'custom' ? color.value : mode.value};
  }

  function sectionField(parent, item, value) {
    if (item.type === 'color' && item.palette) return sectionColor(parent, item, value);
    const options = ['choice', 'menu_picker'].includes(item.type) ? {choices: item.choices} :
      item.type === 'integer' ? {type: 'number', min: item.min, max: item.max ?? ''} :
      item.type === 'boolean' ? {type: 'checkbox'} :
      (item.type === 'textarea' || item.type === 'rich_text') ? {type: 'textarea'} : {};
    const input = item.type === 'media'
      ? imagePicker(parent, value, item.label, 'بدون تصویر')
      : field(parent, item.label, value, options);
    if (item.type === 'boolean') input.checked = Boolean(value);
    if (item.required) input.required = true;
    if (item.length && (input.type === 'text' || input.tagName === 'TEXTAREA')) input.maxLength = item.length;
    return {
      row: input.parentElement,
      read() {
        if (input.type === 'checkbox') return input.checked;
        if (item.type === 'media') return input.value ? Number(input.value) : null;
        if (input.type === 'number' && input.value !== '') return input.valueAsNumber;
        return input.value;
      },
    };
  }

  function collectionCreator(onCreated) {
    const row = document.createElement('div');
    const panel = document.createElement('fieldset');
    panel.hidden = true;
    const toggle = button('+ ساخت کالکشن جدید', () => {
      panel.hidden = !panel.hidden;
      toggle.setAttribute('aria-expanded', String(!panel.hidden));
      if (!panel.hidden) {
        name.focus();
        searchProducts();
      }
    }, 'btn-secondary');
    toggle.setAttribute('aria-expanded', 'false');
    const name = field(panel, 'نام کالکشن', '');
    name.maxLength = 150;
    const description = field(panel, 'توضیحات کالکشن (اختیاری)', '', {type: 'textarea'});
    const image = field(panel, 'تصویر کالکشن (اختیاری)', '', {type: 'file'});
    image.accept = 'image/*';
    const query = field(panel, 'جستجوی کالا با نام یا SKU', '');
    const matches = document.createElement('div');
    const selected = document.createElement('ul');
    const status = document.createElement('p');
    status.setAttribute('role', 'status');
    const products = new Map();
    let results = [];
    let request;

    function redraw() {
      selected.replaceChildren(...Array.from(products, ([id, label]) => {
        const li = document.createElement('li');
        li.append(label, button('حذف ' + label, () => {
          products.delete(id);
          redraw();
        }));
        return li;
      }));
      matches.replaceChildren(...results.map(({id, name, sku}) => {
        const label = name + (sku ? ' · ' + sku : '');
        const action = button('انتخاب ' + label, () => {
          products.set(id, label);
          redraw();
        }, 'btn-secondary');
        action.disabled = products.has(id);
        return action;
      }));
    }

    async function searchProducts() {
      request?.abort();
      const controller = new AbortController();
      request = controller;
      const url = new URL(data.urls.collection_create, location.origin);
      url.searchParams.set('q', query.value);
      try {
        const response = await fetch(url, {signal: controller.signal});
        if (!response.ok) throw new Error();
        const payload = await response.json();
        if (controller.signal.aborted) return;
        results = payload.results;
        redraw();
        status.textContent = results.length ? '' : 'کالایی پیدا نشد.';
      } catch {
        if (!controller.signal.aborted) status.textContent = 'خواندن کالاها انجام نشد.';
      }
    }
    let timer;
    query.addEventListener('input', () => {
      request?.abort();
      results = [];
      redraw();
      clearTimeout(timer);
      timer = setTimeout(searchProducts, 200);
    });
    panel.addEventListener('keydown', event => {
      if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault();
    });
    const create = button('ساخت و انتخاب کالکشن', async () => {
      if (!name.value.trim()) {
        status.textContent = 'نام کالکشن را وارد کنید.';
        name.focus();
        return;
      }
      const body = new FormData();
      body.set('name', name.value);
      body.set('description', description.value);
      if (image.files[0]) body.set('image', image.files[0]);
      for (const id of products.keys()) body.append('product_ids', id);
      const form = panel.closest("form");
      form.dataset.creatingCollection = "1";
      panel.disabled = true;
      toggle.disabled = true;
      request?.abort();
      clearTimeout(timer);
      status.textContent = 'در حال ساخت کالکشن…';
      try {
        const response = await fetch(data.urls.collection_create, {
          method: 'POST', headers: {'X-CSRFToken': data.csrf}, body,
        });
        const payload = await response.json();
        if (!response.ok) {
          status.textContent = payload.message || 'ساخت کالکشن انجام نشد.';
          return;
        }
        name.value = description.value = image.value = query.value = '';
        products.clear();
        results = [];
        redraw();
        panel.hidden = true;
        toggle.setAttribute('aria-expanded', 'false');
        onCreated(payload);
      } catch {
        status.textContent = 'ساخت کالکشن انجام نشد.';
      } finally {
        delete form.dataset.creatingCollection;
        panel.disabled = false;
        toggle.disabled = false;
        if (panel.hidden) toggle.focus();
      }
    }, 'btn-primary');
    panel.append(matches, selected, status, create);
    row.append(toggle, panel);
    return row;
  }

  function sectionResourceSource(parent, item) {
    const row = document.createElement('fieldset');
    const legend = document.createElement('legend');
    legend.textContent = item.label;
    row.append(legend);
    const value = item.value;
    const mode = field(row, 'روش انتخاب', value.mode, {choices: [['auto', 'خودکار'], ['manual', 'دستی']]});
    const rule = field(row, 'قاعدهٔ انتخاب خودکار', value.auto_rule || item.choices[0][0], {choices: item.choices});
    const references = {by_category: 'category', by_brand: 'brand', by_collection: 'collection'};
    const labels = new Map();
    const selected = [...value.manual_ids];
    const sources = new Map(value.auto_rule && value.auto_parameters.source_id
      ? [[value.auto_rule, value.auto_parameters.source_id]] : []);
    const picker = document.createElement('div');
    const query = field(picker, 'جستجوی منبع', '');
    const choice = field(picker, 'نتایج جستجو', '', {choices: [['', 'انتخاب کنید']]});
    const list = document.createElement('ol');
    const alert = document.createElement('p');
    alert.setAttribute('role', 'status');
    let timer;
    let generation = 0;
    let request;

    function redraw() {
      const manual = mode.value === 'manual';
      const ids = manual ? selected : [sources.get(rule.value)].filter(Boolean);
      list.replaceChildren(...ids.map((id, index) => {
        const entry = document.createElement('li');
        entry.append(labels.get(id) || String(id));
        if (manual) {
          for (const [label, offset] of [['انتقال به بالا', -1], ['انتقال به پایین', 1]]) {
            const move = button(label, () => {
              [selected[index], selected[index + offset]] = [selected[index + offset], selected[index]];
              redraw();
            });
            move.disabled = index + offset < 0 || index + offset >= ids.length;
            entry.append(move);
          }
        }
        entry.append(button('حذف انتخاب', () => {
          if (manual) selected.splice(index, 1);
          else sources.delete(rule.value);
          redraw();
        }));
        return entry;
      }));
      add.disabled = !choice.value || (manual && ids.length >= item.max);
    }

    async function search() {
      request?.abort();
      const ticket = ++generation;
      const kind = mode.value === 'manual' ? value.kind : references[rule.value];
      rule.parentElement.hidden = mode.value !== 'auto';
      rule.parentElement.style.display = rule.parentElement.hidden ? 'none' : '';
      picker.hidden = !kind;
      if (!kind || !row.isConnected) return;
      request = new AbortController();
      const url = new URL(item.url, location.origin);
      url.searchParams.set('format', 'v4');
      url.searchParams.set('kind', kind);
      url.searchParams.set('q', query.value);
      const ids = mode.value === 'manual' ? selected : [sources.get(rule.value)].filter(Boolean);
      for (const id of ids) url.searchParams.append('selected', id);
      alert.textContent = 'در حال خواندن…';
      try {
        const response = await fetch(url, {signal: request.signal});
        if (!response.ok) throw new Error();
        const results = await response.json();
        if (ticket !== generation || !row.isConnected) return;
        labels.clear();
        for (const entry of [...results.results, ...results.selected]) labels.set(entry.id, entry.label);
        choice.replaceChildren(new Option('انتخاب کنید', ''), ...results.results.map(entry => new Option(entry.label, entry.id)));
        alert.textContent = results.results.length ? '' : 'نتیجه‌ای پیدا نشد.';
        redraw();
      } catch (error) {
        if (ticket === generation && error.name !== 'AbortError') alert.textContent = 'خواندن منابع انجام نشد.';
      }
    }

    const add = button('ثبت انتخاب', () => {
      const id = Number(choice.value);
      if (!id) return;
      if (mode.value === 'manual') {
        if (selected.length < item.max && !selected.includes(id)) selected.push(id);
      } else sources.set(rule.value, id);
      redraw();
    });
    choice.addEventListener('change', redraw);
    function resetSearchResults() {
      clearTimeout(timer);
      request?.abort();
      generation++;
      choice.replaceChildren(new Option('انتخاب کنید', ''));
      alert.textContent = '';
      redraw();
    }
    query.addEventListener('input', () => {
      resetSearchResults();
      timer = setTimeout(search, 200);
    });
    for (const control of [mode, rule]) control.addEventListener('change', () => {
      query.value = '';
      resetSearchResults();
      search();
    });
    picker.append(add, alert, list);
    row.append(picker);
    if (data.urls.collection_create && (value.kind === 'collection' || value.kind === 'product')) {
      const creator = collectionCreator(({id, label}) => {
        if (value.kind === 'collection') {
          mode.value = 'manual';
          selected.push(id);
        } else {
          mode.value = 'auto';
          rule.value = 'by_collection';
          sources.set(rule.value, id);
        }
        labels.set(id, label);
        query.value = '';
        resetSearchResults();
        redraw();
        search();
        updateCreator();
      });
      const updateCreator = () => {
        creator.hidden = value.kind === 'product' && mode.value === 'manual' ||
          value.kind === 'collection' && selected.length >= item.max;
      };
      row.addEventListener('change', updateCreator);
      row.addEventListener('click', updateCreator);
      row.append(creator);
      updateCreator();
    }
    parent.append(row);
    redraw();
    queueMicrotask(search);
    return {
      row,
      valid() {
        return mode.value === 'manual' ? selected.length > 0 : !references[rule.value] || sources.has(rule.value);
      },
      read() {
        const manual = mode.value === 'manual';
        const source = sources.get(rule.value);
        return {
          kind: value.kind, mode: mode.value, auto_rule: manual ? null : rule.value,
          auto_parameters: !manual && references[rule.value] && source ? {source_id: source} : {},
          manual_ids: manual ? [...selected] : [],
        };
      },
    };
  }

  function sectionRepeater(parent, item) {
    const row = document.createElement('fieldset');
    const label = document.createElement('legend');
    label.textContent = item.label;
    const list = document.createElement('div');
    const readers = new Map();
    const updateButtons = () => {
      const rows = [...list.children];
      add.disabled = item.max !== null && rows.length >= item.max;
      rows.forEach((entry, index) => {
        entry.querySelector('[data-move-up]').disabled = index === 0;
        entry.querySelector('[data-move-down]').disabled = index === rows.length - 1;
        entry.querySelector('[data-remove]').disabled = rows.length <= (item.min ?? 0);
      });
    };
    const appendRow = (values = {}) => {
      const entry = document.createElement('div');
      entry.className = 'insp-section-body';
      const fields = item.items.map(field => [
        field.key, sectionField(entry, field, Object.hasOwn(values, field.key) ? values[field.key] : field.value),
      ]);
      readers.set(entry, () => Object.fromEntries(fields.map(([key, control]) => [key, control.read()])));
      const up = button('انتقال به بالا', () => {
        const previous = entry.previousElementSibling;
        if (previous) list.insertBefore(entry, previous);
        updateButtons();
      });
      up.dataset.moveUp = '';
      const down = button('انتقال به پایین', () => {
        const next = entry.nextElementSibling;
        if (next) list.insertBefore(next, entry);
        updateButtons();
      });
      down.dataset.moveDown = '';
      const remove = button('حذف ردیف', () => {
        readers.delete(entry);
        entry.remove();
        updateButtons();
      });
      remove.dataset.remove = '';
      entry.append(up, down, remove);
      list.append(entry);
      updateButtons();
    };
    const add = button('افزودن ردیف', () => appendRow());
    row.append(label, list, add);
    parent.append(row);
    for (const value of item.value || []) appendRow(value);
    updateButtons();
    return {row, read: () => [...list.children].map(entry => readers.get(entry)())};
  }

  function sectionDesign(parent, item) {
    const row = document.createElement('fieldset');
    const label = document.createElement('legend');
    label.textContent = item.label;
    row.append(label);
    const controls = new Map();
    for (const group of item.groups) {
      const section = document.createElement('details');
      const heading = document.createElement('summary');
      heading.textContent = group.label;
      section.append(heading);
      for (const prop of group.properties) {
        const type = prop.kind === 'int' ? 'integer' : prop.kind;
        const editor = sectionField(section, {...prop, type, palette: item.palette}, item.value?.[prop.key]);
        if (prop.hint) editor.row.title = prop.hint;
        controls.set(prop.key, {prop, ...editor});
      }
      row.append(section);
    }
    parent.append(row);
    return {
      row,
      display(mode, background) {
        const bleed = background?.bleed ?? item.bleed;
        for (const {prop, row: control} of controls.values()) {
          control.hidden = (bleed && prop.box) || (prop.modes.length > 0 && !prop.modes.includes(mode));
          control.style.display = control.hidden ? 'none' : '';
        }
      },
      read() {
        const value = {...item.value};
        for (const [key, {read}] of controls) {
          const selected = read();
          if (selected === '') delete value[key];
          else value[key] = selected;
        }
        return value;
      },
    };
  }

  function sectionCompound(parent, item, value, fields, project, conditions = () => true) {
    const row = document.createElement('fieldset');
    const label = document.createElement('legend');
    label.textContent = item.label;
    row.append(label);
    const controls = fields.map(field => [field.key, sectionField(row, field, value[field.key])]);
    const read = () => Object.fromEntries(controls.map(([key, control]) => [key, control.read()]));
    function update() {
      const current = read();
      for (const [key, control] of controls) control.row.style.display = conditions(key, current) ? '' : 'none';
    }
    row.addEventListener('change', update);
    update();
    parent.append(row);
    return {row, read: () => project(read())};
  }

  const sectionChoice = (key, label, choices) => ({key, label, choices, type: 'choice'});

  function sectionTypography(parent, item) {
    return sectionCompound(parent, item, item.value?.typography || {}, [
      {key: 'enabled', label: 'تایپوگرافی مستقل', type: 'boolean'},
      sectionChoice('font', 'قلم بخش', [['', 'قلم سراسری'], ...item.fonts.map(font => [font, font])]),
      sectionChoice('type_scale', 'اندازه تایپوگرافی', [['', 'اندازه سراسری'], ...item.scales]),
    ], ({enabled, font, type_scale}) => ({
      typography: {enabled, ...(enabled && font ? {font} : {}), ...(enabled && type_scale ? {type_scale} : {})},
    }), (key, current) => key === 'enabled' || current.enabled);
  }

  function sectionBackground(parent, item) {
    const preset = {mode: 'theme', image_fit: 'cover', image_position_x: 'center', image_position_y: 'center'};
    return sectionCompound(parent, item, {...preset, ...item.value}, [
      sectionChoice('mode', 'نوع پس‌زمینه', item.modes),
      {key: 'color', label: 'رنگ پس‌زمینه', type: 'color'},
      sectionChoice('palette_role', 'رنگ از پالت', [['', 'پیش‌فرض'], ...item.roles]),
      sectionChoice('pattern_slug', 'الگو', [['', 'بدون الگو'], ...item.patterns]),
      {key: 'media_asset_id', label: 'تصویر پس‌زمینه', type: 'media'},
      sectionChoice('image_fit', 'اندازه تصویر', [['cover', 'پوشش کامل'], ['contain', 'نمایش کامل']]),
      sectionChoice('image_position_x', 'موقعیت افقی تصویر', [['left', 'چپ'], ['center', 'وسط'], ['right', 'راست']]),
      sectionChoice('image_position_y', 'موقعیت عمودی تصویر', [['top', 'بالا'], ['center', 'وسط'], ['bottom', 'پایین']]),
      {key: 'overlay_color', label: 'رنگ پوشش تصویر', type: 'color'},
      {key: 'overlay_opacity', label: 'درصد پوشش تصویر', type: 'integer', min: 0, max: 100},
      {key: 'bleed', label: 'پس‌زمینه تمام‌عرض', type: 'boolean'},
    ], value => value, (key, {mode}) => {
      if (key === 'mode') return true;
      if (key === 'color') return ['color', 'pattern'].includes(mode);
      if (key === 'palette_role') return ['palette', 'palette_pattern'].includes(mode);
      if (key === 'pattern_slug') return ['pattern', 'palette_pattern'].includes(mode);
      if (key === 'bleed') return !['theme', 'surface'].includes(mode);
      return mode === 'image';
    });
  }

  function sectionSettingsTabs(tabBar, form, inspector, extraTabs = []) {
    tabBar.replaceChildren();
    tabBar.setAttribute('role', 'tablist');
    tabBar.setAttribute('aria-label', 'تنظیمات بخش');
    const groups = new Map();
    function select(key) {
      for (const [tabKey, {control, pane}] of groups) {
        const active = tabKey === key;
        pane.hidden = !active;
        control.classList.toggle('active', active);
        control.setAttribute('aria-selected', String(active));
        control.tabIndex = active ? 0 : -1;
      }
    }
    const orderedEntries = [
      ...Object.entries(inspector.tabs || {}).filter(([key]) => inspector.fields.some(item => item.tab === key)),
      ...extraTabs.filter(([key]) => !Object.hasOwn(inspector.tabs || {}, key)),
    ];
    for (const [key, label] of orderedEntries) {
      const pane = document.createElement('section');
      pane.id = 'v4-section-settings-' + key;
      pane.className = 'insp-section';
      pane.setAttribute('role', 'tabpanel');
      const head = document.createElement('div');
      head.className = 'insp-section-head';
      head.textContent = label;
      const body = document.createElement('div');
      body.className = 'insp-section-body';
      pane.append(head, body);
      const control = button(label, () => select(key), '');
      control.id = pane.id + '-tab';
      control.setAttribute('role', 'tab');
      control.setAttribute('aria-controls', pane.id);
      pane.setAttribute('aria-labelledby', control.id);
      groups.set(key, {control, pane, body});
      tabBar.append(control);
      form.append(pane);
    }
    tabBar.hidden = !groups.size;
    if (groups.size) select(groups.keys().next().value);
    tabBar.onkeydown = event => {
      const keys = [...groups.keys()];
      const index = keys.findIndex(key => groups.get(key).control === event.target);
      if (index < 0) return;
      const delta = {ArrowRight: 1, ArrowLeft: -1}[event.key];
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? keys.length - 1 :
        delta === undefined ? null :
          (index + (getComputedStyle(tabBar).direction === 'rtl' ? -delta : delta) + keys.length) % keys.length;
      if (next === null) return;
      event.preventDefault();
      select(keys[next]);
      groups.get(keys[next]).control.focus();
    };
    return {pane: key => groups.get(key)?.body || form, select, has: key => groups.has(key)};
  }

  async function editSection(section, registered = false) {
    try {
      const path = registered ? data.urls.canvas : data.inspector_base.replace(/0\/inspector\/$/, section + '/inspector/');
      const url = new URL(path, location.origin);
      if (registered) url.searchParams.set('registered_section', section);
      else url.searchParams.set('format', 'v4');
      const response = await fetch(url);
      if (!response.ok || !response.headers.get('Content-Type')?.includes('application/json')) {
        status.textContent = 'تنظیمات این نوع بخش هنوز در این پنل در دسترس نیست.';
        return;
      }
      const inspector = await response.json();
      if (section !== (registered ? selectedRegisteredSection : selectedSection)) return;
      const professional = document.documentElement.dataset.studioMode !== 'simple';
      const editorEl = el('elementEditor');
      editorEl.querySelector('[data-v4-write-error]')?.remove();
      el('inspectorTitle').textContent = inspector.label || 'تنظیمات بخش';
      const tabBar = el('elementEditorTabs');
      const form = document.createElement('form');
      form.noValidate = true;
      form.style.cssText = 'display:flex;flex-direction:column;gap:10px;';
      const extraTabs = professional ? [['v4_layout_size', 'چیدمان و ابعاد']] : [];
      const tabs = sectionSettingsTabs(tabBar, form, inspector, extraTabs);
      const controls = new Map(inspector.fields.map(item => {
        const specialised = {
          repeater: sectionRepeater, design: sectionDesign,
          appearance_override: sectionTypography, background: sectionBackground, resource_source: sectionResourceSource,
        }[item.type];
        const pane = tabs.pane(item.tab);
        const editor = specialised ? specialised(pane, item) : sectionField(pane, item, item.value);
        return [item.key, {item, ...editor, initial: JSON.stringify(editor.read())}];
      }));

      // Native V4 per-breakpoint numeric sizing controls for commercial/registered sections in Professional mode
      let sizeState = null;
      if (professional && selectedElement) {
        const activeBp = breakpoint();
        const bpLabel = {base: 'دسکتاپ', tablet: 'تبلت', mobile: 'موبایل'}[activeBp] || 'دسکتاپ';
        const readDatasetNum = keys => {
          for (const key of keys) {
            const raw = selectedElement.dataset[key];
            if (raw !== undefined && raw !== '') {
              const parsed = Number(raw);
              if (Number.isFinite(parsed)) return parsed;
            }
          }
          return null;
        };
        const readDatasetStr = keys => {
          for (const key of keys) {
            const raw = selectedElement.dataset[key];
            if (raw) return raw;
          }
          return '';
        };
        const widthKeys = activeBp === 'mobile'
          ? ['sectionWidthPctMobile', 'sectionWidthPctTablet', 'sectionWidthPct']
          : activeBp === 'tablet'
            ? ['sectionWidthPctTablet', 'sectionWidthPct']
            : ['sectionWidthPct'];
        const heightKeys = activeBp === 'mobile'
          ? ['sectionMinHeightMobile', 'sectionMinHeightTablet', 'sectionMinHeight']
          : activeBp === 'tablet'
            ? ['sectionMinHeightTablet', 'sectionMinHeight']
            : ['sectionMinHeight'];
        const alignKeys = activeBp === 'mobile'
          ? ['sectionWidthAlignMobile', 'sectionWidthAlignTablet', 'sectionWidthAlign']
          : activeBp === 'tablet'
            ? ['sectionWidthAlignTablet', 'sectionWidthAlign']
            : ['sectionWidthAlign'];
        const initWidth = readDatasetNum(widthKeys);
        const initHeight = readDatasetNum(heightKeys);
        const initAlign = readDatasetStr(alignKeys);
        const sizePane = tabs.pane('v4_layout_size');
        const bpNote = document.createElement('div');
        bpNote.className = 'muted';
        bpNote.dataset.resizeBreakpoint = activeBp;
        bpNote.style.marginBottom = '8px';
        bpNote.textContent = 'نمای فعال برای تغییر اندازه: ' + bpLabel;
        sizePane.append(bpNote);
        const sizeGrid = document.createElement('div');
        sizeGrid.className = 'field-grid-2';
        sizePane.append(sizeGrid);
        const widthMode = field(sizeGrid, 'حالت عرض', initWidth && initWidth < 100 ? 'percent' : 'fill', {
          choices: [['fill', 'پر کردن عرض (۱۰۰٪ / Fill)'], ['percent', 'عرض نسبی (۳۰ تا ۱۰۰٪)']],
        });
        const widthPct = field(sizeGrid, 'عرض بخش (۳۰ تا ۱۰۰٪)', initWidth || 100, {type: 'number', min: 30, max: 100});
        const widthAlign = field(sizeGrid, 'تراز افقی بخش', initAlign || 'center', {
          choices: [['start', 'راست'], ['center', 'وسط'], ['end', 'چپ']],
        });
        const heightMode = field(sizeGrid, 'حالت ارتفاع', initHeight && initHeight > 0 ? 'min' : 'auto', {
          choices: [['auto', 'خودکار (بر اساس محتوا / Auto)'], ['min', 'حداقل ارتفاع (Min-Height px)']],
        });
        const minHeight = field(sizeGrid, 'حداقل ارتفاع (۴۰ تا ۱۶۰۰ px)', initHeight || Math.max(40, Math.round(selectedElement.offsetHeight)), {
          type: 'number', min: 40, max: 1600,
        });
        const heightHint = document.createElement('p');
        heightHint.className = 'muted';
        heightHint.style.margin = '6px 0 0';
        heightHint.textContent = 'ارتفاع تنظیم‌شده به عنوان حداقل ارتفاع (min-height) عمل می‌کند و با افزایش محتوا، بخش بدون برش رشد می‌کند.';
        sizePane.append(heightHint);
        const syncSizeInputs = () => {
          const customW = widthMode.value === 'percent';
          widthPct.disabled = !customW;
          widthAlign.disabled = !customW;
          const hasMinH = heightMode.value === 'min';
          minHeight.disabled = !hasMinH;
        };
        widthMode.addEventListener('change', syncSizeInputs);
        heightMode.addEventListener('change', syncSizeInputs);
        syncSizeInputs();
        sizeState = {
          breakpoint: activeBp,
          initWidth: initWidth && initWidth < 100 ? initWidth : 100,
          initHeight: initHeight && initHeight > 0 ? initHeight : 0,
          initAlign: initAlign || 'center',
          widthMode, widthPct, widthAlign, heightMode, minHeight,
        };
      }

      function updateVisibility() {
        const effective = new Map();
        function resolve(key, trail) {
          if (effective.has(key)) return effective.get(key);
          const control = controls.get(key);
          if (!control || trail.includes(key)) return '';
          const {item, row, read} = control;
          const rules = item.visible_when || [];
          const visible = rules.every(([source, allowed]) => {
            if (!controls.has(source)) return !item.hidden;
            return allowed.includes(String(resolve(source, [...trail, key])));
          });
          row.style.display = visible ? '' : 'none';
          const value = visible ? read() : '';
          effective.set(key, value);
          return value;
        }
        for (const key of controls.keys()) resolve(key, []);
        for (const control of controls.values()) control.display?.(effective.get('display_mode'), effective.get('background'));
      }
      form.addEventListener('change', updateVisibility);
      updateVisibility();
      if (inspector.media_url) {
        const mediaWrap = document.createElement('div');
        mediaWrap.className = 'field-row';
        mediaWrap.style.marginTop = '6px';
        const media = document.createElement('a');
        media.className = 'btn btn-secondary';
        media.textContent = 'مدیریت رسانه‌های بخش';
        media.href = inspector.media_url;
        media.target = '_blank';
        media.rel = 'noopener noreferrer';
        mediaWrap.append(media);
        form.append(mediaWrap);
      }
      el('inspectorBody').replaceChildren(form);
      const doneBtn = el('doneElementEditor');
      doneBtn.style.display = (controls.size || sizeState) ? '' : 'none';
      doneBtn.textContent = 'ذخیره در پیش‌نویس';
      doneBtn.onclick = () => form.requestSubmit();
      form.addEventListener('submit', async event => {
        event.preventDefault();
        if (form.dataset.creatingCollection) return;
        const patch = {};
        let refreshSection = false;
        for (const {item, row, read, initial, valid} of controls.values()) {
          if (row.style.display === 'none') continue;
          const value = read();
          if (JSON.stringify(value) === initial) continue;
          const invalid = [...row.querySelectorAll(':invalid')].find(
            input => !input.closest('[hidden]:not([role="tabpanel"]), [style*="display: none"]'),
          );
          if (invalid) {
            tabs.select(item.tab);
            if (invalid.closest('details')) invalid.closest('details').open = true;
            invalid.reportValidity();
            return;
          }
          if (valid && !valid()) {
            tabs.select(item.tab);
            reportWriteError(item.label + ' · یک منبع معتبر انتخاب کنید.');
            return;
          }
          patch[item.key] = value;
          refreshSection ||= item.type === 'resource_source' || item.type === 'media' ||
            item.items?.some(field => field.type === 'media') ||
            (item.type === 'background' && (value.mode === 'image' || JSON.parse(initial).mode === 'image'));
        }
        const resizePayload = {};
        if (sizeState) {
          for (const input of [sizeState.widthPct, sizeState.minHeight]) {
            if (!input.disabled && !input.checkValidity()) {
              tabs.select('v4_layout_size');
              input.reportValidity();
              return;
            }
          }
          const nextW = sizeState.widthMode.value === 'percent'
            ? Math.max(30, Math.min(100, Math.round(Number(sizeState.widthPct.value) || 100)))
            : 100;
          const nextH = sizeState.heightMode.value === 'min'
            ? Math.max(40, Math.min(1600, Math.round(Number(sizeState.minHeight.value) || 40)))
            : 0;
          const nextAlign = nextW < 100 ? (sizeState.widthAlign.value || 'center') : 'center';
          const isBaseBp = !sizeState.breakpoint || sizeState.breakpoint === 'base';
          if (nextW !== sizeState.initWidth) resizePayload.width = (isBaseBp && nextW === 100) ? null : nextW;
          if (nextH !== sizeState.initHeight) resizePayload.height = (isBaseBp && nextH === 0) ? null : nextH;
          if (nextW < 100 && nextAlign !== sizeState.initAlign) resizePayload.align = nextAlign;
        }
        const hasPatch = Object.keys(patch).length > 0;
        const hasResize = Object.keys(resizePayload).length > 0;
        const bpResizePayload = hasResize ? {...resizePayload, breakpoint: sizeState.breakpoint} : null;
        if (hasPatch && hasResize) {
          await mutate(
            registered
              ? {type: 'registered_section.update_settings', slot: section, patch, resize: bpResizePayload}
              : {type: 'section.update_settings', section_id: section, patch, resize: bpResizePayload},
            {refreshSection: true},
          );
        } else if (hasPatch) {
          await mutate(
            registered
              ? {type: 'registered_section.update_settings', slot: section, patch}
              : {type: 'section.update_settings', section_id: section, patch},
            {refreshSection},
          );
        } else if (hasResize) {
          await mutate(
            registered
              ? {type: 'registered_section.resize', slot: section, ...bpResizePayload}
              : {type: 'section.resize', section_id: Number(section), ...bpResizePayload},
            {refreshSection: true},
          );
        }
        if (!hasPatch && !hasResize) {
          el('closeElementEditor').click();
        }
      });
      editorEl.classList.add('open');
      el('closeElementEditor').focus();
    } catch {
      status.textContent = 'خواندن تنظیمات بخش ناموفق بود.';
    }
  }

  function editSelection() {
    const target = selection;
    if (!target) {
      if (selectedRegisteredSection) editSection(selectedRegisteredSection, true);
      else if (selectedSection) editSection(selectedSection);
      return;
    }
    if (selectedNodes.size > 1) {
      const members = [...selectedNodes.keys()].map(nodeFor);
      const parent = members[0]?.parent?.[0];
      const sameParent = parent && members.every(member =>
        member?.region === target.region && member.parent?.[0] === parent && !layerLocked(member));
      const group = button('گروه‌بندی عناصر انتخاب‌شده (Group)', () => {
        composition('group', {parent_cell_id: parent, node_ids: [...selectedNodes.keys()]}, target.region);
      }, 'btn-primary');
      group.disabled = !sameParent;
      el('inspectorTitle').textContent = 'انتخاب چندگانه (' + members.length + ' عنصر)';
      el('elementEditorTabs').replaceChildren();
      el('inspectorBody').replaceChildren(group);
      el('doneElementEditor').style.display = 'none';
      el('elementEditor').classList.add('open');
      el('closeElementEditor').focus();
      return;
    }
    function analyzeSafeMobileRepair(entry) {
      const regionObj = (entry.group || data.regions?.[entry.region]);
      const nodesMap = regionObj?.nodes || {};
      const issues = [];
      const visited = new Set();

      function inspectNode(nodeId, parentContainerId) {
        if (!nodeId || visited.has(nodeId)) return;
        visited.add(nodeId);
        const n = nodesMap[nodeId] || (nodeId === entry.id ? entry.node : null);
        if (!n) return;
        const fakeEntry = {id: nodeId, node: n, region: entry.region};
        const elemTitle = semanticLayerLabel(fakeEntry, nodeId, 2).label;
        const baseSt = n.style || {};
        const tabSt = n.overrides?.tablet?.style || {};
        const mobSt = n.overrides?.mobile?.style || {};
        const effMobSt = {...baseSt, ...tabSt, ...mobSt};

        // 1. Optional empty layout cell removal (only when container has non-empty sibling cells)
        if (n.type === 'cell') {
          const kids = n.children || [];
          if (kids.length === 0 && parentContainerId && nodesMap[parentContainerId]) {
            const parentNode = nodesMap[parentContainerId];
            const siblings = parentNode.children || [];
            const hasNonEmptySibling = siblings.some(cid => cid !== nodeId && (nodesMap[cid]?.children || []).length > 0);
            if (siblings.length > 1 && hasNonEmptySibling) {
              issues.push({
                id: nodeId + ':remove_empty_cell',
                nodeId,
                containerId: parentContainerId,
                elementLabel: elemTitle,
                key: 'remove_empty_cell',
                scopeLabel: 'اختیاری · حذف سلول خالی',
                label: 'سلول چیدمان خالی',
                before: 'سلول بدون محتوا',
                after: 'حذف سلول خالی',
                defaultChecked: false,
                action: {type: 'composition.remove_cell', container_id: parentContainerId, cell_id: nodeId},
              });
            }
          }
          for (const cid of kids) inspectNode(cid, null);
          return;
        }

        // 2. Conflicting grid_columns vs non-uniform layout.tracks weights
        if (n.type === 'container') {
          const cols = baseSt.grid_columns;
          const tracks = n.layout?.tracks || [];
          if (typeof cols === 'number' && cols >= 2 && n.layout?.axis === 'inline' && tracks.length === cols) {
            const weights = tracks.map(t => Number(t.weight) || 0);
            const maxW = Math.max(...weights);
            const minW = Math.min(...weights);
            if (minW > 0 && (maxW - minW) >= 1500) {
              const pct = weights.map(w => Math.round(w / 100) + '%').join(' / ');
              const eqPct = Math.round(100 / cols) + '%';
              issues.push({
                id: nodeId + ':tracks_conflict',
                nodeId,
                elementLabel: elemTitle,
                key: 'tracks_conflict',
                scopeLabel: 'دسکتاپ · هماهنگی ستون‌ها',
                label: 'تعارض وزن ستون‌ها با تعداد ستون‌های شبکه',
                before: pct + ' (در شبکه ' + cols + ' ستونه)',
                after: Array(cols).fill(eqPct).join(' / ') + ' (هم‌تراز)',
                defaultChecked: true,
                action: {type: 'composition.equalize_tracks', container_id: nodeId, breakpoint: 'base'},
              });
            }
          }
        }

        // 3. Fixed width checks
        if (n.type === 'container' && baseSt.width?.mode === 'fixed' && Number(baseSt.width.px) >= 720) {
          issues.push({
            id: nodeId + ':base_width',
            nodeId,
            elementLabel: elemTitle,
            key: 'width',
            scopeLabel: 'همه نمایشگرها',
            label: 'عرض ثابت بخش',
            before: baseSt.width.px + 'px',
            after: 'تمام‌عرض (Fill)',
            defaultChecked: true,
            stylePatch: {breakpoint: 'base', field: 'width', value: {mode: 'fill'}},
          });
        } else if (n.type === 'image' && baseSt.width?.mode === 'fixed' && Number(baseSt.width.px) > 320) {
          issues.push({
            id: nodeId + ':image_width',
            nodeId,
            elementLabel: elemTitle,
            key: 'width',
            scopeLabel: 'همه نمایشگرها',
            label: 'عرض ثابت تصویر',
            before: baseSt.width.px + 'px',
            after: 'تمام‌عرض واکنش‌گرا (Fill)',
            defaultChecked: true,
            stylePatch: {breakpoint: 'base', field: 'width', value: {mode: 'fill'}},
          });
        } else {
          const effW = effMobSt.width;
          if (effW && effW.mode === 'fixed' && Number(effW.px) > 320) {
            issues.push({
              id: nodeId + ':mob_width',
              nodeId,
              elementLabel: elemTitle,
              key: 'width',
              scopeLabel: 'نمای موبایل',
              label: 'عرض ثابت در موبایل',
              before: effW.px + 'px',
              after: 'تمام‌عرض (Fill)',
              defaultChecked: true,
              stylePatch: {breakpoint: 'mobile', field: 'width', value: {mode: 'fill'}},
            });
          }
        }

        // 4. Excessive fixed height checks (content containers >= 180px, buttons/CTAs >= 80px)
        if (n.type === 'button' && baseSt.height?.mode === 'fixed' && Number(baseSt.height.px) >= 80) {
          issues.push({
            id: nodeId + ':button_height',
            nodeId,
            elementLabel: elemTitle,
            key: 'height',
            scopeLabel: 'همه نمایشگرها',
            label: 'ارتفاع ثابت غیرمتناسب دکمه',
            before: baseSt.height.px + 'px',
            after: 'خودکار متناسب با متن (Auto)',
            defaultChecked: true,
            stylePatch: {breakpoint: 'base', field: 'height', value: {mode: 'hug'}},
          });
        } else if (n.type === 'container' && baseSt.height?.mode === 'fixed' && Number(baseSt.height.px) >= 180) {
          issues.push({
            id: nodeId + ':container_height',
            nodeId,
            elementLabel: elemTitle,
            key: 'height',
            scopeLabel: 'همه نمایشگرها',
            label: 'ارتفاع ثابت ظرف محتوا',
            before: baseSt.height.px + 'px',
            after: 'خودکار متناسب با محتوا (Auto)',
            defaultChecked: true,
            stylePatch: {breakpoint: 'base', field: 'height', value: {mode: 'hug'}},
          });
        } else {
          const effH = effMobSt.height;
          if (effH && ((effH.mode === 'fixed' && Number(effH.px) >= 180) || Number(effH.min_px) >= 180)) {
            issues.push({
              id: nodeId + ':mob_height',
              nodeId,
              elementLabel: elemTitle,
              key: 'height',
              scopeLabel: 'نمای موبایل',
              label: 'ارتفاع ثابت/حداقل در موبایل',
              before: (effH.px || effH.min_px) + 'px',
              after: 'خودکار متناسب با محتوا (Auto)',
              defaultChecked: true,
              stylePatch: {breakpoint: 'mobile', field: 'height', value: {mode: 'hug'}},
            });
          }
        }

        // 5. Single-line nowrap text on mobile
        if (effMobSt.white_space === 'nowrap') {
          issues.push({
            id: nodeId + ':white_space',
            nodeId,
            elementLabel: elemTitle,
            key: 'white_space',
            scopeLabel: 'نمای موبایل',
            label: 'پیچش متن در موبایل',
            before: 'تک‌خطی (nowrap)',
            after: 'شکست خودکار خط (normal)',
            defaultChecked: true,
            stylePatch: {breakpoint: 'mobile', field: 'white_space', value: 'normal'},
          });
        }

        // 6. Excessive horizontal padding on mobile (supports scalar padding_px and list padding_edges)
        if (typeof effMobSt.padding_px === 'number' && effMobSt.padding_px > 24) {
          issues.push({
            id: nodeId + ':padding_px',
            nodeId,
            elementLabel: elemTitle,
            key: 'padding_px',
            scopeLabel: 'نمای موبایل',
            label: 'فاصله داخلی افقی در موبایل',
            before: effMobSt.padding_px + 'px',
            after: '16px',
            defaultChecked: true,
            stylePatch: {breakpoint: 'mobile', field: 'padding_px', value: 16},
          });
        } else if (Array.isArray(effMobSt.padding_edges) && effMobSt.padding_edges.length === 4 && (effMobSt.padding_edges[1] > 24 || effMobSt.padding_edges[3] > 24)) {
          const [pt, pr, pb, pl] = effMobSt.padding_edges;
          issues.push({
            id: nodeId + ':padding_edges',
            nodeId,
            elementLabel: elemTitle,
            key: 'padding_edges',
            scopeLabel: 'نمای موبایل',
            label: 'فاصله داخلی افقی در موبایل',
            before: pr + 'px / ' + pl + 'px',
            after: '16px / 16px',
            defaultChecked: true,
            stylePatch: {breakpoint: 'mobile', field: 'padding_edges', value: [pt, Math.min(pr, 16), pb, Math.min(pl, 16)]},
          });
        }

        if (n.type === 'container' && Array.isArray(n.children)) {
          for (const cid of n.children) inspectNode(cid, nodeId);
        }
      }

      inspectNode(entry.id, null);
      return {issues};
    }

    function openSafeMobileRepairModal(entry) {
      const {issues} = analyzeSafeMobileRepair(entry);
      const regionNodes = (entry.group || data.regions?.[entry.region])?.nodes || {};
      const intro = document.createElement('p');
      intro.style.cssText = 'margin:0 0 8px;font-size:12.5px;line-height:1.7;';
      intro.textContent = issues.length
        ? 'موارد زیر قابل اصلاح هستند. می‌توانید هر مورد را به‌صورت انتخابی فعال یا غیرفعال کنید. سایر تنظیمات معتبر حفظ می‌شوند و با یک کلیک بازگشت (Undo) کامل فعال است:'
        : 'مورد ناسازگاری برای اصلاح امن چیدمان روی این عنصر شناسایی نشد.';
      const list = document.createElement('div');
      list.className = 'v4-repair-list';
      list.dataset.v4SafeMobileRepairPreview = '1';
      const checks = [];
      for (const item of issues) {
        const r = document.createElement('label');
        r.className = 'v4-repair-item';
        r.style.cssText = 'display:flex;align-items:flex-start;gap:8px;cursor:pointer;';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = item.defaultChecked !== false;
        cb.dataset.v4RepairCheck = item.id;
        cb.dataset.v4RepairKey = item.key;
        cb.dataset.v4RepairNode = item.nodeId;
        cb.style.marginTop = '3px';
        const info = document.createElement('div');
        info.style.cssText = 'display:flex;flex-direction:column;gap:2px;flex:1;';
        const l = document.createElement('strong');
        l.textContent = item.elementLabel + ' — ' + item.label + ' (' + item.scopeLabel + ')';
        const v = document.createElement('span');
        v.textContent = item.before + ' ← ' + item.after;
        info.append(l, v);
        r.append(cb, info);
        list.append(r);
        checks.push({cb, item});
      }
      const actions = document.createElement('div');
      actions.style.cssText = 'display:flex;gap:8px;justify-content:flex-end;margin-top:12px;';
      const cancelBtn = button('انصراف', () => closeModal(), 'btn-secondary');
      const confirmBtn = button('تأیید و اعمال اصلاحات', () => {
        const selected = checks.filter(c => c.cb.checked).map(c => c.item);
        if (!selected.length) return;
        closeModal();
        // Merge style patches per (nodeId, breakpoint) so all existing properties on that breakpoint are preserved
        const styleBuckets = new Map();
        const extraOps = [];
        for (const it of selected) {
          if (it.stylePatch) {
            const bkey = it.nodeId + '::' + it.stylePatch.breakpoint;
            if (!styleBuckets.has(bkey)) {
              const rawNode = regionNodes[it.nodeId] || (it.nodeId === entry.id ? entry.node : {});
              const existing = it.stylePatch.breakpoint === 'base'
                ? {...(rawNode.style || {})}
                : {...(rawNode.overrides?.[it.stylePatch.breakpoint]?.style || {})};
              styleBuckets.set(bkey, {node_id: it.nodeId, breakpoint: it.stylePatch.breakpoint, style: existing});
            }
            styleBuckets.get(bkey).style[it.stylePatch.field] = it.stylePatch.value;
          } else if (it.action) {
            extraOps.push(it.action);
          }
        }
        const operations = [
          ...Array.from(styleBuckets.values()).map(u => ({type: 'composition.update', ...u})),
          ...extraOps,
        ];
        if (operations.length === 1 && operations[0].type === 'composition.update') {
          const {type: _t, ...rest} = operations[0];
          composition('update', rest, entry.region);
        } else if (operations.length) {
          composition('batch', {operations}, entry.region);
        }
      }, 'btn-primary');
      confirmBtn.id = 'btnConfirmSafeMobileRepair';
      const syncConfirmState = () => {
        const count = checks.filter(c => c.cb.checked).length;
        confirmBtn.disabled = count === 0;
        confirmBtn.textContent = count > 0 ? 'تأیید و اعمال اصلاحات (' + count + ' مورد)' : 'حداقل یک مورد انتخاب کنید';
      };
      for (const {cb} of checks) cb.addEventListener('change', syncConfirmState);
      syncConfirmState();
      actions.append(cancelBtn, confirmBtn);
      modal('اصلاح امن چیدمان و نمایش واکنش‌گرا', intro, ...(issues.length ? [list] : []), actions);
    }

    const professional = el('modeProBtn').classList.contains('active');
    if (!professional) {
      el('doneElementEditor').style.display = 'none';
      const friendlyTitle = semanticLayerLabel(target, target.id, 2).label;
      el('inspectorTitle').textContent = friendlyTitle;
      const mode = breakpoint();
      const style = selectedStyle(target, mode);
      const inherited = inheritedStyle(target, mode);
      const props = target.node.props || {};
      const type = target.node.type;
      const form = document.createElement('form');
      form.className = 'v4-simple-editor';
      form.dataset.v4SimpleEditor = '1';
      el('elementEditor').querySelector('[data-v4-write-error]')?.remove();
      el('elementEditorTabs').replaceChildren();
      el('inspectorBody').replaceChildren(form);

      const modePill = document.createElement('div');
      modePill.className = 'v4-mode-pill';
      modePill.dataset.v4InspectorMode = 'simple';
      const pillText = document.createElement('span');
      pillText.textContent = 'حالت ساده · ویرایش سریع';
      const pillSwitch = button('تغییر به حرفه‌ای', () => el('modeProBtn')?.click(), 'v4-mode-pill-switch');
      pillSwitch.id = 'btnInspectorModeSwitch';
      pillSwitch.style.cssText = 'margin-inline-start:8px;padding:2px 7px;border-radius:999px;font-size:10px;border:1px solid currentColor;background:transparent;color:inherit;cursor:pointer;';
      modePill.append(pillText, pillSwitch);
      form.append(modePill);

      const {issues: simpleRepairIssues} = analyzeSafeMobileRepair(target);
      if (simpleRepairIssues.length && target.node.type !== 'cell') {
        const repairBtn = button('اصلاح امن چیدمان (' + simpleRepairIssues.length + ' مورد)', () => openSafeMobileRepairModal(target), 'btn-secondary');
        repairBtn.id = 'btnSafeMobileRepair';
        repairBtn.style.cssText = 'width:100%;font-size:11.5px;';
        form.append(repairBtn);
      }

      const makeCard = titleText => {
        const c = document.createElement('section');
        c.className = 'v4-simple-card';
        const t = document.createElement('div');
        t.className = 'v4-simple-card-title';
        t.textContent = titleText;
        c.append(t);
        form.append(c);
        return c;
      };

      // Card 1: Content
      let sText = null, sLink = null, sAsset = null, sAlt = null, sProduct = null;
      const hasText = props.text !== undefined || ['heading', 'text', 'button', 'link', 'menu_item'].includes(type);
      const hasLink = Boolean(props.link) || ['button', 'link', 'menu_item'].includes(type);
      const isImage = type === 'image';
      const hasProduct = type === 'container' || Object.hasOwn(productElements, type);
      if (hasText || hasLink || isImage || hasProduct) {
        const contentCard = makeCard('محتوا');
        if (hasText) {
          const textLabel = type === 'heading' ? 'متن عنوان' : type === 'button' ? 'متن دکمه' : 'متن';
          sText = field(contentCard, textLabel, props.text ?? '', {type: type === 'text' ? 'textarea' : 'text'});
          sText.dataset.v4SimpleField = 'text';
        }
        if (hasLink) {
          sLink = field(contentCard, 'آدرس مقصد پیوند', props.link?.value || '/');
          sLink.placeholder = '/products یا https://...';
          sLink.dataset.v4SimpleField = 'link';
        }
        if (isImage) {
          sAsset = imagePicker(contentCard, props.asset_id, 'جایگزینی تصویر', 'انتخاب تصویر');
          sAlt = field(contentCard, 'توضیح تصویر', props.alt ?? '');
        }
        if (hasProduct) {
          sProduct = productPicker(contentCard, 'انتخاب محصول نمایشی', target.node.product_id);
        }
      }

      // Card 2: Quick Appearance (Colors, Typography, Alignment, Spacing)
      const appearCard = makeCard('ظاهر، رنگ و چیدمان ساده');
      const swatchesPalette = ['#1C1916', '#FFFFFF', '#B89B5E', '#5B5CE6', '#DC2626', '#16A34A', '#F8F5F0'];
      const simpleState = {
        foreground: style.foreground ?? '',
        background: style.background ?? '',
        align: style.align ?? '',
        font_size_px: style.font_size_px ?? '',
        padding_px: style.padding_px ?? '',
      };
      const addColorRow = (label, key) => {
        const wrap = document.createElement('div');
        wrap.className = 'field-col';
        const cap = document.createElement('span');
        cap.className = 'field-label';
        cap.textContent = label;
        const rowEl = document.createElement('div');
        rowEl.className = 'v4-simple-swatches';
        const picker = document.createElement('input');
        picker.type = 'color';
        picker.setAttribute('aria-label', label);
        const effVal = simpleState[key] || inherited[key] || (key === 'foreground' ? '#1C1916' : '#FFFFFF');
        picker.value = /^#[0-9a-fA-F]{6}$/.test(effVal) ? effVal : (key === 'foreground' ? '#1c1916' : '#ffffff');
        const swatchBtns = [];
        const syncActive = () => {
          swatchBtns.forEach(b => b.classList.toggle('active', b.dataset.color.toLowerCase() === String(simpleState[key]).toLowerCase()));
        };
        picker.addEventListener('input', () => { simpleState[key] = picker.value; syncActive(); });
        rowEl.append(picker);
        for (const hex of swatchesPalette) {
          const sw = document.createElement('button');
          sw.type = 'button';
          sw.className = 'v4-simple-swatch';
          sw.dataset.color = hex;
          sw.style.background = hex;
          sw.setAttribute('aria-label', label + ' ' + hex);
          sw.addEventListener('click', () => { simpleState[key] = hex; picker.value = hex.toLowerCase(); syncActive(); });
          swatchBtns.push(sw);
          rowEl.append(sw);
        }
        syncActive();
        wrap.append(cap, rowEl);
        appearCard.append(wrap);
      };
      addColorRow('رنگ متن', 'foreground');
      addColorRow('رنگ پس‌زمینه', 'background');

      if (hasText || type === 'container') {
        const alignWrap = document.createElement('div');
        alignWrap.className = 'field-col';
        const aCap = document.createElement('span');
        aCap.className = 'field-label';
        aCap.textContent = 'ترازبندی';
        const aSeg = document.createElement('div');
        aSeg.className = 'v4-simple-seg';
        const aBtns = [];
        for (const [val, lbl] of [['start', 'راست'], ['center', 'وسط'], ['end', 'چپ']]) {
          const b = button(lbl, () => {
            simpleState.align = simpleState.align === val ? '' : val;
            aBtns.forEach(([k, elBtn]) => elBtn.classList.toggle('active', simpleState.align === k));
          }, '');
          b.classList.toggle('active', simpleState.align === val);
          aBtns.push([val, b]);
          aSeg.append(b);
        }
        alignWrap.append(aCap, aSeg);
        appearCard.append(alignWrap);
      }

      if (hasText) {
        const sizeWrap = document.createElement('div');
        sizeWrap.className = 'field-col';
        const sCap = document.createElement('span');
        sCap.className = 'field-label';
        sCap.textContent = 'اندازه نوشته';
        const sSeg = document.createElement('div');
        sSeg.className = 'v4-simple-seg';
        const sBtns = [];
        for (const [val, lbl] of [[14, 'کوچک'], [18, 'متوسط'], [28, 'بزرگ'], [40, 'خیلی بزرگ']]) {
          const b = button(lbl, () => {
            simpleState.font_size_px = val;
            sBtns.forEach(([k, elBtn]) => elBtn.classList.toggle('active', Number(simpleState.font_size_px) === k));
          }, '');
          b.classList.toggle('active', Number(simpleState.font_size_px) === val);
          sBtns.push([val, b]);
          sSeg.append(b);
        }
        sizeWrap.append(sCap, sSeg);
        appearCard.append(sizeWrap);
      }

      const padWrap = document.createElement('div');
      padWrap.className = 'field-col';
      const pCap = document.createElement('span');
      pCap.className = 'field-label';
      pCap.textContent = 'فاصله و تنفس داخلی';
      const pSeg = document.createElement('div');
      pSeg.className = 'v4-simple-seg';
      const pBtns = [];
      for (const [val, lbl] of [[8, 'کم'], [16, 'متوسط'], [32, 'زیاد']]) {
        const b = button(lbl, () => {
          simpleState.padding_px = val;
          pBtns.forEach(([k, elBtn]) => elBtn.classList.toggle('active', Number(simpleState.padding_px) === k));
        }, '');
        b.classList.toggle('active', Number(simpleState.padding_px) === val);
        pBtns.push([val, b]);
        pSeg.append(b);
      }
      padWrap.append(pCap, pSeg);
      appearCard.append(padWrap);

      // Card 3: Quick Order & Actions
      if (target.parent && target.node.type !== 'cell' && !layerLocked(target)) {
        const actCard = makeCard('ترتیب و مدیریت');
        const actGrid = document.createElement('div');
        actGrid.className = 'v4-simple-actions-grid';
        actGrid.append(
          button('انتقال به بالا ↑', () => moveSelection('up'), 'btn-secondary'),
          button('انتقال به پایین ↓', () => moveSelection('down'), 'btn-secondary'),
          button('تکرار عنصر', () => el('hudDuplicate')?.click(), 'btn-secondary'),
          button('حذف عنصر', () => {
            const confirmDel = button('تأیید حذف', () => {
              closeModal();
              el('hudDelete')?.click();
            }, 'btn-primary');
            modal('حذف عنصر', document.createTextNode('آیا از حذف «' + friendlyTitle + '» مطمئن هستید؟ (قابل بازگشت با Undo)'), confirmDel);
          }, 'btn-secondary'),
        );
        actCard.append(actGrid);
      }

      const saveSimple = button('ذخیره تغییرات', null, 'btn-primary');
      saveSimple.type = 'submit';
      saveSimple.id = 'btnSimpleSave';
      saveSimple.style.width = '100%';
      form.append(saveSimple);

      form.addEventListener('submit', event => {
        event.preventDefault();
        const nextStyle = {...style};
        if (simpleState.foreground) nextStyle.foreground = simpleState.foreground;
        if (simpleState.background) nextStyle.background = simpleState.background;
        if (simpleState.align) nextStyle.align = simpleState.align;
        if (simpleState.font_size_px !== '') nextStyle.font_size_px = Number(simpleState.font_size_px);
        if (simpleState.padding_px !== '') nextStyle.padding_px = Number(simpleState.padding_px);
        const nextProps = {...props};
        if (sText) nextProps.text = sText.value;
        if (sLink) {
          const val = sLink.value.trim() || '/';
          nextProps.link = {kind: val.startsWith('https://') ? 'external_https' : 'internal_path', value: val};
        }
        if (sAsset) nextProps.asset_id = sAsset.value ? Number(sAsset.value) : null;
        if (sAlt) nextProps.alt = sAlt.value;
        const payload = {node_id: target.id, breakpoint: mode, style: nextStyle, props: nextProps};
        if (sProduct) payload.product_id = sProduct.value ? Number(sProduct.value) : null;
        composition('update', payload, target.region);
      });

      el('elementEditor').classList.add('open');
      (sText || saveSimple).focus();
      return;
    }

    el('doneElementEditor').style.display = '';
    el('inspectorTitle').textContent = (target.node.name || elements[target.node.structure || target.node.type]?.[0] || 'خانه') +
      ' (' + (target.node.structure || target.node.type) + ')';
    const mode = breakpoint();
    const style = selectedStyle(target, mode);
    const inherited = inheritedStyle(target, mode);
    const modePatch = mode === 'base' ? null : target.node.overrides?.[mode];
    const overrideCount = mode === 'base' ? 0 : (
      Object.keys(modePatch?.style || {}).length +
      (modePatch?.layout ? 1 : 0) +
      (typeof modePatch?.hidden === 'boolean' ? 1 : 0)
    );
    const hasBreakpointOverride = mode !== 'base' && overrideCount > 0;
    const form = document.createElement('form');
    const tabs = el('elementEditorTabs');
    const body = el('inspectorBody');
    el('elementEditor').querySelector('[data-v4-write-error]')?.remove();
    tabs.replaceChildren();
    body.replaceChildren(form);
    const scopeLabels = {base: 'دسکتاپ (پایه)', tablet: 'تبلت (≤1023px)', mobile: 'موبایل (≤767px)'};
    if (mode !== 'base') {
      const scopeBanner = document.createElement('div');
      scopeBanner.className = 'insp-device-banner';
      scopeBanner.dataset.v4DeviceScope = mode;
      scopeBanner.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;margin-bottom:8px;border-radius:8px;background:var(--ui-bg-2,#f4f5f7);font-size:11px;color:var(--ui-text-2,#4b5568)';
      const scopeMeta = document.createElement('div');
      scopeMeta.className = 'insp-device-meta';
      scopeMeta.style.cssText = 'display:flex;align-items:center;gap:6px;flex-wrap:wrap';
      const scopeBadge = document.createElement('strong');
      scopeBadge.textContent = 'محدودهٔ ویرایش: ' + scopeLabels[mode];
      const scopeSub = document.createElement('span');
      scopeSub.textContent = hasBreakpointOverride
        ? `${overrideCount} ویژگی اختصاصی در ${scopeLabels[mode]}`
        : 'ارث‌بری کامل از دستگاه والد';
      scopeMeta.append(scopeBadge, scopeSub);
      scopeBanner.append(scopeMeta);
      if (hasBreakpointOverride) {
        const resetTop = button('بازنشانی Override ' + scopeLabels[mode], () => {
          composition('update', {node_id: target.id, breakpoint: mode, style: null, reset_all: true}, target.region);
        }, 'insp-reset-override-btn');
        resetTop.dataset.v4ResetOverride = '1';
        scopeBanner.append(resetTop);
      }
      form.append(scopeBanner);
    }
    const groups = [];

    function group(title, sectionTitle = title) {
      const section = document.createElement('section');
      section.className = 'insp-section';
      const head = button(sectionTitle, () => {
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

    const modePill = document.createElement('div');
    modePill.className = 'v4-mode-pill';
    modePill.dataset.v4InspectorMode = 'pro';
    const pillText = document.createElement('span');
    pillText.textContent = 'حالت حرفه‌ای (تمامی تنظیمات R4)';
    const pillSwitch = button('تغییر به ساده', () => {
      el('modeSimpleBtn')?.click();
    }, 'v4-mode-pill-switch');
    pillSwitch.id = 'btnInspectorModeSwitch';
    pillSwitch.style.cssText = 'margin-inline-start:8px;padding:2px 7px;border-radius:999px;font-size:10px;border:1px solid currentColor;background:transparent;color:inherit;cursor:pointer;';
    modePill.append(pillText, pillSwitch);
    form.append(modePill);
    const {issues: proRepairIssues} = analyzeSafeMobileRepair(target);
    if (proRepairIssues.length && target.node.type !== 'cell') {
      const repairBtn = button('اصلاح امن چیدمان (' + proRepairIssues.length + ' مورد)', () => {
        openSafeMobileRepairModal(target);
      }, 'btn-secondary');
      repairBtn.id = 'btnSafeMobileRepair';
      repairBtn.style.cssText = 'width:100%;margin-bottom:8px;font-size:11.5px;';
      form.append(repairBtn);
    }
    const freeChild = professional && target.node.type !== 'cell' && parentLayout(target, mode)?.axis === 'free';
    const layout = professional ? group('چیدمان و موقعیت') : null;
    const sizing = {};
    for (const [axis, label] of professional ? [['width', 'عرض'], ['height', 'ارتفاع']] : []) {
      const current = style[axis] || {};
      const choice = field(layout, label, current.mode, {
        choices: [['', 'پیش‌فرض'], ['hug', 'Auto'], ['fixed', 'Fixed'], ['fill', 'Fill']],
      });
      const px = field(layout, label + ' ثابت', current.px, {type: 'number', min: 0, max: 4096});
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
    const axisField = (layout && target.node.type === 'container')
      ? field(layout, 'جهت چیدمان', actualLayout.axis, {choices: [['inline', 'افقی'], ['block', 'عمودی'], ['flex_row', 'Flex Row'], ['free', 'آزاد (Free)']]})
      : null;
    const rowSizing = axisField ? field(layout, 'ارتفاع ردیف‌ها', actualLayout.row_sizing, {
      choices: [['', 'پیش‌فرض'], ['content', 'متناسب با محتوا'], ['proportional', 'تناسب ثابت']],
    }) : null;

    const coordinates = freeChild ? {
      x_px: field(layout, 'X', style.x_px ?? 0, {type: 'number', min: 0, max: 4096}),
      y_px: field(layout, 'Y', style.y_px ?? 0, {type: 'number', min: 0, max: 4096}),
    } : {};

    const appearance = group('ظاهر و تایپوگرافی');
    const styleInputs = {};
    if (layout && target.node.type === 'cell') {
      const parent = nodeFor(target.parent?.[0]);
      const parentAxis = parent?.node.overrides?.[mode]?.layout?.axis ||
        (mode === 'mobile' ? parent?.node.overrides?.tablet?.layout?.axis : null) || parent?.node.layout?.axis;
      if (parentAxis !== 'free') {
        const heading = document.createElement('strong');
        heading.textContent = 'جایگاه محتوای ' + cellLabel(target);
        layout.append(heading);
        styleInputs.cell_inline_align = field(layout, 'جایگاه افقی محتوا (داخل همین خانه)', style.cell_inline_align, {
          choices: [['', 'پیش‌فرض / ارث‌بری'], ['right', 'راست'], ['center', 'وسط'], ['left', 'چپ'], ['stretch', 'تمام عرض']],
        });
        styleInputs.cell_block_align = field(layout, 'جایگاه عمودی محتوا (داخل همین خانه)', style.cell_block_align, {
          choices: [['', 'پیش‌فرض / ارث‌بری'], ['start', 'بالا'], ['center', 'وسط'], ['end', 'پایین'], ['stretch', 'کشیده']],
        });
        const note = document.createElement('small');
        note.textContent = 'برای قرارگیری دکمه دقیقاً وسط خانه، هر دو گزینه را روی وسط بگذارید. این تراز با تراز متن متفاوت است.';
        layout.append(note);
      }
    }
    if (layout && target.node.type !== 'cell' && target.parent && !freeChild) {
      const modeNames = {base: 'دسکتاپ', tablet: 'تبلت', mobile: 'موبایل'};
      const selfBox = document.createElement('div');
      selfBox.dataset.v43SelfAlignSection = '1';
      selfBox.style.cssText = 'display:flex;flex-direction:column;gap:6px;margin-top:8px;padding:8px;border:1px solid var(--ui-border, #e2e8f0);border-radius:8px';
      const selfHeading = document.createElement('strong');
      selfHeading.dataset.v43SelfAlignHeading = '1';
      selfHeading.textContent = 'جایگاه همین عنصر (' + (modeNames[mode] || mode) + ')';
      const selfState = document.createElement('small');
      selfState.dataset.v43SelfAlignState = '1';
      const effectiveSelf = {...inheritedStyle(target, mode), ...selectedStyle(target, mode)};
      const hasOwnSelf = Boolean(selectedStyle(target, mode).self_inline_align || selectedStyle(target, mode).self_block_align);
      selfState.textContent = hasOwnSelf
        ? 'تنظیم اختصاصی برای همین عنصر در ' + (modeNames[mode] || mode) + ' (مستقل از تراز خانه و هم‌ردیف‌ها)'
        : 'ارث‌بری از جایگاه خانهٔ والد (بدون بازنویسی خانهٔ والد)';
      const posGrid = document.createElement('div');
      posGrid.className = 'v4-layout-options';
      posGrid.dataset.v43SelfAlignGrid = '1';
      posGrid.dir = 'ltr';
      posGrid.style.cssText = 'display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px';
      for (const [vertical, vLabel] of [['start', 'بالا'], ['center', 'وسط'], ['end', 'پایین']]) {
        for (const [horizontal, hLabel] of [['left', 'چپ'], ['center', 'وسط'], ['right', 'راست']]) {
          const title = vLabel + ' · ' + hLabel;
          const posBtn = button(title, () => {
            if (layerLocked(target)) return;
            const liveMode = breakpoint();
            const liveTarget = nodeFor(target.id) || target;
            const nextStyle = {...selectedStyle(liveTarget, liveMode), self_inline_align: horizontal, self_block_align: vertical};
            composition('update', {node_id: liveTarget.id, breakpoint: liveMode, style: nextStyle}, liveTarget.region, {keepEditorOpen: true});
          }, 'btn-secondary');
          posBtn.dataset.v43SelfPos = vertical + ':' + horizontal;
          posBtn.setAttribute('aria-label', 'جایگاه همین عنصر: ' + title);
          const active = effectiveSelf.self_inline_align === horizontal && effectiveSelf.self_block_align === vertical;
          posBtn.setAttribute('aria-pressed', String(active));
          posBtn.style.cssText = active
            ? 'background:#5b5ce6;color:#fff;border-color:#5b5ce6;font-size:11px;padding:5px 4px'
            : 'font-size:11px;padding:5px 4px';
          posBtn.dir = 'rtl';
          posGrid.append(posBtn);
        }
      }
      selfBox.append(selfHeading, selfState, posGrid);
      styleInputs.self_inline_align = field(selfBox, 'جایگاه افقی همین عنصر', style.self_inline_align, {
        choices: [['', 'ارث‌بری از خانه'], ['right', 'راست'], ['center', 'وسط'], ['left', 'چپ'], ['stretch', 'کشیده']],
      });
      styleInputs.self_block_align = field(selfBox, 'جایگاه عمودی همین عنصر', style.self_block_align, {
        choices: [['', 'ارث‌بری از خانه'], ['start', 'بالا'], ['center', 'وسط'], ['end', 'پایین'], ['stretch', 'کشیده']],
      });
      const resetSelfBtn = button('بازنشانی جایگاه به ارث‌بری از خانه', () => {
        if (layerLocked(target)) return;
        const liveMode = breakpoint();
        const liveTarget = nodeFor(target.id) || target;
        const nextStyle = {...selectedStyle(liveTarget, liveMode)};
        delete nextStyle.self_inline_align;
        delete nextStyle.self_block_align;
        composition('update', {node_id: liveTarget.id, breakpoint: liveMode, style: nextStyle}, liveTarget.region, {keepEditorOpen: true});
      }, 'btn-secondary');
      resetSelfBtn.dataset.v43SelfAlignReset = '1';
      resetSelfBtn.setAttribute('aria-label', 'بازنشانی جایگاه همین عنصر به ارث‌بری از خانه');
      selfBox.append(resetSelfBtn);
      const fillNote = document.createElement('small');
      fillNote.dataset.v43SelfAlignFillNote = '1';
      fillNote.style.cssText = 'color:var(--ui-text-2);font-size:11px';
      const syncFillNote = () => {
        const wFill = sizing.width?.choice?.value === 'fill';
        const hFill = sizing.height?.choice?.value === 'fill';
        fillNote.hidden = !(wFill || hFill);
        fillNote.textContent = 'وقتی عرض یا ارتفاع عنصر روی Fill باشد، در آن محور کل فضای خانه را پر می‌کند و تراز در همان محور اثر بصری نخواهد داشت.';
      };
      sizing.width?.choice?.addEventListener('change', syncFillNote);
      sizing.height?.choice?.addEventListener('change', syncFillNote);
      syncFillNote();
      selfBox.append(fillNote);
      layout.append(selfBox);
    }
    const colors = document.createElement('div');
    colors.className = 'field-grid-2';
    appearance.append(colors);
    for (const [key, label] of [['foreground', 'رنگ متن'], ['background', 'رنگ پس‌زمینه'], ['border_color', 'رنگ خط دور']]) {
      const input = field(colors, label, style[key]);
      input.placeholder = '#RRGGBB / token:primary';
      input.pattern = '(?:#[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?|token:[a-z][a-z0-9_\\-]{0,31})';
      const tokens = document.createElement('datalist');
      tokens.id = 'r4-' + key + '-tokens';
      for (const [name, label] of data.composition_design.colors) tokens.append(new Option(label, 'token:' + name));
      input.setAttribute('list', tokens.id);
      input.after(tokens);
      const well = document.createElement('input');
      well.type = 'color';
      well.setAttribute('aria-label', 'انتخاب ' + label);
      const updateWell = () => {
        const token = data.composition_design.colors.find(([name]) => input.value === 'token:' + name);
        const color = token?.[2] || (input.value.startsWith('#') && input.validity.valid ? input.value : '');
        well.value = color ? color.slice(0, 7) : (key === 'background' ? '#FFFFFF' : '#222222');
      };
      updateWell();
      well.addEventListener('input', () => { input.value = well.value; });
      input.addEventListener('input', updateWell);
      input.before(well);
      styleInputs[key] = input;
    }
    const numericFields = professional ? [
      ['font_size_px', 'اندازه متن', 10, 72], ['font_weight', 'وزن متن', 100, 900],
      ['border_width_px', 'ضخامت خط دور', 0, 32], ['radius_px', 'گردی گوشه', 0, 256],
      ['padding_px', 'فاصله داخلی', 0, 256], ['margin_px', 'فاصله بیرونی', 0, 256],
      ['gap_px', 'فاصله عناصر', 0, 64], ['opacity_pct', 'شفافیت', 0, 100],
    ] : [
      ['font_size_px', 'اندازه متن', 10, 72], ['font_weight', 'وزن متن', 100, 900],
    ];
    for (const [key, label, min, max] of numericFields) {
      const input = field(appearance, label, style[key], {type: 'number', min, max});
      if (mode !== 'base') {
        if (style[key] !== undefined) input.closest('.field-col')?.classList.add('is-device-overridden');
        else if (inherited[key] !== undefined) input.placeholder = 'ارث‌بری: ' + inherited[key];
      }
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
    let visibilityField = null;
    if (professional) {
      styleInputs.shadow = field(appearance, 'سایه', style.shadow, {
        choices: [['', 'پیش‌فرض'], ['none', 'بدون سایه'], ['soft', 'ملایم'], ['strong', 'قوی']],
      });
      styleInputs.white_space = field(appearance, 'پیچش متن (Wrap)', style.white_space, {
        choices: [
          ['', mode === 'base' ? 'پیش‌فرض (normal)' : 'ارث‌بری (' + (inherited.white_space || 'normal') + ')'],
          ['normal', 'عادی (Wrap)'],
          ['nowrap', 'تک‌خطی (No Wrap)'],
          ['pre-wrap', 'حفظ خطوط (Pre-wrap)'],
        ],
      });
      if (['image', 'product_image', 'container'].includes(target.node.type)) {
        styleInputs.object_fit = field(appearance, 'نحوه پوشش تصویر (دستگاه)', style.object_fit, {
          choices: [
            ['', mode === 'base' ? 'پیش‌فرض' : 'ارث‌بری (' + (inherited.object_fit || 'پیش‌فرض') + ')'],
            ['cover', 'cover'], ['contain', 'contain'], ['fill', 'fill'], ['none', 'none'], ['scale-down', 'scale-down'],
          ],
        });
        styleInputs.aspect_ratio = field(appearance, 'نسبت تصویر (Aspect Ratio)', style.aspect_ratio, {
          choices: [
            ['', mode === 'base' ? 'پیش‌فرض (خودکار)' : 'ارث‌بری (' + (inherited.aspect_ratio || 'خودکار') + ')'],
            ['auto', 'خودکار (auto)'], ['1/1', 'مربع (1/1)'], ['4/3', 'کلاسیک (4/3)'],
            ['3/4', 'عمودی (3/4)'], ['4/5', 'کارتی (4/5)'], ['16/9', 'عریض (16/9)'],
            ['3/2', 'عکاسی (3/2)'], ['2/3', 'پوستر (2/3)'],
          ],
        });
      }
      const inheritedHidden = mode === 'base' ? false : effectiveHidden(target, mode === 'mobile' ? 'tablet' : 'base');
      const ownHidden = mode === 'base' ? (target.node.hidden === true ? 'true' : 'false')
        : typeof modePatch?.hidden === 'boolean' ? String(modePatch.hidden) : '';
      visibilityField = field(appearance, 'نمایش در این دستگاه', ownHidden, {
        choices: mode === 'base'
          ? [['false', 'نمایش'], ['true', 'مخفی']]
          : [
            ['', 'ارث‌بری (' + (inheritedHidden ? 'مخفی' : 'نمایش') + ')'],
            ['false', 'نمایش در این دستگاه'],
            ['true', 'مخفی در این دستگاه'],
          ],
      });
      visibilityField.dataset.v4DeviceVisibility = mode;
    }
    if (mode !== 'base' && modePatch && Object.keys(modePatch).length) {
      const resetResp = button('بازگردانی تنظیمات ریسپانسیو این عنصر در ' + (mode === 'mobile' ? 'موبایل' : 'تبلت'), () => {
        composition('update', {node_id: target.id, breakpoint: mode, reset_all: true});
      }, 'btn-secondary');
      resetResp.id = 'btnResetNodeResponsive';
      resetResp.style.marginTop = '6px';
      appearance.append(resetResp);
    }
    const edgeInputs = {};
    let gridTracks;
    if (professional) {
      function pickStyle(parent, key, label) {
        const values = data.style_choices[key];
        styleInputs[key] = field(parent, label, style[key], {
          choices: [['', 'پیش‌فرض'], ...values.map(value => [value, value])],
        });
      }
      function numberStyle(parent, key, label, fractional = false) {
        const [min, max] = data.style_metrics[key];
        const control = field(parent, label, style[key], {type: 'number', min, max});
        if (fractional) control.step = 'any';
        styleInputs[key] = control;
      }
      if (axisField) {
        for (const [key, label] of [
          ['flow', 'نوع چیدمان'], ['align_items', 'Alignment'], ['justify_content', 'Justify'],
          ['flex_wrap', 'Wrap'], ['direction', 'جهت فیزیکی (rtl / ltr)'],
        ]) pickStyle(layout, key, label);
        numberStyle(layout, 'grid_columns', 'تعداد ستون‌ها');
        gridTracks = field(layout, 'عرض ستون‌ها (اختیاری)', style.grid_tracks?.join(' '));
        gridTracks.dir = 'ltr';
        gridTracks.placeholder = '1fr 2fr 1fr';
        gridTracks.pattern = '(?:[0-9]{1,4}(?:[.][0-9]{1,4})?(?:fr|px|%)|auto)(?:[ ]+(?:[0-9]{1,4}(?:[.][0-9]{1,4})?(?:fr|px|%)|auto)){0,11}';
      }
      for (const [key, label] of [
        ['position', 'موقعیت'], ['overflow', 'سرریز'], ['font_family', 'خانواده قلم'],
        ['text_decoration', 'تزئین متن'], ['border_style', 'نوع خط دور'], ['border_bottom_style', 'نوع خط پایین'],
      ]) pickStyle(appearance, key, label);
      for (const [key, label] of [
        ['order', 'ترتیب نمایش'], ['z_index', 'ترتیب لایه'], ['column_span', 'گستره ستون'], ['row_span', 'گستره ردیف'],
      ]) numberStyle(appearance, key, label);
      for (const [key, label] of [
        ['line_height', 'ارتفاع خط'], ['letter_spacing_px', 'فاصله حروف'], ['border_bottom_width_px', 'ضخامت خط پایین'],
      ]) numberStyle(appearance, key, label, true);
      styleInputs.border_bottom_color = field(appearance, 'رنگ خط پایین', style.border_bottom_color);
      for (const [key, label, edges, min, fallback] of [
        ['padding_edges', 'فاصله داخلی', ['بالا', 'راست', 'پایین', 'چپ'], 0, 'padding_px'],
        ['margin_edges', 'فاصله بیرونی', ['بالا', 'راست', 'پایین', 'چپ'], -256, 'margin_px'],
        ['radius_corners', 'گردی گوشه', ['بالا چپ', 'بالا راست', 'پایین راست', 'پایین چپ'], 0, 'radius_px'],
      ]) {
        const grid = document.createElement('div');
        grid.className = 'field-grid-4';
        appearance.append(grid);
        edgeInputs[key] = {fallback, controls: edges.map((edge, index) => {
          const input = field(grid, label + ' ' + edge, style[key]?.[index], {type: 'number', min, max: 256});
          input.step = 'any';
          return input;
        })};
      }
    }


    const props = target.node.props || {};
    const type = target.node.type;
    const labelKey = type === 'search' ? 'placeholder' : ['account', 'cart'].includes(type) ? 'label' : null;
    const commercialTypes = new Set([
      'cart_items', 'cart_coupon', 'cart_summary', 'cart_actions', 'cart_empty_state',
      'checkout_customer', 'checkout_shipping', 'checkout_payment', 'checkout_coupon', 'checkout_summary', 'checkout_submit',
      'product_gallery', 'product_description', 'product_attributes', 'product_quantity', 'product_breadcrumbs', 'related_products',
      'catalog_filters', 'catalog_grid', 'catalog_pagination',
      'auth_form', 'account_profile', 'account_addresses', 'account_orders', 'wishlist_items',
      'blog_posts', 'blog_article_body', 'contact_info', 'legal_content', 'not_found_state', 'mobile_nav',
    ]);
    const isCommercial = commercialTypes.has(type);
    const commGroup = mode === 'base' && isCommercial ? group('تنظیمات جزء تجاری') : null;
    const commLabel = commGroup ? field(commGroup, 'عنوان نمایشی', props.label ?? '') : null;
    const commButtonLabel = commGroup && ['cart_coupon', 'checkout_coupon', 'cart_actions', 'checkout_submit'].includes(type)
      ? field(commGroup, 'متن دکمه', props.button_label ?? '') : null;
    const commEmptyLabel = commGroup && ['cart_items', 'cart_empty_state', 'catalog_grid', 'wishlist_items'].includes(type)
      ? field(commGroup, 'متن وضعیت خالی', props.empty_label ?? '') : null;
    const commPlaceholder = commGroup && ['cart_coupon', 'checkout_coupon', 'catalog_filters'].includes(type)
      ? field(commGroup, 'متن راهنما', props.placeholder ?? '') : null;
    const commDataSource = commGroup && type === 'catalog_grid'
      ? field(commGroup, 'منبع داده محصولات', props.data_source || 'auto', {
        choices: [
          ['auto', 'خودکار (بر اساس صفحه)'],
          ['newest', 'جدیدترین محصولات'],
          ['bestsellers', 'پرفروش‌ترین محصولات'],
          ['discounted', 'محصولات تخفیف‌دار'],
          ['category', 'دسته‌بندی مشخص (با اسلاگ)'],
          ['brand', 'برند مشخص (با اسلاگ)'],
          ['collection', 'کالکشن مشخص (با اسلاگ)'],
        ],
      }) : null;
    const commSourceSlug = commGroup && type === 'catalog_grid'
      ? field(commGroup, 'اسلاگ دسته/برند/کالکشن', props.source_slug ?? '') : null;
    const commLimit = commGroup && ['catalog_grid', 'related_products'].includes(type)
      ? field(commGroup, 'تعداد نمایش کالا', props.limit ?? 6, {type: 'number', min: 1, max: 24}) : null;
    const commColumns = commGroup && ['catalog_grid', 'related_products'].includes(type)
      ? field(commGroup, 'تعداد ستون', props.columns ?? 2, {type: 'number', min: 1, max: 6}) : null;
    const commItemLayout = commGroup && ['cart_items', 'catalog_grid', 'related_products', 'checkout_summary'].includes(type)
      ? field(commGroup, 'چیدمان اقلام', props.item_layout || 'row', {choices: [['row', 'ردیفی'], ['card', 'کارتی'], ['compact', 'فشرده']]}) : null;
    const commShowImage = commGroup && ['cart_items', 'checkout_summary'].includes(type)
      ? field(commGroup, 'نمایش تصویر کالا', props.show_image !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowTitle = commGroup && type === 'cart_items'
      ? field(commGroup, 'نمایش عنوان کالا', props.show_title !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowVariant = commGroup && type === 'cart_items'
      ? field(commGroup, 'نمایش تنوع کالا', props.show_variant !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowPrice = commGroup && type === 'cart_items'
      ? field(commGroup, 'نمایش قیمت', props.show_price !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowOldPrice = commGroup && type === 'cart_items'
      ? field(commGroup, 'نمایش قیمت قبلی', props.show_old_price !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowQty = commGroup && ['cart_items', 'checkout_summary'].includes(type)
      ? field(commGroup, 'نمایش انتخابگر تعداد', props.show_qty !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowRemove = commGroup && ['cart_items', 'checkout_summary'].includes(type)
      ? field(commGroup, 'نمایش دکمه حذف', props.show_remove !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowGiftWrap = commGroup && type === 'cart_items'
      ? field(commGroup, 'نمایش بسته‌بندی هدیه', props.show_gift_wrap !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowShipping = commGroup && ['cart_summary', 'checkout_summary'].includes(type)
      ? field(commGroup, 'نمایش هزینه ارسال', props.show_shipping !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;
    const commShowTax = commGroup && ['cart_summary', 'checkout_summary'].includes(type)
      ? field(commGroup, 'نمایش مالیات', props.show_tax !== false, {choices: [['true', 'بله'], ['false', 'خیر']]}) : null;

    const content = (props.text !== undefined || props.key || props.alt !== undefined ||
      ['product_image', 'logo', 'add_to_cart'].includes(type) || labelKey)
      ? group('محتوا و لینک', type === 'text' ? 'محتوای متن' : 'محتوا و لینک') : null;
    const fit = content && ['image', 'product_image'].includes(target.node.type)
      ? field(content, 'نحوه نمایش تصویر', props.object_fit, {
        choices: [['', 'پیش‌فرض'], ...['cover', 'contain', 'fill', 'none', 'scale-down'].map(value => [value, value])],
      }) : null;
    const text = content && (props.text !== undefined || ['logo', 'add_to_cart'].includes(type))
      ? field(content, 'متن', props.text, type === 'text' ? {type: 'textarea'} : {}) : null;
    const label = content && labelKey ? field(content, type === 'search' ? 'متن راهنمای جستجو' : 'عنوان نمایشی', props[labelKey]) : null;
    const socialPlatform = content && type === 'social_link'
      ? field(content, 'شبکه اجتماعی', ['instagram', 'whatsapp', 'telegram', 'mail', 'phone', 'globe'].includes(props.icon) ? props.icon : '', {
        choices: [
          ['', 'انتخاب شبکه اجتماعی'],
          ['instagram', 'Instagram'],
          ['whatsapp', 'WhatsApp'],
          ['telegram', 'Telegram'],
          ['mail', 'ایمیل (Mail)'],
          ['phone', 'تلفن (Phone)'],
          ['globe', 'وب‌سایت (Globe)'],
        ],
      }) : null;
    const linkCurrentVal = props.link?.value || '/';
    const linkInitialMode = props.link?.kind || (linkCurrentVal.startsWith('https://') ? 'external_https' : 'internal_path');
    const linkMode = content && (props.link || type === 'logo') && type !== 'logo'
      ? field(content, 'نوع مقصد پیوند', linkInitialMode, {
        choices: [['internal_path', 'صفحه داخلی فروشگاه'], ['external_https', 'آدرس اینترنتی (HTTPS)']],
      }) : null;
    const internalPageChoices = [];
    for (const [key, name] of data.pages) {
      if (key === 'home' || key.startsWith('/')) {
        const pathVal = key === 'home' ? '/' : key;
        if (!internalPageChoices.some(([val]) => val === pathVal)) internalPageChoices.push([pathVal, name + ' (' + pathVal + ')']);
      }
    }
    const linkPagePicker = linkMode
      ? field(content, 'صفحه داخلی مقصد', internalPageChoices.some(([val]) => val === linkCurrentVal) ? linkCurrentVal : '', {
        choices: [['', 'انتخاب صفحه داخلی'], ...internalPageChoices],
      }) : null;
    const link = content && (props.link || type === 'logo') ? field(content, 'نشانی پیوند', linkCurrentVal) : null;
    if (link) {
      const paths = document.createElement('datalist');
      paths.id = 'v4-internal-link-pages';
      for (const [pathVal, labelText] of internalPageChoices) paths.append(new Option(labelText, pathVal));
      link.setAttribute('list', paths.id);
      content.append(paths);
      if (linkMode && linkPagePicker) {
        const pageRow = linkPagePicker.closest('.field-col');
        const syncLinkMode = () => {
          const isInternal = linkMode.value === 'internal_path';
          if (pageRow) pageRow.hidden = !isInternal;
          link.placeholder = isInternal ? '/products' : 'https://example.com';
        };
        linkMode.addEventListener('change', syncLinkMode);
        linkPagePicker.addEventListener('change', () => {
          if (linkPagePicker.value) link.value = linkPagePicker.value;
        });
        link.addEventListener('input', () => {
          if (link.value.startsWith('https://') && linkMode.value !== 'external_https') {
            linkMode.value = 'external_https';
            syncLinkMode();
          } else if (link.value.startsWith('/') && linkMode.value !== 'internal_path') {
            linkMode.value = 'internal_path';
            syncLinkMode();
          }
        });
        syncLinkMode();
      }
    }
    const linkTarget = link && type !== 'logo' ? field(content, 'محل باز شدن پیوند', props.target || '_self', {
      choices: [['_self', 'همین زبانه'], ['_blank', 'زبانه جدید']],
    }) : null;
    const headingLevel = content && target.node.type === 'heading' ? field(content, 'سطح عنوان', props.level || 'h2', {
      choices: ['h1', 'h2', 'h3', 'h4'].map(value => [value, value.toUpperCase()]),
    }) : null;

    const icon = content && props.key ? field(content, 'شناسه آیکون', props.key) : null;
    const iconLabel = icon ? field(content, 'عنوان دسترس‌پذیر آیکون', props.label) : null;
    const iconSize = icon ? field(content, 'اندازه آیکون', props.size, {type: 'number', min: 8, max: 120}) : null;
    const linkIcon = link && ['link', 'social_link', 'menu_item'].includes(type)
      ? field(content, 'آیکون همراه لینک', props.icon) : null;
    if (socialPlatform && linkIcon) {
      socialPlatform.addEventListener('change', () => {
        if (socialPlatform.value) linkIcon.value = socialPlatform.value;
      });
    }
    const asset = content && target.node.type === 'image' ? imagePicker(content, props.asset_id) : null;
    const alt = content && props.alt !== undefined ? field(content, 'متن جایگزین', props.alt) : null;
    if (icon || linkIcon) {
      const suggestions = document.createElement('datalist');
      suggestions.id = 'v4-icon-suggestions';
      for (const [name, key] of data.navigation_icons) suggestions.append(new Option(name, key));
      suggestions.append(new Option('ارسال سفارش', 'RS-0169'));
      const iconInput = icon || linkIcon;
      iconInput.setAttribute('list', suggestions.id);
      content.append(suggestions, button('انتخاب بصری آیکون (۳۳۵ آیکون)', () => openVisualIconPicker(iconInput)));
    }
    const identity = group('عمومی');

    const layerName = field(identity, 'نام لایه', target.node.name);
    layerName.maxLength = 120;
    const product = target.node.type === 'container' || Object.hasOwn(productElements, target.node.type)
      ? productPicker(identity, 'اتصال به محصول', target.node.product_id) : null;
    if (product && target.node.product_slot !== undefined && target.node.product_id === undefined) {
      const slotHint = document.createElement('p');
      slotHint.style.cssText = 'margin:4px 0 0;font-size:11px;color:var(--ui-text-muted)';
      slotHint.textContent = `جایگاه قابل حمل شماره ${target.node.product_slot + 1} (هنوز به کالایی متصل نشده است)`;
      identity.append(slotHint);
    }
    if (target.parent && target.node.type === 'container') {
      identity.append(button('Ungroup (باز کردن)', () => composition('ungroup', {node_id: target.id}, target.region)));
    }
    if (target.parent && target.node.type !== 'cell' && !layerLocked(target)) {
      const destChoices = [];
      for (const [rid, grp] of Object.entries(data.regions)) {
        for (const [cid, cnode] of Object.entries(grp.nodes)) {
          if (cnode.type !== 'cell' || cid === target.parent[0] || isNodeDescendant(target.id, cid)) continue;
          const ce = nodeFor(cid);
          if (!ce || layerLocked(ce)) continue;
          destChoices.push([rid + '::' + cid, selectionPath(ce)]);
        }
      }
      if (destChoices.length) {
        const destPicker = field(identity, 'انتقال به کانتینر دیگر', destChoices[0][0], {choices: destChoices});
        identity.append(button('انتقال به مقصد', () => {
          if (destPicker.value) {
            const [destRegion, destCell] = destPicker.value.split('::');
            const payload = {node_id: target.id, parent_cell_id: destCell, before_id: null};
            if (destRegion && destRegion !== target.region) payload.target_region_id = destRegion;
            composition('move', payload, target.region);
          }
        }));
      }
      const parentCellEntry = nodeFor(target.parent[0]);
      const parentContainerEntry = parentCellEntry?.parent && nodeFor(parentCellEntry.parent[0]);
      const grandCellId = parentContainerEntry?.parent?.[0];
      const grandCellEntry = grandCellId && nodeFor(grandCellId);
      if (grandCellEntry && grandCellEntry.node.type === 'cell' && !layerLocked(grandCellEntry)) {
        identity.append(button('بیرون آوردن از والد', () => {
          composition('move', {node_id: target.id, parent_cell_id: grandCellId, before_id: null}, target.region);
        }));
      }
    }
    const tabOrder = ['عمومی', 'چیدمان و موقعیت', 'محتوا و لینک', 'ظاهر و تایپوگرافی'];
    groups.sort(([, a], [, b]) => {
      const ia = tabOrder.indexOf(a.textContent);
      const ib = tabOrder.indexOf(b.textContent);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
    for (const [, tab] of groups) tabs.append(tab);
    (groups.find(([, tab]) => tab.textContent === 'محتوا و لینک') || groups.find(([, tab]) => tab.textContent === 'چیدمان و موقعیت') || groups[0])[1].click();

    el('doneElementEditor').onclick = () => {
      // Reveal the tab containing invalid input before the browser reports it.
      const invalid = form.querySelector(':invalid');
      if (invalid) {
        groups.find(([pane]) => pane.contains(invalid))?.[1].click();
        invalid.reportValidity();
        return;
      }
      const next = {...style};
      for (const [key, input] of Object.entries({...styleInputs, ...coordinates})) {
        if (input.value === '') delete next[key];
        else next[key] = input.type === 'number' ? input.valueAsNumber : input.value;
      }
      if (gridTracks) {
        if (gridTracks.value) next.grid_tracks = gridTracks.value.split(/ +/);
        else delete next.grid_tracks;
      }
      for (const [key, {controls, fallback}] of Object.entries(edgeInputs)) {
        if (controls.some(control => control.value !== '')) {
          const inherited = target.node.style?.[key];
          next[key] = controls.map((control, index) =>
            control.value === '' ? inherited?.[index] ?? next[fallback] ?? target.node.style?.[fallback] ?? 0 : control.valueAsNumber);
        } else delete next[key];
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
      if (visibilityField) {
        if (mode === 'base') {
          const wantHidden = Boolean(visibilityField && visibilityField.value === 'true');
          if (wantHidden !== Boolean(target.node.hidden)) fields.hidden = wantHidden;
        } else {
          if (visibilityField.value === '') {
            if (typeof modePatch?.hidden === 'boolean') fields.hidden = null;
          } else {
            const wantHidden = Boolean(visibilityField && visibilityField.value === 'true');
            if (modePatch?.hidden !== wantHidden) fields.hidden = wantHidden;
          }
        }
      }
      const name = layerName.value.trim();
      if (name && name !== target.node.name) fields.name = name;
      if (product && product.value !== String(target.node.product_id ?? '')) {
        fields.product_id = product.value ? Number(product.value) : null;
      }
      if (commGroup && mode === 'base') {
        fields.props = {...props};
        if (commLabel) {
          if (commLabel.value.trim()) fields.props.label = commLabel.value.trim();
          else delete fields.props.label;
        }
        if (commButtonLabel) {
          if (commButtonLabel.value.trim()) fields.props.button_label = commButtonLabel.value.trim();
          else delete fields.props.button_label;
        }
        if (commEmptyLabel) {
          if (commEmptyLabel.value.trim()) fields.props.empty_label = commEmptyLabel.value.trim();
          else delete fields.props.empty_label;
        }
        if (commPlaceholder) {
          if (commPlaceholder.value.trim()) fields.props.placeholder = commPlaceholder.value.trim();
          else delete fields.props.placeholder;
        }
        if (commDataSource && commDataSource.value) fields.props.data_source = commDataSource.value;
        if (commSourceSlug) {
          if (commSourceSlug.value.trim()) fields.props.source_slug = commSourceSlug.value.trim();
          else delete fields.props.source_slug;
        }
        if (commLimit && commLimit.value) fields.props.limit = Number(commLimit.value);
        if (commColumns && commColumns.value) fields.props.columns = Number(commColumns.value);
        if (commItemLayout && commItemLayout.value) fields.props.item_layout = commItemLayout.value;
        if (commShowImage) fields.props.show_image = commShowImage.value !== 'false';
        if (commShowTitle) fields.props.show_title = commShowTitle.value !== 'false';
        if (commShowVariant) fields.props.show_variant = commShowVariant.value !== 'false';
        if (commShowPrice) fields.props.show_price = commShowPrice.value !== 'false';
        if (commShowOldPrice) fields.props.show_old_price = commShowOldPrice.value !== 'false';
        if (commShowQty) fields.props.show_qty = commShowQty.value !== 'false';
        if (commShowRemove) fields.props.show_remove = commShowRemove.value !== 'false';
        if (commShowGiftWrap) fields.props.show_gift_wrap = commShowGiftWrap.value !== 'false';
        if (commShowShipping) fields.props.show_shipping = commShowShipping.value !== 'false';
        if (commShowTax) fields.props.show_tax = commShowTax.value !== 'false';
      }
      let pendingBaseProps = null;
      if (content) {
        const nextProps = {...props};
        if (text) {
          if (['logo', 'add_to_cart'].includes(type) && !text.value.trim()) delete nextProps.text;
          else nextProps.text = text.value;
        }
        if (label) {
          if (label.value.trim()) nextProps[labelKey] = label.value.trim();
          else delete nextProps[labelKey];
        }
        if (fit?.value) nextProps.object_fit = fit.value;
        else if (fit) delete nextProps.object_fit;
        if (icon) nextProps.key = icon.value;
        if (iconLabel) {
          if (iconLabel.value.trim()) nextProps.label = iconLabel.value.trim();
          else delete nextProps.label;
        }
        if (iconSize) {
          if (iconSize.value) nextProps.size = iconSize.valueAsNumber;
          else delete nextProps.size;
        }
        if (linkIcon) {
          if (linkIcon.value.trim()) nextProps.icon = linkIcon.value.trim();
          else delete nextProps.icon;
        }
        if (alt) nextProps.alt = alt.value;
        if (asset?.value) nextProps.asset_id = Number(asset.value);
        if (headingLevel) nextProps.level = headingLevel.value;
        if (link) {
          const kind = link.value.startsWith('/') ? 'internal_path' : 'external_https';
          nextProps.link = {kind, value: link.value};
          if (kind === 'external_https' && linkTarget?.value === '_blank') nextProps.target = '_blank';
          else delete nextProps.target;
        }
        if (mode === 'base') fields.props = nextProps;
        else if (JSON.stringify(nextProps) !== JSON.stringify(props)) pendingBaseProps = nextProps;
      }
      if (axisField && axisField.value !== actualLayout.axis) fields.axis = axisField.value;
      if (rowSizing && rowSizing.value !== (actualLayout.row_sizing || '')) fields.row_sizing = rowSizing.value || null;
      if (pendingBaseProps) {
        Promise.resolve(composition('update', {node_id: target.id, breakpoint: 'base', props: pendingBaseProps}, target.region))
          .then(() => composition('update', fields, target.region));
      } else {
        composition('update', fields, target.region);
      }
    };
    form.addEventListener('submit', event => { event.preventDefault(); el('doneElementEditor').click(); });
    el('elementEditor').classList.add('open');
    el('closeElementEditor').focus();
  }

  for (const handle of el('selectionHud').querySelectorAll('[data-handle]')) {
    handle.addEventListener('pointerdown', event => {
      if (busy || event.button !== 0 || !selectedElement) return;
      const isNode = Boolean(selection && !layerLocked(selection) && selection.node.type !== 'cell');
      const isSection = Boolean(!selection && (selectedSection || selectedRegisteredSection) && selectedElement.dataset.sectionLocked !== '1');
      if (!isNode && !isSection) return;
      const element = selectedElement;
      const scale = wrapper.getBoundingClientRect().width / wrapper.offsetWidth || 1;
      const axes = handle.dataset.handle === 'se' ? ['width', 'height'] :
        [handle.dataset.handle === 'e' ? 'width' : 'height'];
      const starting = {width: element.offsetWidth, height: element.offsetHeight};
      const position = () => {
        positionSelectionHud(element);
        positionToolbar();
      };
      let cancelled = false;
      const gesture = new AbortController();
      const onKeyDown = keyEvent => {
        if (keyEvent.key !== 'Escape') return;
        keyEvent.preventDefault();
        cancelled = true;
        gesture.abort();
        try { handle.releasePointerCapture(event.pointerId); } catch {}
        restore();
      };

      let step, restore, commit;
      if (isNode) {
        const target = selection;
        const mode = breakpoint();
        const next = {...selectedStyle(target, mode)};
        const properties = {width: 'inline-size', height: 'block-size'};
        const minimum = {width: 24, height: 20};
        const previous = axes.map(axis => {
          const name = properties[axis];
          return [name, element.style.getPropertyValue(name), element.style.getPropertyPriority(name)];
        });
        step = move => {
          for (const axis of axes) {
            const delta = axis === 'width' ? move.clientX - event.clientX : move.clientY - event.clientY;
            const px = Math.max(minimum[axis], Math.min(4096, Math.round(starting[axis] + delta / scale)));
            next[axis] = {...next[axis], mode: 'fixed', px};
            element.style.setProperty(properties[axis], px + 'px');
          }
          position();
        };
        restore = () => {
          for (const [name, value, priority] of previous) element.style.setProperty(name, value, priority);
          position();
        };
        commit = () => composition('update', {node_id: target.id, breakpoint: mode, style: next}, target.region);
      } else {
        const isRegistered = Boolean(selectedRegisteredSection);
        const sectionTarget = isRegistered ? selectedRegisteredSection : selectedSection;
        const mode = breakpoint();
        const minHVar = mode === 'mobile' ? '--d-minh-m' : mode === 'tablet' ? '--d-minh-t' : '--d-minh';
        const minHFlag = mode === 'mobile' ? 'minh-m' : mode === 'tablet' ? 'minh-t' : 'minh';
        const widthVar = mode === 'mobile' ? '--d-w-m' : mode === 'tablet' ? '--d-w-t' : '--d-w';
        const widthFlag = mode === 'mobile' ? 'w-m' : mode === 'tablet' ? 'w-t' : 'w';
        const parentEl = element.parentElement;
        const parentWidth = Math.max(starting.width, parentEl ? parentEl.clientWidth : starting.width, 1);
        const watchedProps = [minHVar, 'min-height', widthVar, 'width'];
        const previous = watchedProps.map(name => [name, element.style.getPropertyValue(name), element.style.getPropertyPriority(name)]);
        const prevDataD = element.getAttribute('data-d');
        const ensureDataDFlag = flag => {
          const tokens = (element.getAttribute('data-d') || '').split(/\s+/).filter(Boolean);
          if (!tokens.includes(flag)) {
            tokens.push(flag);
            element.setAttribute('data-d', tokens.join(' '));
          }
        };
        const removeDataDFlag = flag => {
          const tokens = (element.getAttribute('data-d') || '').split(/\s+/).filter(Boolean).filter(t => t !== flag);
          if (tokens.length) element.setAttribute('data-d', tokens.join(' '));
          else element.removeAttribute('data-d');
        };
        let nextHeight = null;
        let nextWidthPct = null;
        step = move => {
          if (axes.includes('height')) {
            const deltaY = move.clientY - event.clientY;
            nextHeight = Math.max(40, Math.min(1600, Math.round(starting.height + deltaY / scale)));
            element.style.setProperty(minHVar, nextHeight + 'px');
            element.style.setProperty('min-height', nextHeight + 'px');
            if (mode === 'mobile') removeDataDFlag('minh-m-auto');
            if (mode === 'tablet') removeDataDFlag('minh-t-auto');
            ensureDataDFlag(minHFlag);
          }
          if (axes.includes('width')) {
            const deltaX = move.clientX - event.clientX;
            const targetPx = Math.max(parentWidth * 0.3, Math.min(parentWidth, starting.width + deltaX / scale));
            nextWidthPct = Math.max(30, Math.min(100, Math.round((targetPx / parentWidth) * 100)));
            element.style.setProperty(widthVar, nextWidthPct + '%');
            element.style.setProperty('width', nextWidthPct + '%');
            ensureDataDFlag(widthFlag);
          }
          position();
        };
        restore = () => {
          for (const [name, value, priority] of previous) element.style.setProperty(name, value, priority);
          if (prevDataD === null) element.removeAttribute('data-d');
          else element.setAttribute('data-d', prevDataD);
          position();
        };
        commit = () => {
          const resizeMutation = isRegistered
            ? {type: 'registered_section.resize', slot: sectionTarget, breakpoint: mode}
            : {type: 'section.resize', section_id: Number(sectionTarget), breakpoint: mode};
          if (nextHeight !== null) resizeMutation.height = nextHeight;
          if (nextWidthPct !== null) resizeMutation.width = (mode === 'base' && nextWidthPct === 100) ? null : nextWidthPct;
          Promise.resolve(mutate(resizeMutation, {refreshSection: true})).then(res => {
            if (res === false || (res && res.ok === false)) restore();
          }).catch(() => restore());
        };
      }

      let committed = false;
      event.preventDefault();
      window.addEventListener('keydown', onKeyDown, {signal: gesture.signal});
      handle.setPointerCapture(event.pointerId);
      handle.addEventListener('pointermove', step, {signal: gesture.signal});
      const cancelGesture = () => {
        if (committed) return;
        cancelled = true;
        gesture.abort();
        restore();
      };
      handle.addEventListener('pointercancel', cancelGesture, {once: true, signal: gesture.signal});
      handle.addEventListener('lostpointercapture', cancelGesture, {once: true, signal: gesture.signal});
      handle.addEventListener('pointerup', move => {
        if (cancelled) return;
        if (move.clientX === event.clientX && move.clientY === event.clientY) return;
        committed = true;
        step(move);
        gesture.abort();
        commit();
      }, {once: true, signal: gesture.signal});
    });
  }

  const device = new URL(location.href).searchParams.get('device');
  if (Array.from(viewport.options).some(option => option.value === device)) viewport.value = device;
  let sizeCanvasRaf = null;
  let canvasResizeObserver = null;
  viewport.addEventListener('change', () => {
    const url = new URL(location.href);
    url.searchParams.set('device', viewport.value);
    window.history.replaceState(window.history.state, '', url);
    zoom = null;
    const editorEl = el('elementEditor');
    const editorOpen = Boolean(editorEl?.classList.contains('open') && selection);
    const prevTab = editorOpen ? editorEl.querySelector('[role="tab"][aria-selected="true"]')?.textContent : null;
    if (!editorOpen) select(null);
    sizeCanvas();
    if (editorOpen) {
      editSelection();
      if (prevTab) [...editorEl.querySelectorAll('[role="tab"]')].find(t => t.textContent === prevTab)?.click();
    }
  });
  function measureCanvasHeight(scale) {
    const canvas = el('canvasRoot');
    const minimumHeight = Number.parseFloat(getComputedStyle(el('artboardFrame')).minHeight) || 700;
    // Measure from the artboard minimum so the iframe can shrink cleanly after
    // switching from a narrow mobile width back to laptop/desktop.
    canvas.style.height = minimumHeight + 'px';
    void wrapper.offsetWidth;
    const doc = frame.contentDocument;
    if (doc?.documentElement) void doc.documentElement.offsetWidth;
    const docElHeight = doc?.documentElement?.scrollHeight ?? 0;
    const bodyHeight = doc?.body?.scrollHeight ?? 0;
    const contentHeight = Math.max(docElHeight, bodyHeight);
    canvas.style.height = Math.max(minimumHeight, contentHeight) + 'px';
    scaleBox.style.height = wrapper.offsetHeight * scale + 'px';
    positionToolbar();
  }
  function sizeCanvas() {
    const width = Number(viewport.value);
    const available = Math.max(300, el('canvasViewport').clientWidth - 48);
    const scale = zoom ?? Math.min(1, Math.max(0.45, Math.floor(available / width * 100) / 100));
    wrapper.style.width = width + 'px';
    wrapper.style.transform = 'scale(' + scale + ')';
    scaleBox.style.width = Math.round(width * scale) + 'px';
    el('artboardDimsText').textContent = width + 'px';
    el('zoomVal').textContent = Math.round(scale * 100) + '%';
    measureCanvasHeight(scale);
    if (frame.contentDocument) showTrackHandles(frame.contentDocument);
    if (sizeCanvasRaf) cancelAnimationFrame(sizeCanvasRaf);
    sizeCanvasRaf = requestAnimationFrame(() => {
      sizeCanvasRaf = requestAnimationFrame(() => {
        sizeCanvasRaf = null;
        const settledScale = zoom ?? Math.min(1, Math.max(0.45, Math.floor(Math.max(300, el('canvasViewport').clientWidth - 48) / Number(viewport.value) * 100) / 100));
        measureCanvasHeight(settledScale);
        if (frame.contentDocument) showTrackHandles(frame.contentDocument);
      });
    });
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
    if (!target || target.node.type === 'cell') return;
    if (!target.parent && target.node.type === 'container') {
      if (!['up', 'down'].includes(direction)) return;
      const plan = rootMovePlan(target, direction);
      if (plan) composition('place', plan.payload, target.region);
      return;
    }
    if (!target.parent) return;
    const mode = breakpoint();
    if (parentLayout(target, mode)?.axis === 'free') {
      const current = selectedStyle(target, mode);
      const axis = ['left', 'right'].includes(direction) ? 'x_px' : 'y_px';
      const delta = ['left', 'up'].includes(direction) ? -8 : 8;
      const position = Math.max(0, Math.min(4096, (current[axis] || 0) + delta));
      if (position !== (current[axis] || 0)) {
        composition('update', {node_id: target.id, breakpoint: mode, style: {...current, [axis]: position}}, target.region);
      }
      return;
    }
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
      if (!container || layerLocked(container)) continue;
      const layout = container.node.overrides?.[mode]?.layout || container.node.layout;
      const inline = layout.axis === 'inline';
      const style = doc.defaultView.getComputedStyle(element);
      if (!inline && style.getPropertyValue('--sfbc-row-sizing').trim() === 'content') continue;
      const gap = Number.parseFloat(inline ? style.columnGap : style.rowGap) || 0;
      for (const [index, leading] of layout.tracks.slice(0, -1).entries()) {
        const trailing = layout.tracks[index + 1];
        if (layerLocked(nodeFor(leading.cell)) || layerLocked(nodeFor(trailing.cell))) continue;
        const child = element.querySelector('[data-composition-node="' + CSS.escape(leading.cell) + '"]');
        if (!child) continue;
        const handle = doc.createElement('button');
        handle.type = 'button';
        handle.dataset.v4TrackHandle = '';
        handle.dataset.compositionHandle = '';
        handle.dataset.axis = layout.axis;
        handle.setAttribute('aria-label', inline ? 'تغییر عرض ستون‌ها' : 'تغییر ارتفاع ردیف‌ها');
        const sum = leading.weight + trailing.weight;
        const share = doc.createElement('span');
        share.className = 'sfb-composition-track-share';
        share.setAttribute('aria-hidden', 'true');
        const showShare = weight => {
          share.textContent = Math.round(weight / 100) + '% ↔ ' + Math.round((sum - weight) / 100) + '%';
        };
        showShare(leading.weight);
        handle.append(share);
        const minWeight = Math.max(1, Math.floor(Math.min(500, sum / 4)));
        const bounded = weight => Math.max(minWeight, Math.min(sum - minWeight, weight));
        const edge = inline ? 'inset-inline-end' : 'inset-block-end';
        handle.style.setProperty(edge, (-7 - gap / 2) + 'px');
        const forward = inline && doc.documentElement.dir === 'rtl' ? -1 : 1;
        handle.addEventListener('pointerdown', event => {
          if (busy || event.button !== 0) return;
          event.stopPropagation();
          event.preventDefault();
          const gesture = new AbortController();
          const listeners = {signal: gesture.signal};
          const coordinate = pointer => inline ? pointer.clientX : pointer.clientY;
          const start = coordinate(event);
          const length = (inline ? element.clientWidth : element.clientHeight) - gap * (layout.tracks.length - 1);
          const weightAt = pointer => {
            const distance = coordinate(pointer) - start;
            if (!distance) return leading.weight;
            return bounded(100 * Math.round(leading.weight / 100 + forward *
              distance * 100 / Math.max(1, length)));
          };
          const gridProperty = inline ? 'grid-template-columns' : 'grid-template-rows';
          const priorGrid = element.style.getPropertyValue(gridProperty);
          const priorPriority = element.style.getPropertyPriority(gridProperty);
          const priorStatus = status.textContent;
          const clearPreview = () => {
            gesture.abort();
            element.style.setProperty(gridProperty, priorGrid, priorPriority);
            status.textContent = priorStatus;
            showShare(leading.weight);
          };
          handle.setPointerCapture(event.pointerId);
          handle.addEventListener('pointermove', pointer => {
            const weight = weightAt(pointer);
            const weights = layout.tracks.map(track => track.weight);
            weights[index] = weight;
            weights[index + 1] = sum - weight;
            element.style.setProperty(gridProperty, weights.map(value => `minmax(0,${value}fr)`).join(' '));
            showShare(weight);
            status.textContent = weight / 100 + '% / ' + (sum - weight) / 100 + '%';
          }, listeners);
          handle.addEventListener('lostpointercapture', clearPreview, listeners);
          handle.addEventListener('pointerup', pointer => {
            const weight = weightAt(pointer);
            clearPreview();
            if (weight !== leading.weight) resizeTracks(container, leading, trailing, weight, mode);
          }, listeners);
        });
        handle.addEventListener('click', event => event.preventDefault());
        child.append(handle);
      }
    }
  }

  frame.addEventListener('load', () => {
    const doc = frame.contentDocument;
    const marker = doc?.querySelector('[data-v4-before-header]');
    if (!marker) return;
    if (marker.dataset.v4Draft !== String(data.draft) || marker.dataset.v4Revision !== String(data.revision)) {
      reportWriteError('نسخهٔ بوم تغییر کرده است. صفحه را تازه کنید.');
      return;
    }
    canvasDocument = doc;
    // The existing preview intercepts clicks at document capture. Handle
    // V4-owned canvas targets first, while leaving its navigation guards intact.
    doc.defaultView.addEventListener('click', event => {
      if (!event.target.closest || event.target.closest('[data-v4-track-handle], [contenteditable]')) return;
      if (event.target.closest('[data-v4-container-drag]')) return;
      const explicitCellBtn = event.target.closest('[data-v42-cell-select]');
      const explicitContainerBtn = event.target.closest('[data-v4-container-select]');
      const target = explicitCellBtn
        ? explicitCellBtn.closest('.sfb-composition-cell[data-composition-node]')
        : explicitContainerBtn
          ? explicitContainerBtn.closest('.sfb-composition-container[data-composition-node]')
          : event.target.closest('[data-composition-node], [data-section-id], [data-master-section], .sfb-composition-unplaced');
      if (!target) {
        if (event.target.closest('a, area, button, form')) event.preventDefault();
        select(null);
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      select(target, event.shiftKey);
      if (event.target.closest('[data-composition-cell-add]')) {
        document.querySelector('.rail [data-rail="elements"]').click();
      }
    }, true);
    doc.defaultView.addEventListener('dblclick', event => {
      const target = event.target.closest?.('[data-composition-node]');
      const entry = nodeFor(target?.dataset.compositionNode);
      if (!entry || !['heading', 'text', 'button'].includes(entry.node.type) || layerLocked(entry) || busy) return;
      const content = target.firstElementChild;
      if (!content || content.isContentEditable) return;
      event.preventDefault();
      event.stopPropagation();
      const original = entry.node.props.text;
      content.contentEditable = 'plaintext-only';
      content.draggable = false;
      const lifetime = new AbortController();
      content.addEventListener('keydown', key => {
        if (key.key !== 'Escape' && key.key !== 'Enter') return;
        key.preventDefault();
        key.stopPropagation();
        if (key.key === 'Escape') content.textContent = original;
        content.blur();
      }, {signal: lifetime.signal});
      content.addEventListener('blur', () => {
        lifetime.abort();
        const text = content.textContent.trim();
        content.removeAttribute('contenteditable');
        content.textContent = original;
        if (text && text !== original) composition('update', {
          node_id: entry.id, props: {...entry.node.props, text},
        }, entry.region);
      }, {once: true});
      content.focus();
    }, true);
    doc.addEventListener('keydown', handleWorkspaceKey);
    doc.addEventListener('submit', event => event.preventDefault(), true);
    doc.addEventListener('auxclick', event => {
      if (event.target.closest?.('a, area')) event.preventDefault();
    }, true);
    const css = doc.createElement('style');
    css.textContent = `
      .sfb-rsec-toolbar, .sfb-rcontainer-toolbar, .sfb-rsec-drag-handle, .sfb-cell-add-more, .sfb-empty-cell-add, .sfb-empty-cell-remove, .sfb-layout-chip { display:none !important; }
      [data-v4-section-drag] { position:absolute; inset-inline-end:4px; top:4px; z-index:4; cursor:grab; }
      ${data.canvas_interaction_css}
      [data-v4-before-header]:not([hidden]) { min-height: 28px; text-align:center; color:#5B5CE6; }
      .sfb-composition-unplaced { cursor:pointer; }
      html[data-studio-mode="pro"] .sfb-composition-cell[data-composition-node]:not(:has(> .sfb-composition-node)) {
        min-block-size: max(72px, var(--sfbc-min-block-base, 0px), var(--sfbc-cell-min-base, 0px));
      }
      html[data-studio-mode="simple"] .sfb-composition[data-composition-region] {
        padding-block-start: 0;
      }
      html[data-studio-mode="pro"] [data-v42-cell-select] {
        position:absolute; inset-inline-end:4px; inset-block-end:3px; z-index:6;
        border:1px solid #9ab6dc; border-radius:4px; background:#fff; color:#24548e;
        font:inherit; font-size:10px; line-height:1.25; padding:1px 5px; cursor:pointer;
      }
      html[data-studio-mode="pro"] .sfb-composition-cell[data-composition-node]:has(> .sfb-composition-container) {
        padding-block-start: max(28px, var(--sfbc-pt-base, 0px));
      }
      html[data-studio-mode="pro"] .sfb-composition-cell[data-composition-node]:has(> .sfb-composition-container) > [data-v42-cell-select] {
        inset-block-start: 3px;
        inset-block-end: auto;
        inset-inline-start: 4px;
        inset-inline-end: auto;
      }
      html[data-studio-mode="pro"] [data-v4-container-drag] {
        position:absolute; inset-inline-end:0; inset-block-start:0; transform:translateY(-100%); z-index:6;
        border:0; border-radius:4px 4px 0 0; background:#3e329e; color:#fff;
        font:inherit; font-size:10px; line-height:1.25; padding:2px 6px; cursor:grab;
      }
      html[data-studio-mode="simple"] [data-v42-cell-select],
      html[data-studio-mode="simple"] [data-v4-container-drag] { display:none !important; }
      @media (max-width:1023px) {
        html[data-studio-mode="pro"] .sfb-composition-cell[data-composition-node]:not(:has(> .sfb-composition-node)) {
          min-block-size:max(72px, var(--sfbc-min-block-tablet, var(--sfbc-min-block-base, 0px)), var(--sfbc-cell-min-tablet, 0px));
        }
      }
      @media (max-width:767px) {
        html[data-studio-mode="pro"] .sfb-composition-cell[data-composition-node]:not(:has(> .sfb-composition-node)) {
          min-block-size:max(72px, var(--sfbc-min-block-mobile, var(--sfbc-min-block-tablet, var(--sfbc-min-block-base, 0px))), var(--sfbc-cell-min-mobile, 0px));
        }
      }
      [data-v42-selected-kind="cell"] {
        outline:3px solid #137cb2 !important; outline-offset:-3px !important;
        box-shadow:inset 0 0 0 2px #fff, inset 0 0 0 5px #137cb2 !important;
      }
      [data-v42-selected-kind="cell"] > [data-v42-cell-select] { color:#fff; background:#126f9f; }
      [data-v42-drop-cell] { outline:3px dashed #008b70 !important; outline-offset:-3px !important; background-color:rgba(0,139,112,.08); }
      [data-v42-active-cell] { outline:2px dashed #137cb2 !important; outline-offset:-2px !important; }
      [data-v42-selected-kind="container"] { outline:3px solid #6840d8 !important; outline-offset:0 !important; }
      [data-v42-selected-kind]:not([data-v42-selected-kind="cell"]):not([data-v42-selected-kind="container"]) {
        outline:2px solid #168651 !important; outline-offset:1px !important;
      }
      [data-v4-container-select] {
        position:absolute; inset-inline-start:0; inset-block-start:0; transform:translateY(-100%); z-index:6;
        border:0; border-radius:4px 4px 0 0; background:#5B5CE6; color:#fff;
        font:inherit; font-size:10px; line-height:1.25; padding:2px 7px; cursor:pointer;
      }
      html[data-studio-mode="simple"] [data-v4-container-select],
      html[data-studio-mode="simple"] [data-composition-cell-add],
      html[data-studio-mode="simple"] [data-composition-handle],
      html[data-studio-mode="simple"] [data-composition-size-handle],
      html[data-studio-mode="simple"] [data-v4-section-drag],
      html[data-studio-mode="simple"] [data-v4-track-handle] {
        display: none !important;
      }
      html[data-studio-mode="simple"] .sfb-composition-node:not(.rs-selected),
      html[data-studio-mode="simple"] .sfb-composition-cell:not(.rs-selected),
      html[data-studio-mode="simple"] .sfb-composition-container:not(.rs-selected) {
        outline-style: none !important;
        box-shadow: none;
      }
      html[data-studio-mode="simple"] .sfb-composition-node:not(.sfb-composition-cell):not(.sfb-composition-container):hover:not(.rs-selected) {
        outline: 1.5px solid rgba(91, 92, 230, .45) !important;
        outline-offset: 2px;
      }
      html[data-studio-mode="simple"] .rs-selected {
        outline: 2px solid #4f46e5 !important;
        outline-offset: 2px;
      }
    `;
    doc.head.append(css);
    doc.documentElement.dataset.studioMode = document.documentElement.dataset.studioMode || 'pro';
    const v4Marker = doc.querySelector('[data-v4-before-header]');
    if (v4Marker) v4Marker.dataset.v4Revision = String(data.revision ?? '');
    for (const node of doc.querySelectorAll('[data-composition-node], [data-section-id], [data-master-section], [data-v4-before-header], .sfb-preview-sections, .rcontainer-cell')) {
      node.classList.add('rs-node');
    }
    for (const cell of doc.querySelectorAll('.sfb-composition-cell[data-composition-node]')) {
      const entry = nodeFor(cell.dataset.compositionNode);
      if (!entry) continue;
      const caption = doc.createElement('button');
      caption.type = 'button';
      caption.dataset.v42CellSelect = '';
      caption.textContent = cellLabel(entry);
      caption.setAttribute('aria-label', 'انتخاب ' + selectionPath(entry));
      caption.setAttribute('title', selectionPath(entry));
      // Static grid cells need a containing block for editor-only controls.
      if (doc.defaultView.getComputedStyle(cell).position === 'static') cell.style.position = 'relative';
      cell.append(caption);
    }
    for (const container of doc.querySelectorAll('.sfb-composition-container[data-composition-node]')) {
      const entry = nodeFor(container.dataset.compositionNode);
      const caption = doc.createElement('button');
      caption.type = 'button';
      caption.dataset.v4ContainerSelect = '';
      const isNested = Boolean(entry?.parent);
      caption.textContent = entry?.node.name || (isNested ? 'کانتینر تودرتو' : 'کانتینر');
      caption.setAttribute('aria-label', 'انتخاب ' + (entry ? selectionPath(entry) : 'کانتینر'));
      container.append(caption);
      if (entry && !entry.parent && !layerLocked(entry)) {
        const dragBtn = doc.createElement('button');
        dragBtn.type = 'button';
        dragBtn.dataset.v4ContainerDrag = '';
        dragBtn.textContent = '⠿ جابه‌جایی';
        dragBtn.setAttribute('aria-label', 'کشیدن کانتینر در صفحه');
        container.append(dragBtn);
        bindPointerDrag(dragBtn, {kind: 'container', id: entry.id, label: caption.textContent});
      }
    }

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
    for (const source of doc.querySelectorAll('[data-composition-movable], [data-composition-node][draggable="true"], .sfb-composition-cell > .sfb-composition-container')) {
      const node = nodeFor(source.dataset.compositionNode);
      if (node && !layerLocked(node)) bindPointerDrag(source, {kind: node.node.type, id: node.id, label: node.node.props?.text || 'کانتینر'});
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

    dragDestination = function (target, clientY, clientX) {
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
      const isRootDrag = Boolean(moving && moving.id === moving.group.root);
      const header = target.closest('header');
      const sharedHeader = header && !header.closest('.sfb-preview-sections, [data-composition-region]');
      const footer = target.closest('footer');
      const sharedFooter = footer && !footer.closest('.sfb-preview-sections, [data-composition-region]');
      if (sharedFooter) {
        invalidDropReason = 'پاورقی جایگاه رزروشده است؛ روی بخش‌های صفحه یا داخل خانه‌های قابل ویرایش رها کنید.';
        return null;
      }
      if (activeDrag.kind === 'container' && !headerPlacementOccupied() &&
          ((marker && marker.contains(target)) || sharedHeader) &&
          (!moving || isRootDrag)) {
        return {kind: 'header', element: marker || target.closest('header'), hint: 'before', label: placements.before_header};
      }
      if (activeDrag.kind === 'container' && (!moving || isRootDrag)) {
        const commercialSection = target.closest('[data-section-anchor]');
        if (commercialSection && !commercialSection.closest('[data-composition-region]')) {
          const box = commercialSection.getBoundingClientRect();
          const before = clientY < box.top + box.height / 2;
          const anchor = commercialSection.dataset.sectionAnchor;
          const placement = (before ? 'before_section:' : 'after_section:') + anchor;
          const lbl = (before ? 'پیش از بخش «' : 'پس از بخش «') + (commercialSection.dataset.sectionLabel || 'بخش') + '»';
          return {kind: 'section-slot', placement, element: commercialSection, hint: before ? 'before' : 'after', label: lbl};
        }
        const otherRegionEl = target.closest('[data-composition-region]');
        if (otherRegionEl && (!moving || otherRegionEl.dataset.compositionRegion !== moving.region)) {
          const targetRegionId = otherRegionEl.dataset.compositionRegion;
          const targetPlacement = otherRegionEl.dataset.compositionPlacement;
          if (targetPlacement && (isMultiRegionPlacement(targetPlacement) || moving)) {
            const box = otherRegionEl.getBoundingClientRect();
            const before = clientY < box.top + box.height / 2;
            const plan = moving
              ? rootPlaceRelativeToRegion(moving.region, targetRegionId, before ? 'before' : 'after', doc)
              : null;
            if (plan) {
              return {
                kind: 'root-plan',
                plan,
                element: otherRegionEl,
                hint: before ? 'before' : 'after',
                label: plan.label,
              };
            }
            if (isMultiRegionPlacement(targetPlacement)) {
              const sibs = orderedRegionsInPlacement(targetPlacement);
              const tIdx = sibs.findIndex(item => item.id === targetRegionId);
              const baseOrder = tIdx >= 0 ? sibs[tIdx].order : 0;
              return {
                kind: 'section-slot',
                placement: targetPlacement,
                order: before ? baseOrder - 5 : baseOrder + 5,
                element: otherRegionEl,
                hint: before ? 'before' : 'after',
                label: placementLabel(targetPlacement, doc),
              };
            }
          }
        }
        if (!target.closest('[data-composition-node]') && !target.closest('[data-composition-region]')) {
          const sections = canvasCommercialSections(doc);
          let best = null;
          let bestDist = Infinity;
          for (const sec of sections) {
            const box = sec.getBoundingClientRect();
            const dist = clientY < box.top ? (box.top - clientY) : (clientY > box.bottom ? (clientY - box.bottom) : 0);
            if (dist < bestDist) {
              bestDist = dist;
              best = {sec, box};
            }
          }
          if (best && bestDist <= 160) {
            const before = clientY < best.box.top + best.box.height / 2;
            const anchor = best.sec.dataset.sectionAnchor;
            const placement = (before ? 'before_section:' : 'after_section:') + anchor;
            const lbl = (before ? 'پیش از بخش «' : 'پس از بخش «') + (best.sec.dataset.sectionLabel || 'بخش') + '»';
            return {kind: 'section-slot', placement, element: best.sec, hint: before ? 'before' : 'after', label: lbl};
          }
        }
      }
      const nodeElement = target.closest('[data-composition-node]');
      const entry = nodeFor(nodeElement?.dataset.compositionNode);
      if (!entry) {
        invalidDropReason = 'این محل مقصد معتبر نیست؛ روی یک بخش صفحه یا داخل یک خانهٔ قابل ویرایش رها کنید.';
        return null;
      }
      if (moving) {
        if (isRootDrag) {
          invalidDropReason = 'کانتینر ریشه را نمی‌توان داخل خانه رها کرد؛ آن را پیش یا پس از بخش‌های صفحه رها کنید.';
          return null;
        }
        if (moving.id === entry.id || nodeElement.closest('[data-composition-node="' + CSS.escape(moving.id) + '"]')) {
          invalidDropReason = 'نمی‌توان یک کانتینر را داخل خودش یا فرزندانش قرار داد.';
          return null;
        }
      }
      if (layerLocked(entry) || (moving && layerLocked(moving))) {
        invalidDropReason = 'این مقصد قفل است؛ ابتدا قفل آن را باز کنید.';
        return null;
      }
      if (entry.node.type === 'cell') {
        if (moving && isNodeDescendant(moving.id, entry.id)) {
          invalidDropReason = 'نمی‌توان یک کانتینر را داخل خودش یا فرزندانش قرار داد.';
          return null;
        }
        return {kind: 'cell', entry, element: nodeElement, hint: 'inside'};
      }
      // A container's border is not a destination cell. Never silently choose its first child.
      if (entry.node.type === 'container' && !entry.parent) {
        invalidDropReason = 'مرز بیرونی کانتینر مقصد نیست؛ داخل یکی از خانه‌های شماره‌دار رها کنید.';
        return null;
      }
      if (!entry.parent) return null;
      const [cell, parent] = entry.parent;
      const destination = nodeFor(cell);
      if (destination?.node.type !== 'cell') return null;
      if (layerLocked(destination)) {
        invalidDropReason = 'این مقصد قفل است؛ ابتدا قفل آن را باز کنید.';
        return null;
      }
      if (moving && isNodeDescendant(moving.id, cell)) {
        invalidDropReason = 'نمی‌توان یک کانتینر را داخل خودش یا فرزندانش قرار داد.';
        return null;
      }
      const box = nodeElement.getBoundingClientRect();
      const parentElement = doc.querySelector('[data-composition-node="' + CSS.escape(cell) + '"]');
      if (!parentElement) return null;
      const computed = doc.defaultView.getComputedStyle(parentElement);
      const row = computed.display === 'flex' && computed.flexDirection.startsWith('row');
      const reversed = row && ((computed.direction === 'rtl') !== computed.flexDirection.endsWith('reverse'));
      const before = row ? (reversed ? clientX > box.left + box.width / 2 : clientX < box.left + box.width / 2) :
        clientY < box.top + box.height / 2;
      let anchor = before ? entry.id : parent.children[parent.children.indexOf(entry.id) + 1];
      if (anchor && anchor === moving?.id) anchor = parent.children[parent.children.indexOf(anchor) + 1];
      return {kind: 'cell', entry: destination, element: nodeElement, anchor, hint: before ? 'before' : 'after'};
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
        if (drag.id) composition('place', {placement: 'before_header', order: 0}, nodeFor(drag.id).region);
        else composition('create', {placement: 'before_header', order: 0});
      } else if (target.kind === 'root-plan' && drag.id) {
        composition('place', target.plan.payload, nodeFor(drag.id).region);
      } else if (target.kind === 'section-slot') {
        if (drag.id) {
          const plan = rootPlaceInBucket(nodeFor(drag.id).region, target.placement, target.hint === 'before' ? 'end' : 'start', canvasDocument);
          composition('place', plan.payload, nodeFor(drag.id).region);
        } else {
          const orderVal = Number.isInteger(target.order) ? target.order : 0;
          composition('create', {placement: target.placement, order: orderVal});
        }
      } else if (drag.id) {
        const movingEntry = nodeFor(drag.id);
        const movePayload = {
          node_id: drag.id,
          parent_cell_id: target.entry.id,
          before_id: target.anchor,
          ...target.position,
        };
        if (movingEntry && movingEntry.region !== target.entry.region) {
          movePayload.target_region_id = target.entry.region;
          composition('move', movePayload, movingEntry.region);
        } else {
          composition('move', movePayload, target.entry.region);
        }
      } else if (Object.hasOwn(elements, drag.kind)) {
        insertInto(drag.kind, target.entry.id, target.entry.region, target.anchor, target.position);
      }
    };
    if (canvasResizeObserver) {
      canvasResizeObserver.disconnect();
      canvasResizeObserver = null;
    }
    if (typeof ResizeObserver === 'function' && doc.body) {
      canvasResizeObserver = new ResizeObserver(() => {
        if (!sizeCanvasRaf && frame.contentDocument === doc) {
          const curScale = zoom ?? Math.min(1, Math.max(0.45, Math.floor(Math.max(300, el('canvasViewport').clientWidth - 48) / Number(viewport.value) * 100) / 100));
          measureCanvasHeight(curScale);
        }
      });
      canvasResizeObserver.observe(doc.body);
    }
    sizeCanvas();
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
    if (pendingLayer) {
      const {id, extend} = pendingLayer;
      pendingLayer = null;
      const target = doc.querySelector('[data-composition-node="' + CSS.escape(id) + '"]');
      if (target) {
        target.scrollIntoView({block: 'nearest'});
        select(target, extend);
      }
    }
  });

  function modal(title, ...children) {
    const backdrop = el('modalBackdrop');
    backdrop.classList.remove('is-wide', 'is-instruction-wizard');
    el('modalTitle').textContent = title;
    el('modalBody').replaceChildren(...children);
    el('modalFoot').replaceChildren();
    backdrop.classList.add('open');
    el('modalClose').focus();
  }

  function setModalSize(sizeClass) {
    const backdrop = el('modalBackdrop');
    backdrop.classList.remove('is-wide', 'is-instruction-wizard');
    if (sizeClass) backdrop.classList.add(sizeClass);
  }

  function closeModal() {
    const backdrop = el('modalBackdrop');
    backdrop.classList.remove('open', 'is-wide', 'is-instruction-wizard');
    const importAlert = el('modalBody').querySelector('#masterImportError');
    if (importAlert) el('masterTemplateGrid')?.before(importAlert);
  }

  function publishedVersions() {
    const controls = [];
    if (data.published_preview_pages.length) {
      controls.push(button('پیش‌نمایش نسخه منتشرشده', () => {
        closeModal();
        openPreview(null, publishedVersionsButton, {published: true});
      }));
    }
    if (data.published) {
      controls.push(button('باز کردن فروشگاه منتشرشده', () => window.open(data.published, '_blank', 'noopener')));
    }
    for (const version of data.versions) {
      if (data.master && data.urls.template_editor) {
        const previewBtn = button('پیش‌نمایش نسخه ' + version.number, () => {
          const url = new URL(data.urls.template_editor, location.origin);
          url.searchParams.set('preview', data.draft);
          url.searchParams.set('version', version.number);
          closeModal();
          openPreview({label: data.master + ' · v' + version.number, preview_url: url.toString(), pages: data.pages}, publishedVersionsButton);
        });
        controls.push(previewBtn);
      }
      const label = 'بازگردانی نسخه ' + version.number;
      controls.push(button(label, () => modal(label,
        button('جایگزینی پیش‌نویس با این نسخه', () => write('restore',
          {base_draft_id: data.draft, ...(data.master ? {number: version.number} : {})}, version.url), 'btn-primary'))));
    }
    modal('نسخه منتشرشده', ...controls);
  }

  const publishedVersionsButton = button('نسخه منتشرشده', publishedVersions);
  el('btnStudioPreview').after(publishedVersionsButton);


  function templateProductControls(slots, actionLabel, action, {optional = false} = {}) {
    const body = document.createElement('div');
    if (optional && !data.products.length) {
      const emptyMsg = document.createElement('p');
      emptyMsg.style.cssText = 'font-size:11.5px;color:var(--ui-text-muted);margin:0 0 8px';
      emptyMsg.textContent = 'این فروشگاه محصولی برای اتصال ندارد؛ می‌توانید جایگاه‌ها را بدون اتصال نصب کنید و بعداً در استودیو به کالا متصل کنید.';
      body.append(emptyMsg);
    }
    const emptyText = optional ? 'بدون اتصال فعلی (جایگاه قابل حمل)' : 'انتخاب محصول';
    const choices = [['', emptyText], ...data.products.map(product => [String(product.id), product.name])];
    const fields = slots.map(slot => [slot, field(body, `محصول جایگاه ${slot + 1}`, '', {choices})]);
    const submit = button(actionLabel, () => action(fields.filter(([, input]) => Boolean(input.value)).map(([slot, input]) => [slot, Number(input.value)])), 'btn-primary');
    const updateSubmit = () => { submit.disabled = !optional && fields.some(([, input]) => !input.value); };
    for (const [, input] of fields) input.addEventListener('change', updateSubmit);
    updateSubmit();
    return {body, submit};
  }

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
    if (template.thumbnail_url) {
      const frame = document.createElement('iframe');
      frame.src = template.thumbnail_url;
      frame.title = 'تصویر قالب ' + template.label;
      frame.loading = 'lazy';
      frame.tabIndex = -1;
      frame.setAttribute('sandbox', 'allow-same-origin');
      frame.style.cssText = 'position:absolute;inset:0 auto auto 0;width:900px;height:450px;border:0;transform:scale(.34);transform-origin:top left;pointer-events:none;background:white';
      thumbnail.style.cssText = 'position:relative;overflow:hidden';
      thumbnail.append(frame);
      new ResizeObserver(([entry]) => {
        frame.style.transform = 'scale(' + entry.contentRect.width / 900 + ')';
      }).observe(thumbnail);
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
      if (template.preview_url) {
        const preview = button('پیش‌نمایش', () => openPreview(template, preview));
        actions.append(preview);
      }
      if (data.urls.master && template.key) {
        const foundation = {key: template.key, version: template.version, name: template.label};
        actions.prepend(button('ویرایش Draft', () => masterMetadata('from_registered', null, foundation, true), 'btn-primary'));
        actions.append(button('کپی', () => masterMetadata('from_registered', null, foundation)));
      }
    } else {
      const slots = Array.from({length: template.product_count || 0}, (_, index) => index);
      const unresolvedSlots = Array.isArray(template.unresolved_product_slots) ? template.unresolved_product_slots : [];
      const preview = button('پیش‌نمایش', () => {
        if (isPlatformMaster || (!slots.length && !unresolvedSlots.length)) return openPreview(template, preview);
        if (slots.length) {
          const {body, submit} = templateProductControls(slots, 'پیش‌نمایش قالب', values => {
            closeModal();
            openPreview({...template, product_ids: values.map(([, id]) => id)}, preview);
          });
          modal('اتصال به محصولات فروشگاه', body, submit);
          return;
        }
        const {body, submit} = templateProductControls(unresolvedSlots, 'پیش‌نمایش قالب', values => {
          closeModal();
          openPreview({...template, product_slots: Object.fromEntries(values)}, preview);
        }, {optional: !data.products.length});
        modal('اتصال به محصولات فروشگاه', body, submit);
      });
      const confirmInstall = publish => {
        const description = document.createElement('p');
        description.textContent = publish
          ? 'طراحی فعلی پیش‌نویس با قالب جایگزین و در فروشگاه منتشر می‌شود.'
          : 'طراحی فعلی پیش‌نویس با قالب جایگزین می‌شود. می‌توانید تغییر را از تاریخچه بازگردانید.';
        const targetNotice = data.master ? (() => {
          const note = document.createElement('p');
          note.style.cssText = 'font-size:11.5px;color:var(--ui-text-muted)';
          note.textContent = `این قالب روی پیش‌نویس فروشگاه «${data.customer_store || data.store}» نصب می‌شود و سپس وارد Customer Studio خواهید شد (نسخهٔ Master بدون تغییر می‌ماند).`;
          return note;
        })() : null;
        const pageNotice = document.createElement('p');
        pageNotice.textContent = 'پس از انتشار، صفحهٔ اصلی فروشگاه از طراحی همین قالب استفاده می‌کند.';
        const actionLabel = publish ? 'تأیید نصب و انتشار' : 'تأیید اعمال به پیش‌نویس';
        const targetDraftId = data.master ? data.customer_draft : data.draft;
        const boundBody = document.createElement('div');
        const boundPickers = slots.map(slot => [slot, productPicker(boundBody, `محصول جایگزین برای محصول متصل ${slot + 1}`, '', 'انتخاب محصول')]);
        const slotBody = document.createElement('div');
        if (unresolvedSlots.length && !data.products.length) {
          const emptyMsg = document.createElement('p');
          emptyMsg.style.cssText = 'font-size:11.5px;color:var(--ui-text-muted);margin:0 0 8px';
          emptyMsg.textContent = 'این فروشگاه محصولی برای اتصال ندارد؛ جایگاه‌های قابل حمل بدون اتصال نصب می‌شوند و بعداً در استودیو قابل اتصال هستند.';
          slotBody.append(emptyMsg);
        }
        const slotPickers = unresolvedSlots.map(slot => [slot, productPicker(slotBody, `محصول جایگاه قابل حمل ${slot + 1}`, '', 'بدون اتصال فعلی (جایگاه قابل حمل)')]);
        const submit = button(actionLabel, () => {
          const boundIds = boundPickers.map(([, inp]) => Number(inp.value));
          const slotEntries = slotPickers.filter(([, inp]) => Boolean(inp.value)).map(([s, inp]) => [s, Number(inp.value)]);
          write('template', {
            template_key: template.key, template_version: template.version, confirm_replace: true,
            draft_id: targetDraftId, install_and_publish: publish, replace_composition: true,
            ...(slots.length ? {product_ids: boundIds} : {}),
            ...(slotEntries.length ? {product_slots: Object.fromEntries(slotEntries)} : {}),
          }, template.install_url || data.urls.template);
        }, 'btn-primary');
        const updateMixedSubmit = () => { submit.disabled = boundPickers.some(([, inp]) => !inp.value); };
        for (const [, inp] of boundPickers) inp.addEventListener('change', updateMixedSubmit);
        updateMixedSubmit();
        modal(publish ? 'نصب و انتشار قالب' : 'اعمال قالب به پیش‌نویس',
          description,
          ...(targetNotice ? [targetNotice] : []),
          ...(template.pages?.some(([path]) => path === '/') ? [pageNotice] : []),
          ...(slots.length ? [boundBody] : []),
          ...(unresolvedSlots.length ? [slotBody] : []),
          submit);
      };
      if (data.platform_master || (!data.urls.template && !template.install_url)) {
        preview.style.cssText = 'flex:1;justify-content:center;';
        actions.append(preview);
      } else {
        const direct = button('استفاده مستقیم', () => confirmInstall(true));
        actions.append(preview, direct);
        const customize = button('شخصی‌سازی', () => confirmInstall(false), 'btn-primary');
        if (data.master && !data.customer_draft) {
          direct.disabled = true;
          customize.disabled = true;
          direct.title = customize.title = 'ابتدا یک فروشگاه مقصد انتخاب کنید.';
        }
        customize.style.cssText = 'flex:1;justify-content:center;';
        actions.append(customize);
      }
    }
    card.append(thumbnail, body, actions);
    return card;
  }

  function privateUrl(parameter, id) {
    const url = new URL(data.urls.private, location.origin);
    if (parameter) url.searchParams.set(parameter, id);
    return url;
  }

  function editPrivate(id) {
    const url = new URL(location.pathname, location.origin);
    url.searchParams.set('private', id);
    location.assign(url);
  }

  function customerDraftTarget() {
    return {
      draft_id: data.master ? data.customer_draft : data.draft,
      base_revision: data.master ? data.customer_revision : data.revision,
    };
  }

  function syncCustomerDraftRevision(draftId, newRev) {
    if (typeof newRev !== 'number') return;
    if (data.master) {
      if (typeof draftId === 'number') data.customer_draft = draftId;
      data.customer_revision = newRev;
    } else {
      if (typeof draftId === 'number') data.draft = draftId;
      data.revision = newRev;
      data.customer_revision = newRev;
    }
  }

  function goToCustomerStudioDraft() {
    const url = new URL(location.pathname, location.origin);
    url.searchParams.delete('private');
    url.searchParams.delete('master');
    location.assign(url);
  }

  async function changePrivate(action, fields, template = null, edit = false) {
    if (busy) return;
    busy = true;
    try {
      const response = await fetch(privateUrl(), {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': data.csrf},
        body: JSON.stringify({action, ...fields, ...(template ? {id: template.id, revision: template.revision} : {})}),
      });
      const result = await response.json();
      if (!response.ok) {
        const errCode = result.code || result.error || '';
        if (response.status === 409 && errCode === 'stale_revision') {
          if (typeof result.current_revision === 'number') {
            syncCustomerDraftRevision(result.draft_id, result.current_revision);
          }
          const note = document.createElement('p');
          note.style.cssText = 'font-size:12.5px;line-height:1.7;color:var(--ui-danger)';
          note.textContent = 'پیش‌نویس فعال فروشگاه پس از باز کردن این پنجره تغییر کرده است (تعارض نسخه). برای جلوگیری از بازنویسی ناخواسته، نسخهٔ جدید پیش‌نویس همگام‌سازی شد؛ در صورت اطمینان، عملیات را دوباره تأیید کنید.';
          if (action === 'apply' && template) {
            modal('تعارض نسخهٔ پیش‌نویس فروشگاه', note,
              button('تأیید مجدد و اعمال به پیش‌نویس جدید', () => changePrivate('apply', {
                ...customerDraftTarget(), confirm_replace: true,
              }, template), 'btn-primary'));
          } else {
            reportWriteError('نسخهٔ پیش‌نویس فروشگاه تغییر کرده است. لطفاً پنجره را مجدداً باز کرده و دوباره اقدام کنید.');
          }
          return;
        }
        reportWriteError([result.message_fa, result.path, errCode].filter(Boolean).join(' · '));
        return;
      }
      if (typeof result.applied_customer_revision === 'number') {
        syncCustomerDraftRevision(result.applied_customer_draft_id, result.applied_customer_revision);
      }
      if (edit) editPrivate(result.id);
      else if (action === 'apply') goToCustomerStudioDraft();
      else await privateLibrary();
    } catch {
      reportWriteError('ذخیرهٔ قالب خصوصی انجام نشد.');
    } finally {
      busy = false;
    }
  }

  function privateMetadata(action, template = null) {
    const body = document.createElement('div');
    const inputs = [
      ['name', field(body, 'نام قالب', template?.name || '')],
      ['industry', field(body, 'دسته‌بندی', template?.industry || '')],
      ['style', field(body, 'سبک', template?.style || '')],
    ];
    for (const [key, input] of inputs) input.maxLength = key === 'name' ? 120 : 60;
    modal('مشخصات قالب خصوصی', body, button('ذخیرهٔ قالب', () => {
      if (!inputs[0][1].value.trim()) return inputs[0][1].focus();
      changePrivate(action, {
        ...Object.fromEntries(inputs.map(([key, input]) => [key, input.value])),
        ...customerDraftTarget(),
      }, template, action === 'create');
    }, 'btn-primary'));
  }

  async function privateVersions(template) {
    try {
      const response = await fetch(privateUrl('versions', template.id));
      if (!response.ok) throw new Error();
      const {versions, pages} = await response.json();
      if (!versions.length) {
        modal('نسخه‌های ذخیرهٔ قالب خصوصی', document.createTextNode('هنوز نسخه‌ای برای این قالب خصوصی ذخیره نشده است.'));
        return;
      }
      const list = document.createElement('div');
      list.style.cssText = 'display:flex;flex-direction:column;gap:8px';
      for (const number of versions) {
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;border:1px solid var(--ui-border);border-radius:8px';
        const lbl = document.createElement('strong');
        lbl.textContent = 'نسخه ' + number;
        const btns = document.createElement('div');
        btns.style.cssText = 'display:flex;gap:6px';
        btns.append(
          button('پیش‌نمایش', () => {
            const url = privateUrl('preview', template.id);
            url.searchParams.set('version', number);
            closeModal();
            openPreview({label: template.name + ' · v' + number, preview_url: url, pages: pages[number] || template.pages});
          }),
          button('بازگردانی این نسخه', () => changePrivate('restore_version', {number}, template), 'btn-primary'),
        );
        row.append(lbl, btns);
        list.append(row);
      }
      modal('نسخه‌های ذخیرهٔ قالب خصوصی — ' + template.name, list);
    } catch {
      reportWriteError('خواندن نسخه‌های قالب خصوصی انجام نشد.');
    }
  }

  async function privateLibrary() {
    try {
      const response = await fetch(privateUrl());
      if (!response.ok) throw new Error();
      const payload = await response.json();
      const {templates, customer_draft: activeCustomerDraft} = payload;
      if (activeCustomerDraft && typeof activeCustomerDraft.revision === 'number') {
        syncCustomerDraftRevision(activeCustomerDraft.id, activeCustomerDraft.revision);
      }
      const cards = templates.map(template => {
        const card = templateCard({
          label: template.name, version: template.published_version ? ('v' + template.published_version) : '',
          description: [template.industry, template.style].filter(Boolean).join(' • '),
          page_count: template.pages.length, colors: {},
          thumbnail_url: privateUrl('preview', template.id) + '&thumbnail=1',
        }, true);
        card.querySelector('.status-pill').textContent = template.archived ? 'آرشیو' : (template.published_version ? 'خصوصی · v' + template.published_version : 'خصوصی');
        const actions = card.querySelector('.tpl-card-actions');
        const preview = button('پیش‌نمایش', () => {
          closeModal();
          openPreview({label: template.name, preview_url: privateUrl('preview', template.id), pages: template.pages});
        });
        if (!template.archived) actions.append(
          button('ویرایش Draft', () => editPrivate(template.id), 'btn-primary'),
          button('ویرایش مشخصات', () => privateMetadata('metadata', template)),
          button('ذخیره نسخه', () => changePrivate('save_version', {}, template)),
          button('به‌روزرسانی از پیش‌نویس', () => modal('جایگزینی طراحی قالب خصوصی',
            button('تأیید به‌روزرسانی قالب', () => changePrivate('update_from_customer', {
              ...customerDraftTarget(),
            }, template), 'btn-primary'))),
          button('اعمال به پیش‌نویس', () => modal('جایگزینی طراحی پیش‌نویس',
            button('تأیید اعمال به پیش‌نویس', () => changePrivate('apply', {
              ...customerDraftTarget(), confirm_replace: true,
            }, template), 'btn-primary'))),
        );
        const versionsBtn = template.published_version ? button('نسخه‌ها', () => privateVersions(template)) : null;
        const diagBtn = template.import_diagnostics ? button('گزارش تبدیل HTML', () => showImportDiagnosticsModal(template)) : null;
        const delBtn = button('حذف', () => {
          const warn = document.createElement('p');
          warn.textContent = `آیا از حذف دائمی قالب خصوصی «${template.name}» اطمینان دارید؟ پیش‌نویس و نسخه منتشرشده فروشگاه شما تغییر نخواهد کرد.`;
          modal('تأیید حذف قالب خصوصی', warn,
            button('تأیید حذف دائمی', () => changePrivate('delete', {confirm_delete: true}, template), 'btn-primary'));
        });
        actions.append(preview, ...(versionsBtn ? [versionsBtn] : []), ...(diagBtn ? [diagBtn] : []),
          button('کپی', () => changePrivate('duplicate', {}, template)),
          button(template.archived ? 'بازگردانی' : 'آرشیو', () => changePrivate('archive', {}, template)),
          delBtn);
        return card;
      });
      const toolbar = document.createElement('div');
      toolbar.className = 'private-lib-toolbar';
      const privImportBtn = button('ورود قالب HTML / ZIP', () => openHtmlImportModal({privateMode: true}), 'btn-primary');
      privImportBtn.id = 'btnImportPrivateHtmlModal';
      const privInstBtn = button('دستورالعمل ساخت قالب فروشگاهی', () => openInstructionBuilderModal({privateMode: true}));
      toolbar.append(button('ساخت قالب خصوصی', () => privateMetadata('create')), privImportBtn, privInstBtn);
      const grid = document.createElement('div');
      grid.className = 'private-lib-grid';
      if (cards.length) grid.append(...cards);
      else {
        const empty = document.createElement('p');
        empty.style.cssText = 'color:var(--ui-text-muted);font-size:12.5px;margin:10px 0';
        empty.textContent = 'هنوز قالب خصوصی در کتابخانه فروشگاه ذخیره نشده است. می‌توانید یک قالب جدید بسازید یا بسته HTML/ZIP وارد کنید.';
        grid.append(empty);
      }
      modal('کتابخانهٔ قالب‌های خصوصی', toolbar, grid);
      setModalSize('is-wide');
    } catch {
      reportWriteError('خواندن کتابخانهٔ خصوصی انجام نشد.');
    }
  }

  let masterSources = [];
  let registeredPresets = [];
  let masterBusy = false;

  function masterUrl(parameter, id) {
    const url = new URL(data.urls.master, location.origin);
    if (parameter) url.searchParams.set(parameter, id);
    return url;
  }

  async function loadMasterSources() {
    try {
      const response = await fetch(masterUrl());
      if (!response.ok) throw new Error();
      const catalogue = await response.json();
      masterSources = catalogue.templates;
      registeredPresets = catalogue.registered_presets;
      if (catalogue.metrics) renderMasterStats(catalogue.metrics);
      renderTemplates(true);
    } catch {
      showMasterMessage('خواندن قالب‌های Master انجام نشد. دسترسی و تنظیمات پیش‌نمایش را بررسی کنید.');
    }
  }

  function masterImportAlert() {
    let alert = el('masterImportError');
    if (!alert) {
      alert = document.createElement('p');
      alert.id = 'masterImportError';
      alert.setAttribute('role', 'alert');
      el('masterTemplateGrid')?.before(alert);
    }
    return alert;
  }

  function showMasterMessage(message) {
    const alert = masterImportAlert();
    alert.textContent = message;
    alert.hidden = false;
  }

  function showMasterImportError(detail = '') {
    const alert = masterImportAlert();
    alert.textContent = ['فایل قالب وارد نشد.', detail].filter(Boolean).join(' ');
    alert.hidden = false;
  }

  async function rasterizePrototypeImage(source) {
    const prefix = 'data:image/svg+xml;charset=utf-8,';
    const namespace = 'http://www.w3.org/2000/svg';
    const xml = new DOMParser().parseFromString(decodeURIComponent(source.slice(prefix.length)), 'image/svg+xml');
    const svg = xml.documentElement;
    const elements = [...svg.querySelectorAll('*')];
    const tags = new Set(['svg', 'defs', 'linearGradient', 'stop', 'rect', 'circle', 'ellipse', 'path', 'text']);
    const attributes = new Set([
      'xmlns', 'viewBox', 'id', 'x', 'y', 'x1', 'x2', 'y1', 'y2', 'width', 'height', 'cx', 'cy', 'r', 'rx', 'ry',
      'offset', 'stop-color', 'fill', 'fill-opacity', 'stroke', 'stroke-opacity', 'stroke-width', 'opacity', 'd',
      'text-anchor', 'font-family', 'font-size', 'font-weight', 'letter-spacing',
    ]);
    const paints = new Set(['fill', 'stroke', 'stop-color']);
    const validAttribute = attribute => attributes.has(attribute.name) &&
      (!paints.has(attribute.name) || /^(#[0-9a-f]{3,8}|none|url\(#[a-z0-9_-]+\))$/i.test(attribute.value));
    if (xml.doctype || svg.localName !== 'svg' || elements.length > 64 ||
        ![svg, ...elements].every(element => element.namespaceURI === namespace &&
          tags.has(element.localName) && [...element.attributes].every(validAttribute) &&
          [...element.childNodes].every(child => [Node.ELEMENT_NODE, Node.TEXT_NODE].includes(child.nodeType)))) {
      throw new Error('طرح برداری پشتیبانی نمی‌شود.');
    }
    const viewBox = svg.getAttribute('viewBox')?.trim().split(/\s+/).map(Number);
    const [, , width, height] = viewBox || [];
    if (viewBox?.length !== 4 || !viewBox.every(Number.isFinite) || width < 1 || height < 1 ||
        width > 1600 || height > 1600) throw new Error('ابعاد طرح برداری نامعتبر است.');
    svg.setAttribute('width', width);
    svg.setAttribute('height', height);
    // Decode the restricted drawing as an image. Only the resulting PNG leaves the browser.
    const blob = new Blob([new XMLSerializer().serializeToString(svg)], {type: 'image/svg+xml'});
    const url = URL.createObjectURL(blob);
    try {
      const image = new Image();
      image.src = url;
      await image.decode();
      const canvas = document.createElement('canvas');
      canvas.width = Math.ceil(width);
      canvas.height = Math.ceil(height);
      canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
      return canvas.toDataURL('image/png');
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  async function importMasterTemplate(template) {
    const slots = new Set();
    if (template?.format !== 'rastisi-r4-master') {
      const doc = template?.draftDoc ?? template?.doc ?? template;
      const pending = [doc];
      const images = new Map();
      while (pending.length) {
        const value = pending.pop();
        if (!value || typeof value !== 'object') continue;
        if (typeof value.type === 'string' && Array.isArray(value.children)) {
          if (Number.isSafeInteger(value.productSlot) && value.productSlot >= 0) slots.add(value.productSlot);
          const source = value.type === 'image' && value.props?.assetSrc;
          if (typeof source === 'string' && source.startsWith('data:image/svg+xml;charset=utf-8,')) {
            if (!images.has(source)) images.set(source, await rasterizePrototypeImage(source));
            value.props.assetSrc = images.get(source);
          }
        }
        for (const child of Object.values(value)) {
          if (child && typeof child === 'object') pending.push(child);
        }
      }
    }
    if (!slots.size) return changeMaster('import', {template});

    const {body, submit} = templateProductControls([...slots].sort((a, b) => a - b), 'وارد کردن قالب', values => {
      changeMaster('import', {template, product_slots: Object.fromEntries(values)});
    }, {optional: Boolean(isPlatformMaster || !data.products.length)});
    const alert = masterImportAlert();
    alert.hidden = true;
    modal('اتصال به محصولات فروشگاه', body, submit);
    body.append(alert);
  }

  function showImportDiagnosticsModal(template) {
    const report = template.import_diagnostics;
    if (!report) return;
    const body = document.createElement('div');
    const summary = document.createElement('p');
    summary.textContent = `صفحات: ${(report.pages || ['/']).join(' ، ')} · گره‌ها: ${report.source_nodes ?? 0} · رسانه‌های واردشده: ${report.imported_assets ?? 0}`;
    body.append(summary);
    const items = report.diagnostics || [];
    if (!items.length) {
      const ok = document.createElement('p');
      ok.textContent = 'هیچ هشدار یا تبدیل تقریبی ثبت نشده است.';
      body.append(ok);
    } else {
      const list = document.createElement('ul');
      for (const entry of items) {
        const li = document.createElement('li');
        li.textContent = [entry.code, entry.path, entry.detail].filter(Boolean).join(' · ');
        list.append(li);
      }
      body.append(list);
    }
    modal('گزارش تبدیل HTML — ' + template.name, body);
  }

  function openVisualIconPicker(targetInput) {
    const body = document.createElement('div');
    const search = document.createElement('input');
    search.type = 'search';
    search.placeholder = 'جستجو بین ۳۳۵ آیکون (کد RS-xxxx یا نام)...';
    search.style.width = '100%';
    search.style.marginBottom = '10px';
    const grid = document.createElement('div');
    grid.style.display = 'grid';
    grid.style.gridTemplateColumns = 'repeat(auto-fill, minmax(84px, 1fr))';
    grid.style.gap = '8px';
    grid.style.maxHeight = '360px';
    grid.style.overflowY = 'auto';

    const aliasesById = {};
    for (const [alias, cid] of Object.entries(data.premium_icon_aliases || {})) {
      (aliasesById[cid] ||= []).push(alias);
    }
    const allIcons = (data.premium_icons || []).map(cid => ({
      id: cid,
      search: (cid + ' ' + (aliasesById[cid] || []).join(' ')).toLowerCase(),
    }));
    const prefix = data.icon_static_prefix || '/static/rastisi/icons/v3/';

    function renderGrid(query) {
      const q = (query || '').trim().toLowerCase();
      grid.replaceChildren();
      const matched = q ? allIcons.filter(item => item.search.includes(q)) : allIcons;
      for (const item of matched.slice(0, 120)) {
        const tile = document.createElement('button');
        tile.type = 'button';
        tile.className = 'btn-secondary';
        tile.style.display = 'flex';
        tile.style.flexDirection = 'column';
        tile.style.alignItems = 'center';
        tile.style.padding = '6px';
        tile.dataset.iconId = item.id;
        const img = document.createElement('img');
        img.src = prefix + item.id + '.svg';
        img.alt = item.id;
        img.width = 24;
        img.height = 24;
        img.loading = 'lazy';
        const cap = document.createElement('small');
        cap.textContent = item.id;
        tile.append(img, cap);
        tile.addEventListener('click', () => {
          targetInput.value = item.id;
          targetInput.dispatchEvent(new Event('change', {bubbles: true}));
          closeModal();
        });
        grid.append(tile);
      }
    }
    search.addEventListener('input', () => renderGrid(search.value));
    renderGrid('');
    body.append(search, grid);
    modal('انتخابگر بصری آیکون (۳۳۵ آیکون استاندارد)', body);
  }


  function openInstructionBuilderModal({privateMode = false} = {}) {
    const endpoint = privateMode ? data.urls.private_instruction : data.urls.master_instruction;
    if (!endpoint) {
      reportWriteError('دسترسی به سازنده دستورالعمل در این محیط فعال نیست.');
      return;
    }

    const wizard = document.createElement('div');
    wizard.id = 'instructionBuilderModalBody';
    wizard.className = 'ib-wizard';

    const scopeBar = document.createElement('div');
    scopeBar.className = 'ib-scope-bar';
    const scopePill = document.createElement('span');
    scopePill.className = 'ib-scope-pill';
    scopePill.textContent = privateMode
      ? 'محیط فروشگاه (Customer Studio — قالب اختصاصی)'
      : 'کارخانه قالب عمومی (Master Studio — قابل انتشار در گالری)';
    const stepSummary = document.createElement('span');
    stepSummary.id = 'instructionStepCounter';
    stepSummary.style.cssText = 'font-size:11.5px;color:var(--ui-text-muted);font-weight:600';
    scopeBar.append(scopePill, stepSummary);
    wizard.append(scopeBar);

    const STEP_DEFS = [
      {id: 1, label: '۱. اطلاعات کسب‌وکار', title: 'گام ۱: اطلاعات کسب‌وکار و هویت فروشگاه', desc: 'مشخصات برند، حوزه فعالیت و مخاطب هدف را وارد کنید تا دستورالعمل دقیقاً مطابق نیاز شما تولید شود.'},
      {id: 2, label: '۲. طراحی بصری', title: 'گام ۲: سبک، پالت رنگ، فونت و زبان', desc: 'سبک طراحی، رنگ‌های اصلی و تاکیدی، تایپوگرافی، زبان و جهت چیدمان (RTL/LTR) را تنظیم کنید.'},
      {id: 3, label: '۳. صفحات و بخش‌ها', title: 'گام ۳: انتخاب صفحات اصلی قابل طراحی', desc: 'صفحات اصلی قالب را انتخاب کنید. صفحات عملیاتی و حقوقی فروشگاه به‌صورت خودکار و امن توسط راستی‌سی تأمین می‌شوند.'},
      {id: 4, label: '۴. نیازمندی‌های تکمیلی', title: 'گام ۴: جزئیات سربرگ، پاورقی، کارت محصول و واکنش‌گرایی', desc: 'الزامات ساختاری و نکات اختصاصی برای طراح یا مدل هوش مصنوعی را مشخص کنید.'},
      {id: 5, label: '۵. دستورالعمل نهایی', title: 'گام ۵: تولید، بررسی، کپی و دانلود دستورالعمل کامل', desc: 'مدل یا مخاطب هدف را انتخاب کنید، دستورالعمل منطبق با موتور زنده R4 را تولید کرده و کپی یا دانلود نمایید.'},
    ];

    const stepper = document.createElement('div');
    stepper.className = 'ib-stepper';
    stepper.setAttribute('role', 'tablist');
    stepper.setAttribute('aria-label', 'مراحل سازنده دستورالعمل قالب');
    wizard.append(stepper);

    let hasValidInstruction = false;
    let instructionStale = false;
    let instructionRequestId = 0;
    let currentStep = 1;
    let generateBtn;
    let previewArea;

    const markInputsEdited = () => {
      instructionRequestId += 1;
      if (generateBtn) generateBtn.disabled = false;
      if (hasValidInstruction || (previewArea && previewArea.value.trim().length > 0)) {
        hasValidInstruction = false;
        instructionStale = true;
        if (previewArea) previewArea.dataset.stale = 'true';
        syncOutputActions();
      }
    };

    const mkField = (parent, labelText, {type = 'text', value = '', placeholder = '', rows = 2, choices = null, span2 = false, hint = '', id = ''} = {}) => {
      const wrap = document.createElement('label');
      wrap.className = 'ib-field' + (span2 ? ' ib-span-2' : '');
      const span = document.createElement('span');
      span.textContent = labelText;
      let ctrl;
      if (choices) {
        ctrl = document.createElement('select');
        for (const [val, txt] of choices) ctrl.add(new Option(txt, val));
        ctrl.value = value;
      } else if (type === 'textarea') {
        ctrl = document.createElement('textarea');
        ctrl.rows = rows;
        ctrl.placeholder = placeholder;
        ctrl.value = value;
      } else {
        ctrl = document.createElement('input');
        ctrl.type = type;
        ctrl.placeholder = placeholder;
        ctrl.value = value;
      }
      if (id) ctrl.id = id;
      ctrl.addEventListener('input', markInputsEdited);
      ctrl.addEventListener('change', markInputsEdited);
      wrap.append(span, ctrl);
      if (hint) {
        const sm = document.createElement('small');
        sm.textContent = hint;
        wrap.append(sm);
      }
      parent.append(wrap);
      return ctrl;
    };

    const makePanel = (stepDef) => {
      const panel = document.createElement('section');
      panel.className = 'ib-step-panel';
      panel.dataset.ibStep = String(stepDef.id);
      panel.setAttribute('role', 'tabpanel');
      const head = document.createElement('div');
      head.className = 'ib-step-head';
      const h3 = document.createElement('h3');
      h3.textContent = stepDef.title;
      const p = document.createElement('p');
      p.textContent = stepDef.desc;
      head.append(h3, p);
      panel.append(head);
      wizard.append(panel);
      return panel;
    };

    // ---- STEP 1: Business Info ----
    const panel1 = makePanel(STEP_DEFS[0]);
    const g1 = document.createElement('div');
    g1.className = 'ib-grid-2';
    const nameInp = mkField(g1, 'نام قالب', {id: 'ibTemplateName', placeholder: 'مثلاً فروشگاه قهوه تخصصی، بوتیک پوشاک، لوازم دیجیتال'});
    const industryInp = mkField(g1, 'صنف / دسته‌بندی کسب‌وکار', {id: 'ibIndustry', placeholder: 'مثلاً قهوه و نوشیدنی، پوشاک، لوازم خانگی، کتاب'});
    const bizDescInp = mkField(g1, 'توضیحات کسب‌وکار و محصولات', {id: 'ibBusinessDesc', type: 'textarea', rows: 3, span2: true, placeholder: 'معرفی کوتاه فروشگاه، محصولات اصلی، مزیت رقابتی و حس‌وحال برند'});
    const audienceInp = mkField(g1, 'مخاطب هدف', {id: 'ibTargetAudience', placeholder: 'مثلاً علاقه‌مندان قهوه موج سوم، خریداران B2C، جوانان'});
    const identityInp = mkField(g1, 'هویت و الزامات کلیدی فروشگاه', {id: 'ibStoreIdentity', placeholder: 'مثلاً ارسال سریع، ضمانت اصالت، پشتیبانی تلفنی، فروش عمده و تکی'});
    panel1.append(g1);

    // ---- STEP 2: Visual Design ----
    const panel2 = makePanel(STEP_DEFS[1]);
    const g2Top = document.createElement('div');
    g2Top.className = 'ib-grid-2';
    const styleInp = mkField(g2Top, 'سبک طراحی', {id: 'ibStyle', placeholder: 'مثلاً مینیمال گرم، ادیتوریال مدرن، لوکس تیره، فروشگاهی پرانرژی'});
    const typoInp = mkField(g2Top, 'ترجیحات فونت و تایپوگرافی', {id: 'ibTypography', placeholder: 'مثلاً Vazirmatn با تیترهای بولد و سلسله‌مراتب خوانا'});
    const langSel = mkField(g2Top, 'زبان دستورالعمل', {id: 'ibLang', value: 'fa', choices: [['fa', 'فارسی (FA)'], ['en', 'English (EN)']]});
    const localeSel = mkField(g2Top, 'زبان فروشگاه', {id: 'ibStoreLocale', value: 'fa', choices: [['fa', 'فارسی (FA)'], ['en', 'English (EN)']]});
    const dirSel = mkField(g2Top, 'جهت چیدمان فروشگاه', {id: 'ibDirection', value: '', choices: [['', 'پیش‌فرض زبان فروشگاه'], ['rtl', 'راست‌به‌چپ (RTL)'], ['ltr', 'چپ‌به‌راست (LTR)']]});
    const syncDefaultDirection = () => {
      dirSel.options[0].textContent = localeSel.value === 'en' ? 'پیش‌فرض فروشگاه (LTR)' : 'پیش‌فرض فروشگاه (RTL)';
    };
    localeSel.addEventListener('change', syncDefaultDirection);
    syncDefaultDirection();
    panel2.append(g2Top);

    const paletteBox = document.createElement('div');
    paletteBox.id = 'instructionPaletteEditor';
    paletteBox.className = 'ib-palette-box';
    const palTitle = document.createElement('div');
    palTitle.style.cssText = 'font-weight:700;font-size:12.5px';
    palTitle.textContent = 'ویرایشگر بصری پالت رنگ (همگام با متن ترجیحات رنگ)';
    const palGrid = document.createElement('div');
    palGrid.className = 'ib-palette-grid';
    const paletteDefaults = [
      ['primary', 'رنگ اصلی (Primary)', '#1B3A6B'],
      ['secondary', 'رنگ ثانویه (Secondary)', '#335C9E'],
      ['accent', 'رنگ تاکیدی (Accent)', '#0F766E'],
      ['background', 'پس‌زمینه (Background)', '#FAF8F5'],
      ['surface', 'سطح کارت (Surface)', '#FFFFFF'],
      ['text', 'متن اصلی (Text)', '#1C1917'],
    ];
    const colorPickers = {};
    let colorInp;
    const syncPaletteToText = () => {
      if (!colorInp) return;
      colorInp.value = Object.entries(colorPickers).map(([k, inp]) => `--${k}: ${inp.value}`).join(' | ');
      markInputsEdited();
    };
    for (const [key, label, defHex] of paletteDefaults) {
      const card = document.createElement('div');
      card.className = 'ib-palette-card';
      const picker = document.createElement('input');
      picker.type = 'color';
      picker.value = defHex;
      picker.dataset.paletteToken = key;
      picker.setAttribute('aria-label', label);
      const meta = document.createElement('div');
      meta.className = 'ib-palette-meta';
      const lbl = document.createElement('span');
      lbl.textContent = label;
      const hexInp = document.createElement('input');
      hexInp.type = 'text';
      hexInp.className = 'ib-palette-hex';
      hexInp.value = defHex;
      hexInp.maxLength = 7;
      hexInp.setAttribute('aria-label', label + ' hex');
      picker.addEventListener('input', () => {
        hexInp.value = picker.value.toUpperCase();
        syncPaletteToText();
      });
      const handleHexChange = () => {
        const val = hexInp.value.trim();
        if (/^#[0-9a-fA-F]{6}$/.test(val)) {
          picker.value = val;
          syncPaletteToText();
        } else {
          markInputsEdited();
        }
      };
      hexInp.addEventListener('input', handleHexChange);
      hexInp.addEventListener('change', handleHexChange);
      colorPickers[key] = picker;
      meta.append(lbl, hexInp);
      card.append(picker, meta);
      palGrid.append(card);
    }
    paletteBox.append(palTitle, palGrid);
    colorInp = mkField(paletteBox, 'ترجیحات متنی رنگ (قابل ویرایش مستقیم)', {id: 'ibColorPrefs', type: 'textarea', rows: 2, placeholder: 'مثلاً پالت متعادل با کنتراست حداقل 4.5:1'});
    syncPaletteToText();
    panel2.append(paletteBox);

    const g2Bot = document.createElement('div');
    g2Bot.className = 'ib-grid-2';
    const visualRefInp = mkField(g2Bot, 'مراجع بصری و نکات طراحی', {id: 'ibVisualRefs', type: 'textarea', rows: 2, placeholder: 'مثلاً فضای سفید کافی، گوشه‌های گرد نرم، کارت‌های تمیز'});
    const mediaInp = mkField(g2Bot, 'ترجیحات تصاویر و آیکون‌ها', {id: 'ibMediaPrefs', type: 'textarea', rows: 2, placeholder: 'تصاویر محلی PNG/JPEG/WebP در assets/ و آیکون‌های استاندارد RS-xxxx'});
    panel2.append(g2Bot);

    // ---- STEP 3: Pages & Sections ----
    const panel3 = makePanel(STEP_DEFS[2]);
    const pagesGrid = document.createElement('div');
    pagesGrid.className = 'ib-pages-grid';
    const principalPages = [
      ['/', 'صفحه اصلی (Homepage)', true],
      ['/products', 'فهرست محصولات (Product Listing)', true],
      ['/product-detail', 'جزئیات محصول (Product Details)', true],
      ['/collections', 'دسته‌بندی‌ها (Categories)', true],
      ['/brands', 'برندها (Brands)', false],
      ['/journal', 'وبلاگ / مجله (Blog)', false],
      ['/landing', 'صفحه فرود (Landing Page)', false],
      ['/about', 'درباره ما (About Us)', true],
      ['/contact', 'تماس با ما (Contact)', false],
    ];
    const pageChecks = principalPages.map(([slug, label, checked]) => {
      const chip = document.createElement('label');
      chip.className = 'ib-page-chip';
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = slug;
      cb.checked = checked;
      cb.addEventListener('change', markInputsEdited);
      const txt = document.createElement('div');
      const strong = document.createElement('strong');
      strong.textContent = label;
      const code = document.createElement('code');
      code.textContent = slug;
      txt.append(strong, code);
      chip.append(cb, txt);
      pagesGrid.append(chip);
      return cb;
    });
    panel3.append(pagesGrid);

    const g3 = document.createElement('div');
    g3.className = 'ib-grid-2';
    const customPagesInp = mkField(g3, 'صفحات سفارشی تکمیلی (اختیاری)', {id: 'ibCustomPages', placeholder: 'مثلاً /faq, /lookbook, /stores', hint: 'مسیرها را با ویرگول جدا کنید.'});
    const pageReqInp = mkField(g3, 'توضیحات و نیازمندی‌های اختصاصی صفحات', {id: 'ibPageRequirements', type: 'textarea', rows: 2, placeholder: 'مثلاً در صفحه درباره ما داستان برند و تایم‌لاین نمایش داده شود'});
    panel3.append(g3);

    const sysBox = document.createElement('div');
    sysBox.id = 'ibSystemPagesNotice';
    sysBox.className = 'ib-system-box';
    sysBox.innerHTML = '<strong>تفکیک صفحات اصلی طراحی از صفحات عملیاتی استاندارد راستی‌سی:</strong><br>' +
      'صفحات عملیاتی و امن فروشگاه شامل <strong>سبد خرید (/cart/)</strong>، <strong>تسویه‌حساب (/checkout/)</strong>، <strong>درگاه پرداخت امن</strong>، ' +
      '<strong>ورود و ثبت‌نام (/account/login/)</strong>، <strong>حساب کاربری و نشانی‌ها (/account/)</strong>، <strong>سفارش‌ها</strong>، ' +
      '<strong>علاقه‌مندی‌ها (/account/wishlist/)</strong>، <strong>صفحات حقوقی</strong> و <strong>صفحه ۴۰۴</strong> به‌صورت خودکار توسط موتور فروشگاه راستی‌سی تأمین شده و از سیستم طراحی (Global Design System) قالب شما ارث‌بری می‌کنند. نیازی به طراحی یا پیاده‌سازی بک‌اند جداگانه برای آن‌ها نیست.';
    panel3.append(sysBox);

    // ---- STEP 4: Detailed Requirements ----
    const panel4 = makePanel(STEP_DEFS[3]);
    const g4 = document.createElement('div');
    g4.className = 'ib-grid-2';
    const headerInp = mkField(g4, 'الزامات سربرگ مشترک (Header)', {id: 'ibHeaderReq', type: 'textarea', rows: 2, placeholder: 'لوگو، منوی اصلی، جستجو، حساب کاربری و سبد خرید'});
    const footerInp = mkField(g4, 'الزامات پاورقی مشترک (Footer)', {id: 'ibFooterReq', type: 'textarea', rows: 2, placeholder: 'معرفی برند، لینک‌های سریع، اطلاعات تماس و کپی‌رایت'});
    const navInp = mkField(g4, 'ساختار منوهای ناوبری', {id: 'ibNavReq', type: 'textarea', rows: 2, placeholder: 'خانه، محصولات، دسته‌بندی‌ها، برندها، درباره ما، تماس'});
    const mobileNavInp = mkField(g4, 'ناوبری موبایل (Mobile Navigation)', {id: 'ibMobileNavReq', type: 'textarea', rows: 2, placeholder: 'دکمه منوی کشویی موبایل با data-r4-element="mobile_nav" و دسترسی سریع به سبد'});
    const homeSecInp = mkField(g4, 'بخش‌های صفحه اصلی (Homepage Sections)', {id: 'ibHomeSections', type: 'textarea', rows: 2, placeholder: 'بنر قهرمان، نوار اعتماد، دسته‌بندی‌های منتخب، محصولات پرفروش، بنر تبلیغاتی، دیدگاه‌ها'});
    const cardInp = mkField(g4, 'طراحی کارت محصول (Product Card)', {id: 'ibProductCard', type: 'textarea', rows: 2, placeholder: 'تصویر، عنوان، قیمت، تخفیف، وضعیت موجودی، دکمه افزودن به سبد و علاقه‌مندی'});
    const catBrandInp = mkField(g4, 'نمایش دسته‌بندی‌ها و برندها', {id: 'ibCatBrand', type: 'textarea', rows: 2, placeholder: 'کارت‌های تصویری دسته‌بندی با عنوان واضح و نوار لوگو/نام برندها'});
    const promoInp = mkField(g4, 'بنرها و پیشنهادهای تبلیغاتی', {id: 'ibPromoBanners', type: 'textarea', rows: 2, placeholder: 'بنر تمام‌عرض میانی، پیشنهاد شگفت‌انگیز با برچسب تخفیف'});
    const pdpInp = mkField(g4, 'نمایش اطلاعات جزئیات محصول (PDP)', {id: 'ibPdpReq', type: 'textarea', rows: 2, placeholder: 'گالری، عنوان، قیمت، انتخاب تنوع، تعداد، توضیحات، مشخصات فنی و محصولات مرتبط'});
    const respInp = mkField(g4, 'الزامات واکنش‌گرایی (Responsive)', {id: 'ibResponsiveReq', type: 'textarea', rows: 2, placeholder: 'نمایش تمیز بدون اسکرول افقی در 1440، 1200، 1024، 768، 390 و 360px'});
    const dataBindingInp = mkField(g4, 'انتظارات اتصال داده (اختیاری)', {id: 'ibDataBindings', type: 'textarea', rows: 2, placeholder: 'مثلاً اتصال کارت‌های محصول به جایگاه قابل حمل و شبکه کاتالوگ زنده (catalog_grid)'});
    const specialRestrInp = mkField(g4, 'محدودیت‌های ویژه و قواعد اختصاصی (اختیاری)', {id: 'ibSpecialRestrictions', type: 'textarea', rows: 2, placeholder: 'مثلاً عدم استفاده از عکس‌های نامرتبط، حفظ کنتراست بالا و بدون انیمیشن سنگین'});
    const extraInp = mkField(g4, 'دستورالعمل‌های تکمیلی برای طراح یا هوش مصنوعی', {id: 'ibExtraReq', type: 'textarea', rows: 3, span2: true, placeholder: 'هر نکته خاص دیگر برای تولید دقیق‌تر بسته HTML/ZIP'});
    panel4.append(g4);

    // ---- STEP 5: Generated Instruction ----
    const panel5 = makePanel(STEP_DEFS[4]);
    const top5 = document.createElement('div');
    top5.className = 'ib-preview-toolbar';
    const providerWrap = document.createElement('div');
    providerWrap.style.cssText = 'flex:1;min-width:220px';
    const providerSel = mkField(providerWrap, 'مخاطب / مدل هوش مصنوعی هدف', {
      id: 'ibProvider',
      value: 'universal',
      choices: [
        ['universal', 'استاندارد همگانی (انسان و تمام مدل‌های AI)'],
        ['developer', 'توسعه‌دهنده فرانت‌اند'],
        ['chatgpt', 'ChatGPT'],
        ['gemini', 'Gemini'],
        ['claude', 'Claude'],
      ],
    });
    const actionBtns5 = document.createElement('div');
    actionBtns5.className = 'ib-preview-actions';

    const statusLine = document.createElement('div');
    statusLine.id = 'instructionBuilderStatus';
    statusLine.setAttribute('role', 'status');
    statusLine.style.cssText = 'font-size:12px;font-weight:600;color:var(--ui-text-muted)';
    statusLine.textContent = 'برای دریافت دستورالعمل کامل و خودکفا، روی «تولید دستورالعمل» کلیک کنید.';

    const reviewBox = document.createElement('div');
    reviewBox.id = 'ibReviewSummary';
    reviewBox.className = 'ib-review-box';
    reviewBox.style.display = 'none';

    const previewLangBar = document.createElement('div');
    previewLangBar.className = 'ib-preview-lang-bar';
    previewLangBar.style.display = 'none';
    let lastCompiledFa = '';
    let lastCompiledEn = '';
    let lastCompiledContract = null;
    let activePreviewLang = 'fa';
    let lastValidationValid = false;

    const previewFaBtn = button('مشاهده خروجی فارسی (FA)', () => {
      if (!lastCompiledFa) return;
      activePreviewLang = 'fa';
      previewArea.value = lastCompiledFa;
      previewArea.dir = 'rtl';
      previewFaBtn.classList.add('is-active');
      previewEnBtn.classList.remove('is-active');
    }, 'btn-secondary');
    previewFaBtn.id = 'ibPreviewLangFa';

    const previewEnBtn = button('View English Output (EN)', () => {
      if (!lastCompiledEn) return;
      activePreviewLang = 'en';
      previewArea.value = lastCompiledEn;
      previewArea.dir = 'ltr';
      previewEnBtn.classList.add('is-active');
      previewFaBtn.classList.remove('is-active');
    }, 'btn-secondary');
    previewEnBtn.id = 'ibPreviewLangEn';
    previewLangBar.append(previewFaBtn, previewEnBtn);

    const renderReviewSummary = (res) => {
      const rv = res.review_summary;
      const val = res.validation || {};
      if (!rv) {
        reviewBox.style.display = 'none';
        return;
      }
      const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
      reviewBox.style.display = '';
      const statusCode = String(val.status || rv.validation_status || 'UNVERIFIED');
      const badgeCls = statusCode === 'READY' ? 'is-ready' : (statusCode === 'READY_WITH_WARNINGS' ? 'is-warn' : 'is-err');
      const pagesHtml = (rv.pages || []).map(p => `<code>${esc(p.filename)}</code> (${esc(p.route)})`).join(' · ');
      const diags = val.diagnostics || [];
      const diagHtml = diags.length
        ? `<div class="ib-review-diags"><strong>تشخیص‌های اعتبارسنجی (${diags.length}):</strong><ul>` +
          diags.map(d => `<li><strong>[${esc(d.severity)}] ${esc(d.code)}</strong> (${esc(d.requirement_id)}): ${esc(d.reason_fa || d.reason_en)}</li>`).join('') +
          '</ul></div>'
        : '';
      reviewBox.innerHTML =
        `<div class="ib-review-head">` +
          `<span id="ibValidationBadge" class="ib-val-badge ${badgeCls}">${esc(statusCode)}</span>` +
          `<span class="ib-digest-chip">Contract Digest: <code id="ibContractDigest">${esc(rv.contract_digest || res.contract_digest || '')}</code></span>` +
          `<span class="ib-digest-chip">Registry: <code id="ibRegistryDigest">${esc(rv.registry_digest || res.registry_digest || '')}</code></span>` +
          `<span class="ib-digest-chip">الزامات: <strong>${esc(String(rv.requirement_count || 0))}</strong></span>` +
        `</div>` +
        `<div class="ib-review-grid">` +
          `<div><strong>زبان دستورالعمل</strong> <code>${esc(rv.instruction_language)}</code></div>` +
          `<div><strong>زبان فروشگاه</strong> <code>${esc(rv.store_locale)}</code></div>` +
          `<div><strong>جهت فروشگاه</strong> <code>${esc(rv.direction)}</code></div>` +
          `<div><strong>دامنه قالب</strong> <code>${esc(rv.scope)}</code></div>` +
          `<div><strong>صفحات (${(rv.pages || []).length}):</strong> ${pagesHtml}</div>` +
          `<div><strong>اجزای تجاری و اتصال داده:</strong> ${esc(String(rv.commercial_summary?.native_element_types_count || 58))} عنصر بومی · ${esc(String(rv.commercial_summary?.direct_bindings_count || 12))} Binding مستقیم · ${esc(String(rv.commercial_summary?.product_slots_count ?? 4))} جایگاه محصول</div>` +
          `<div><strong>پروفایل CSS و سقف‌ها:</strong> ${esc(String(rv.css_summary?.supported_properties_count || 55))} ویژگی CSS · حداکثر عمق کانتینر ${esc(String(rv.css_summary?.max_container_nesting || 6))} · سقف بومی ${esc(String(rv.limits?.native_max_nodes || 1536))} گره</div>` +
          `<div><strong>مانیفست رسانه:</strong> ${esc(String(rv.assets_count || 0))} فایل محلی تعریف‌شده (PNG/JPEG/WebP)</div>` +
        `</div>` +
        diagHtml;
    };

    previewArea = document.createElement('textarea');
    previewArea.id = 'instructionBuilderPreview';
    previewArea.className = 'ib-preview-area';
    previewArea.rows = 15;
    previewArea.readOnly = true;
    previewArea.placeholder = 'پس از زدن «تولید دستورالعمل»، متن کامل و خودکفای دستورالعمل فنی منطبق با قرارداد زنده R4 اینجا نمایش داده می‌شود...';

    const collectPayload = () => {
      const selectedPages = pageChecks.filter(cb => cb.checked).map(cb => cb.value);
      const customPages = customPagesInp.value.split(',').map(s => s.trim()).filter(Boolean).map(p => p.startsWith('/') ? p : '/' + p);
      const mergedPages = [...new Set([...selectedPages, ...customPages])];
      return {
        template_name: nameInp.value.trim(),
        industry: industryInp.value.trim(),
        business_description: bizDescInp.value.trim(),
        target_audience: audienceInp.value.trim(),
        store_identity: identityInp.value.trim(),
        style: styleInp.value.trim(),
        instruction_language: langSel.value,
        store_locale: localeSel.value,
        direction: dirSel.value || null,
        provider: providerSel.value,
        pages: mergedPages.length ? mergedPages : ['/'],
        page_requirements: pageReqInp.value.trim(),
        header_requirements: headerInp.value.trim(),
        footer_requirements: footerInp.value.trim(),
        navigation_structure: navInp.value.trim(),
        mobile_navigation: mobileNavInp.value.trim(),
        homepage_sections: homeSecInp.value.trim(),
        product_card_requirements: cardInp.value.trim(),
        category_brand_presentation: catBrandInp.value.trim(),
        promotional_banners: promoInp.value.trim(),
        product_detail_requirements: pdpInp.value.trim(),
        color_preferences: colorInp.value.trim(),
        typography_preferences: typoInp.value.trim(),
        visual_references: visualRefInp.value.trim(),
        media_requirements: mediaInp.value.trim(),
        responsive_requirements: respInp.value.trim(),
        data_binding_expectations: dataBindingInp.value.trim(),
        special_restrictions: specialRestrInp.value.trim(),
        additional_instructions: extraInp.value.trim(),
      };
    };

    generateBtn = button('تولید دستورالعمل', async () => {
      const requestId = ++instructionRequestId;
      const sentPayload = JSON.stringify(collectPayload());
      generateBtn.disabled = true;
      hasValidInstruction = false;
      instructionStale = false;
      delete previewArea.dataset.stale;
      syncOutputActions();
      statusLine.textContent = 'در حال تولید دستورالعمل منطبق با موتور زنده R4...';
      try {
        const resp = await fetch(endpoint, {
          method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': data.csrf},
          body: sentPayload,
        });
        const res = await resp.json();
        if (requestId !== instructionRequestId || JSON.stringify(collectPayload()) !== sentPayload) {
          return;
        }
        if (!resp.ok || !res.ok || !res.instruction) {
          hasValidInstruction = false;
          instructionStale = false;
          previewArea.value = '';
          statusLine.textContent = 'تولید دستورالعمل ناموفق بود. لطفاً دوباره تلاش کنید.';
          syncOutputActions();
          return;
        }
        lastCompiledFa = res.instruction_fa || res.instruction || '';
        lastCompiledEn = res.instruction_en || res.instruction || '';
        lastCompiledContract = res.canonical_contract || null;
        activePreviewLang = res.lang === 'en' ? 'en' : 'fa';
        lastValidationValid = !res.validation || res.validation.valid !== false;
        previewArea.value = activePreviewLang === 'en' ? lastCompiledEn : lastCompiledFa;
        previewArea.dir = activePreviewLang === 'en' ? 'ltr' : 'rtl';
        previewLangBar.style.display = (lastCompiledFa && lastCompiledEn) ? '' : 'none';
        previewFaBtn.classList.toggle('is-active', activePreviewLang === 'fa');
        previewEnBtn.classList.toggle('is-active', activePreviewLang === 'en');
        renderReviewSummary(res);
        hasValidInstruction = lastValidationValid;
        instructionStale = false;
        delete previewArea.dataset.stale;
        const valStatus = res.validation?.status || 'READY';
        const cDigest = res.contract_digest || res.review_summary?.contract_digest || '';
        statusLine.textContent = lastValidationValid
          ? `دستورالعمل کامل آماده است · وضعیت ${valStatus} · امضا ${cDigest} · استاندارد v${res.standard_version}`
          : `اعتبارسنجی پیش از خروجی خطای مسدودکننده شناسایی کرد (${valStatus})؛ لطفاً خطاهای لیست‌شده را اصلاح و دوباره تولید کنید.`;
        generateBtn.textContent = 'تولید مجدد دستورالعمل';
        syncOutputActions();
      } catch {
        if (requestId !== instructionRequestId) return;
        hasValidInstruction = false;
        instructionStale = false;
        statusLine.textContent = 'خطای شبکه هنگام تولید دستورالعمل رخ داد.';
        syncOutputActions();
      } finally {
        if (requestId === instructionRequestId) {
          generateBtn.disabled = false;
        }
      }
    }, 'btn-primary');
    generateBtn.id = 'btnGenerateInstruction';

    const copyBtn = button('کپی کامل دستورالعمل', async () => {
      if (!hasValidInstruction || instructionStale || !previewArea.value.trim()) return;
      try {
        await navigator.clipboard.writeText(previewArea.value);
        statusLine.textContent = 'دستورالعمل کامل در حافظه کپی شد.';
      } catch {
        previewArea.select();
        statusLine.textContent = 'متن انتخاب شد؛ با Ctrl+C کپی کنید.';
      }
    });
    copyBtn.id = 'btnCopyInstruction';

    const downloadInstBtn = button('دانلود دستورالعمل (.md)', () => {
      if (!hasValidInstruction || instructionStale || !previewArea.value.trim()) return;
      const blob = new Blob([previewArea.value], {type: 'text/markdown;charset=utf-8'});
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `rastisi-instruction-${activePreviewLang}.md`;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    downloadInstBtn.id = 'btnDownloadInstruction';

    const downloadJsonBtn = button('دانلود قرارداد (.json)', () => {
      if (!hasValidInstruction || instructionStale || !lastCompiledContract) return;
      const blob = new Blob([JSON.stringify(lastCompiledContract, null, 2)], {type: 'application/json;charset=utf-8'});
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `rastisi-canonical-contract-${activePreviewLang}.json`;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, 'btn-secondary');
    downloadJsonBtn.id = 'btnDownloadContractJson';

    function syncOutputActions() {
      const valid = Boolean(hasValidInstruction && !instructionStale && previewArea.value.trim().length > 0);
      copyBtn.disabled = !valid;
      downloadInstBtn.disabled = !valid;
      downloadJsonBtn.disabled = !valid || !lastCompiledContract;
      if (instructionStale) {
        reviewBox.style.display = 'none';
        previewLangBar.style.display = 'none';
        statusLine.textContent = 'ورودی‌های مراحل قبل تغییر کرده و دستورالعمل قبلی نامعتبر شد؛ برای فعال‌سازی کپی و دانلود، روی «تولید مجدد دستورالعمل» کلیک کنید.';
      }
    }
    syncOutputActions();

    actionBtns5.append(generateBtn, copyBtn, downloadInstBtn, downloadJsonBtn);
    top5.append(providerWrap, actionBtns5);

    const downloadsRow = document.createElement('div');
    downloadsRow.className = 'ib-downloads-bar';
    const dlLink = (label, query) => {
      const a = document.createElement('a');
      a.className = 'btn-secondary';
      a.href = endpoint + query;
      a.textContent = label;
      return a;
    };
    downloadsRow.append(
      dlLink('دانلود استاندارد فنی (فارسی)', '?download=standard_fa'),
      dlLink('دانلود استاندارد فنی (English)', '?download=standard_en'),
      dlLink('دانلود راهنمای توسعه‌دهنده', '?download=dev_guide'),
      dlLink('دانلود بسته نمونه سازگار (.zip)', '?download=example_zip&lang=fa'),
    );
    panel5.append(top5, statusLine, reviewBox, previewLangBar, previewArea, downloadsRow);

    // ---- Stepper & Navigation Bar ----
    const panels = [panel1, panel2, panel3, panel4, panel5];
    const stepButtons = STEP_DEFS.map(def => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ib-step-btn';
      btn.dataset.ibStepBtn = String(def.id);
      btn.setAttribute('role', 'tab');
      const num = document.createElement('span');
      num.className = 'ib-step-num';
      num.textContent = String(def.id);
      const lbl = document.createElement('span');
      lbl.className = 'ib-step-label';
      lbl.textContent = def.label.replace(/^[۱-۵]\.\s*/, '');
      btn.append(num, lbl);
      btn.addEventListener('click', () => goToStep(def.id));
      stepper.append(btn);
      return btn;
    });

    const navBar = document.createElement('div');
    navBar.className = 'ib-nav-bar';
    const prevBtn = button('مرحله قبل', () => goToStep(currentStep - 1));
    prevBtn.id = 'btnInstructionPrevStep';
    const nextBtn = button('مرحله بعد', () => goToStep(currentStep + 1), 'btn-primary');
    nextBtn.id = 'btnInstructionNextStep';
    navBar.append(prevBtn, nextBtn);
    wizard.append(navBar);

    function goToStep(stepNum) {
      currentStep = Math.max(1, Math.min(5, stepNum));
      panels.forEach((p, idx) => {
        p.hidden = (idx + 1) !== currentStep;
      });
      stepButtons.forEach((b, idx) => {
        const s = idx + 1;
        b.classList.toggle('is-active', s === currentStep);
        b.classList.toggle('is-done', s < currentStep);
        b.setAttribute('aria-selected', String(s === currentStep));
      });
      stepSummary.textContent = `گام ${currentStep} از ۵`;
      prevBtn.disabled = currentStep === 1;
      nextBtn.hidden = currentStep === 5;
      el('modalBody').scrollTop = 0;
    }

    modal('سازنده دستورالعمل طراحی قالب فروشگاهی', wizard);
    setModalSize('is-instruction-wizard');
    goToStep(1);
  }

  function openHtmlImportModal({privateMode = false} = {}) {
    const targetEndpoint = () => privateMode ? privateUrl() : masterUrl();
    const scopeErrorMsg = privateMode
      ? 'دسترسی مجاز برای ورود قالب خصوصی در این فروشگاه وجود ندارد.'
      : 'دسترسی مجاز برای ورود قالب در Master Studio وجود ندارد.';
    const body = document.createElement('div');
    const fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.accept = '.html,.htm,.zip';
    fileInput.id = 'masterHtmlImportFile';
    const fileLabel = document.createElement('label');
    fileLabel.textContent = 'فایل HTML یا بسته ZIP';
    fileLabel.append(fileInput);
    body.append(fileLabel);

    const nameInp = field(body, 'نام قالب', '');
    nameInp.maxLength = 120;
    const industryInp = field(body, 'صنف', '');
    industryInp.maxLength = 60;
    const styleInp = field(body, 'سبک', '');
    styleInp.maxLength = 60;

    const statusBox = document.createElement('div');
    statusBox.id = 'masterHtmlPreflightBox';
    statusBox.setAttribute('role', 'alert');
    const slotsBox = document.createElement('div');
    slotsBox.id = 'masterHtmlSlotsBox';
    const slotSelects = new Map();
    body.append(statusBox, slotsBox);

    let htmlImportBusy = false;
    let analyzedSignature = null;
    let analyzedPackageSha256 = '';
    let preflightValid = false;
    let preflightOutcome = null;
    let warningsAccepted = false;
    let preflightRequestId = 0;
    const fileSignature = file => file ? `${file.name}:${file.size}:${file.lastModified}` : '';

    let analyzeBtn;
    let importBtn;
    const syncButtons = () => {
      const file = fileInput.files[0];
      const sig = fileSignature(file);
      if (analyzeBtn) analyzeBtn.disabled = htmlImportBusy || !file;
      if (importBtn) {
        const readyToConvert = Boolean(
          file && preflightValid && analyzedSignature === sig && analyzedPackageSha256 &&
          (preflightOutcome === 'READY' || (preflightOutcome === 'READY_WITH_WARNINGS' && warningsAccepted))
        );
        importBtn.hidden = !readyToConvert;
        importBtn.style.display = readyToConvert ? '' : 'none';
        importBtn.disabled = htmlImportBusy || !readyToConvert;
      }
    };

    function resetPreflightState() {
      analyzedSignature = null;
      analyzedPackageSha256 = '';
      preflightValid = false;
      preflightOutcome = null;
      warningsAccepted = false;
      preflightRequestId += 1;
      slotsBox.replaceChildren();
      slotSelects.clear();
      statusBox.textContent = '';
      syncButtons();
    }

    fileInput.addEventListener('change', resetPreflightState);

    const setBusy = busy => {
      htmlImportBusy = busy;
      syncButtons();
    };

    analyzeBtn = button('بررسی بسته و شناسایی عناصر', async () => {
      if (htmlImportBusy) return;
      const file = fileInput.files[0];
      if (!file) {
        statusBox.textContent = 'ابتدا یک فایل HTML یا ZIP انتخاب کنید.';
        syncButtons();
        return;
      }
      resetPreflightState();
      const requestId = ++preflightRequestId;
      const targetSignature = fileSignature(file);
      statusBox.textContent = 'در حال بررسی بسته...';
      setBusy(true);
      try {
        const formData = new FormData();
        formData.append('action', 'analyze_html');
        formData.append('file', file);
        const response = await fetch(targetEndpoint(), {
          method: 'POST',
          headers: {'X-CSRFToken': data.csrf},
          body: formData,
        });
        let result = null;
        try {
          result = await response.json();
        } catch {
          result = null;
        }
        if (requestId !== preflightRequestId || fileSignature(fileInput.files[0]) !== targetSignature) {
          return;
        }
        const renderHtmlError = (prefix, resObj, statusCode) => {
          statusBox.replaceChildren();
          const msg = statusCode === 403 || statusCode === 404
            ? scopeErrorMsg
            : (resObj?.message_fa || [resObj?.path, resObj?.error].filter(Boolean).join(' ') || `خطای سرور (${statusCode})`);
          const mainMsg = document.createElement('p');
          mainMsg.style.cssText = 'margin:4px 0;color:var(--ui-danger);font-weight:600';
          mainMsg.textContent = prefix + msg;
          statusBox.append(mainMsg);
          if (resObj?.remediation_fa) {
            const rem = document.createElement('p');
            rem.style.cssText = 'margin:4px 0;font-size:11.5px;color:var(--ui-text-muted)';
            rem.textContent = 'راهکار: ' + resObj.remediation_fa;
            statusBox.append(rem);
          }
          if (resObj?.error || resObj?.path) {
            const details = document.createElement('details');
            const summary = document.createElement('summary');
            summary.style.cssText = 'cursor:pointer;font-size:11px;color:var(--ui-text-muted)';
            summary.textContent = 'جزئیات فنی';
            const pre = document.createElement('code');
            pre.style.cssText = 'display:block;direction:ltr;font-size:11px;margin-top:4px;word-break:break-all';
            pre.textContent = [resObj.path, resObj.error].filter(Boolean).join(' · ');
            details.append(summary, pre);
            statusBox.append(details);
          }
        };
        const appendCorrectionButtons = (container, corrFa, corrEn = '') => {
          const primaryText = corrFa || corrEn;
          if (!primaryText) return;
          const bar = document.createElement('div');
          bar.className = 'imp-corr-bar';
          bar.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin:8px 0';
          const copyCorr = button('کپی دستورالعمل اصلاح (فارسی)', async () => {
            try {
              await navigator.clipboard.writeText(primaryText);
              copyCorr.textContent = 'کپی شد ✓';
              setTimeout(() => { copyCorr.textContent = 'کپی دستورالعمل اصلاح (فارسی)'; }, 2000);
            } catch {
              reportWriteError('کپی در حافظه انجام نشد؛ از دکمه دانلود گزارش استفاده کنید.');
            }
          });
          copyCorr.id = 'btnCopyCorrectionInstruction';
          const dlCorr = button('دانلود گزارش اصلاح (فارسی)', () => {
            const blob = new Blob([primaryText], {type: 'text/markdown;charset=utf-8'});
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'rastisi-template-correction-report-fa.md';
            document.body.append(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
          });
          dlCorr.id = 'btnDownloadCorrectionReport';
          bar.append(copyCorr, dlCorr);
          if (corrEn) {
            const copyEn = button('Copy Correction (EN)', async () => {
              try {
                await navigator.clipboard.writeText(corrEn);
                copyEn.textContent = 'Copied ✓';
                setTimeout(() => { copyEn.textContent = 'Copy Correction (EN)'; }, 2000);
              } catch {
                reportWriteError('کپی در حافظه انجام نشد؛ از دکمه دانلود گزارش استفاده کنید.');
              }
            });
            copyEn.id = 'btnCopyCorrectionInstructionEn';
            const dlEn = button('Download Report (EN)', () => {
              const blob = new Blob([corrEn], {type: 'text/markdown;charset=utf-8'});
              const url = URL.createObjectURL(blob);
              const a = document.createElement('a');
              a.href = url;
              a.download = 'rastisi-template-correction-report-en.md';
              document.body.append(a);
              a.click();
              a.remove();
              setTimeout(() => URL.revokeObjectURL(url), 1000);
            });
            dlEn.id = 'btnDownloadCorrectionReportEn';
            bar.append(copyEn, dlEn);
          }
          container.append(bar);
        };
        if (!response.ok || !result?.ok) {
          preflightValid = false;
          renderHtmlError('خطا در بررسی بسته: ', result, response.status);
          if (response.status !== 403 && response.status !== 404) {
            const errOutcome = document.createElement('p');
            errOutcome.dataset.acceptanceOutcome = result?.acceptance_outcome || 'CORRECTION_REQUIRED';
            errOutcome.style.cssText = 'margin:4px 0;font-weight:700;color:var(--ui-danger)';
            errOutcome.textContent = 'نتیجه: نیازمند اصلاح (CORRECTION_REQUIRED)';
            statusBox.prepend(errOutcome);
            appendCorrectionButtons(statusBox, result?.correction_instruction_fa || '', result?.correction_instruction_en || '');
          }
          return;
        }
        analyzedSignature = targetSignature;
        analyzedPackageSha256 = result.package_sha256 || '';
        if (!nameInp.value.trim() && result.metadata?.name) nameInp.value = result.metadata.name;
        const blocking = result.blocking_errors || [];
        const outcome = result.acceptance_outcome || (blocking.length > 0 || result.status === 'not_convertible' ? 'CORRECTION_REQUIRED' : ((result.diagnostics || []).length ? 'READY_WITH_WARNINGS' : 'READY'));
        const isBlocked = ['CORRECTION_REQUIRED', 'BLOCKED', 'UNVERIFIED'].includes(outcome) || blocking.length > 0;
        const outcomeLabel = outcome === 'READY'
          ? 'آماده ورود (READY)'
          : outcome === 'READY_WITH_WARNINGS'
            ? 'آماده ورود با هشدار (READY_WITH_WARNINGS)'
            : outcome === 'UNVERIFIED' ? 'تأیید نشده (UNVERIFIED)' : 'نیازمند اصلاح (CORRECTION_REQUIRED)';
        const sysPages = (result.automatically_supplied_standard_pages || result.hybrid_system_pages || []).join('، ');
        const nativeNodeText = result.native_nodes == null ? 'محاسبه‌نشده' : `${result.native_nodes} (عمق ${result.native_depth ?? '—'})`;
        const warnText = result.analysis_complete === false
          ? `${(result.diagnostics || []).length} (تحلیل ناقص؛ متوقف در اثر خطای مسدودکننده)`
          : String((result.diagnostics || []).length);
        const preflightSummary = `نتیجه: ${outcomeLabel} · صفحات: ${(result.pages || []).map(p => p.slug).join(' ، ')} · رسانه: ${(result.assets || []).length} · گره‌های موثر منبع: ${result.effective_source_nodes ?? result.source_nodes ?? '—'} · گره‌های R4: ${nativeNodeText} · خطاهای مسدودکننده: ${blocking.length} · هشدارها: ${warnText}`;
        statusBox.replaceChildren();
        const badge = document.createElement('p');
        badge.dataset.acceptanceOutcome = outcome;
        badge.style.cssText = `margin:6px 0;font-weight:700;color:${isBlocked ? 'var(--ui-danger)' : (outcome === 'READY_WITH_WARNINGS' ? '#b45309' : '#15803d')}`;
        badge.textContent = preflightSummary;
        statusBox.append(badge);
        const invGrid = document.createElement('div');
        invGrid.className = 'imp-inventory-grid';
        invGrid.id = 'preflightInventoryGrid';
        const limits = result.limits || {};
        const invItems = [
          ['فهرست صفحات', (result.pages || []).map(p => p.slug).join(' ، ') || '—'],
          ['دارایی‌ها و رسانه‌ها', `${(result.assets || []).length} فایل رسانه محلی`],
          ['سقف گره و عمق بومی', `گره R4: ${result.native_nodes ?? '—'}/${limits.max_nodes ?? 1536} · عمق: ${result.native_depth ?? '—'}/${limits.max_depth ?? 14}`],
          ['خطاها و هشدارها', `${blocking.length} مسدودکننده · ${(result.diagnostics || []).length} هشدار`],
        ];
        for (const [k, v] of invItems) {
          const c = document.createElement('div');
          c.className = 'imp-inventory-card';
          const st = document.createElement('strong');
          st.textContent = k;
          const sp = document.createElement('span');
          sp.textContent = v;
          c.append(st, sp);
          invGrid.append(c);
        }
        statusBox.append(invGrid);
        if (sysPages) {
          const sysP = document.createElement('p');
          sysP.style.cssText = 'margin:4px 0;font-size:11.5px;color:var(--ui-text-muted)';
          sysP.textContent = 'صفحات عملیاتی تأمین‌شده توسط پلتفرم: ' + sysPages;
          statusBox.append(sysP);
        }
        preflightOutcome = outcome;
        warningsAccepted = outcome === 'READY';
        preflightValid = !isBlocked;
        if (outcome === 'READY_WITH_WARNINGS') {
          const acceptWrap = document.createElement('label');
          acceptWrap.style.cssText = 'display:flex;align-items:center;gap:8px;margin:8px 0;padding:8px 10px;border-radius:8px;border:1px solid #d97706;background:rgba(217,119,6,.08);font-size:12px;font-weight:600;cursor:pointer';
          const acceptCb = document.createElement('input');
          acceptCb.type = 'checkbox';
          acceptCb.id = 'preflightAcceptWarnings';
          acceptCb.addEventListener('change', () => {
            warningsAccepted = acceptCb.checked;
            syncButtons();
          });
          acceptWrap.append(acceptCb, document.createTextNode('هشدارهای وفاداری بصری بالا را مطالعه کردم و با تبدیل و ورود این بسته موافقم.'));
          statusBox.append(acceptWrap);
        }

        const actionBar = document.createElement('div');
        actionBar.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin:8px 0';
        if (!isBlocked && result.preflight_preview_url) {
          const prevBtn = button('پیش‌نمایش بومی پیش از تأیید', () => {
            openPreview({
              label: (result.metadata?.name || 'پیش‌نمایش بسته') + ' (پیش‌سنجی)',
              preview_url: result.preflight_preview_url,
              pages: (result.pages || []).map(p => [p.slug, p.name || p.slug]),
            });
          });
          prevBtn.id = 'btnPreflightPreviewBeforeAccept';
          actionBar.append(prevBtn);
          if (result.preflight_original_preview_url) {
            const cmpBtn = button('مقایسه طرح اصلی با پیش‌نمایش بومی', () => {
              const cmpWrap = document.createElement('div');
              cmpWrap.id = 'preflightCompareModalBody';
              cmpWrap.className = 'imp-compare-wrap';

              const ctrlBar = document.createElement('div');
              ctrlBar.className = 'imp-compare-controls';
              const pageSel = document.createElement('select');
              pageSel.id = 'preflightComparePageSelect';
              for (const pg of (result.pages || [{slug: '/', name: 'صفحه اصلی'}])) {
                pageSel.add(new Option(`${pg.name || pg.slug} (${pg.slug})`, pg.slug));
              }
              const vpBar = document.createElement('div');
              vpBar.style.cssText = 'display:flex;gap:6px;flex-wrap:wrap';
              const origFrame = document.createElement('iframe');
              origFrame.id = 'preflightCompareOriginalFrame';
              origFrame.setAttribute('sandbox', '');
              origFrame.title = 'طرح اصلی HTML (ایزوله بدون اجرای اسکریپت)';
              origFrame.className = 'imp-compare-frame';
              const nativeFrame = document.createElement('iframe');
              nativeFrame.id = 'preflightCompareNativeFrame';
              nativeFrame.title = 'پیش‌نمایش بومی R4';
              nativeFrame.className = 'imp-compare-frame';

              const setCompareWidth = (w) => {
                origFrame.style.width = w;
                nativeFrame.style.width = w;
              };
              vpBar.append(
                button('دسکتاپ (100%)', () => setCompareWidth('100%')),
                button('تبلت (768px)', () => setCompareWidth('768px')),
                button('موبایل (390px)', () => setCompareWidth('390px')),
              );
              const loadPage = () => {
                const slug = pageSel.value || '/';
                const sepO = result.preflight_original_preview_url.includes('?') ? '&' : '?';
                const sepN = result.preflight_preview_url.includes('?') ? '&' : '?';
                origFrame.src = result.preflight_original_preview_url + sepO + 'page=' + encodeURIComponent(slug);
                nativeFrame.src = result.preflight_preview_url + sepN + 'page=' + encodeURIComponent(slug);
              };
              pageSel.addEventListener('change', loadPage);
              ctrlBar.append(pageSel, vpBar);

              const diffBar = document.createElement('div');
              diffBar.id = 'preflightCompareDiffSummary';
              diffBar.className = 'imp-compare-diff';
              const diagCount = (result.diagnostics || []).length;
              const sysList = (result.automatically_supplied_standard_pages || result.hybrid_system_pages || []).join('، ');
              diffBar.textContent =
                `تفاوت‌های ساختاری و عملکردی: گره منبع ${result.effective_source_nodes ?? result.source_nodes ?? '—'} ← گره بومی R4 ${result.native_nodes ?? '—'} · ` +
                `هشدارهای وفاداری: ${diagCount} · اسکریپت‌های فایل آپلودشده در هر دو نما کاملاً مسدود هستند · ` +
                (sysList ? `صفحات عملیاتی امن پلتفرم: ${sysList}` : 'آماده ویرایش بومی پس از ورود');

              const panes = document.createElement('div');
              panes.className = 'imp-compare-panes';
              const makePane = (titleText, frame) => {
                const pane = document.createElement('div');
                pane.className = 'imp-compare-pane';
                const h = document.createElement('div');
                h.className = 'imp-compare-pane-head';
                h.textContent = titleText;
                const scroller = document.createElement('div');
                scroller.className = 'imp-compare-frame-wrap';
                scroller.append(frame);
                pane.append(h, scroller);
                return pane;
              };
              panes.append(
                makePane('طرح اصلی HTML (ایزوله — بدون اجرای اسکریپت)', origFrame),
                makePane('پیش‌نمایش بومی R4 (قابل ویرایش پس از تبدیل)', nativeFrame),
              );
              cmpWrap.append(ctrlBar, diffBar, panes);
              modal('مقایسه امن طرح اصلی HTML با پیش‌نمایش بومی R4', cmpWrap);
              setModalSize('is-instruction-wizard');
              loadPage();
            });
            cmpBtn.id = 'btnPreflightCompareOriginalVsNative';
            actionBar.append(cmpBtn);
          }
        }
        const corrFa = result.correction_instruction_fa || '';
        const corrEn = result.correction_instruction_en || '';
        if (corrFa || corrEn) {
          appendCorrectionButtons(actionBar, corrFa, corrEn);
        }
        if (result.package_sha256 && result.total_diagnostics_detected) {
          const downloadDiagnostics = button('دانلود همهٔ تشخیص‌ها', async () => {
            downloadDiagnostics.disabled = true;
            try {
              const reportForm = new FormData();
              reportForm.append('action', 'download_diagnostics');
              reportForm.append('file', file);
              reportForm.append('analyzed_package_sha256', result.package_sha256);
              const reportResponse = await fetch(targetEndpoint(), {
                method: 'POST',
                headers: {'X-CSRFToken': data.csrf},
                body: reportForm,
              });
              if (!reportResponse.ok) throw new Error('diagnostic_report_unavailable');
              const blob = await reportResponse.blob();
              if (requestId !== preflightRequestId) return;
              const url = URL.createObjectURL(blob);
              const link = document.createElement('a');
              link.href = url;
              link.download = 'rastisi-import-diagnostics.ndjson';
              link.click();
              setTimeout(() => URL.revokeObjectURL(url), 1000);
            } catch {
              reportWriteError('دانلود گزارش تشخیصی انجام نشد.');
            } finally {
              downloadDiagnostics.disabled = false;
            }
          });
          downloadDiagnostics.id = 'btnDownloadFullDiagnostics';
          actionBar.append(downloadDiagnostics);
        }
        if (actionBar.childElementCount) statusBox.append(actionBar);

        const allDiagItems = [...blocking, ...(result.diagnostics || [])];
        if (allDiagItems.length) {
          const det = document.createElement('details');
          det.id = 'preflightDiagnosticsDetails';
          det.open = isBlocked;
          const sum = document.createElement('summary');
          sum.style.cssText = 'cursor:pointer;font-size:12px;font-weight:600;margin:4px 0';
          sum.textContent = `جزئیات تشخیصی (${blocking.length} خطای مسدودکننده، ${(result.diagnostics || []).length} هشدار)`;
          if (result.diagnostics_truncated) {
            const capNote = document.createElement('p');
            capNote.id = 'preflightCapDisclosure';
            capNote.style.cssText = 'margin:4px 0;font-size:11.5px;color:#b45309;font-weight:600';
            capNote.textContent = `${result.total_diagnostics_returned} مورد از ${result.total_diagnostics_detected} تشخیص نمایش داده شده است.`;
            det.append(capNote);
          }
          const ul = document.createElement('ul');
          ul.id = 'preflightDiagnosticsList';
          ul.style.cssText = 'max-height:220px;overflow-y:auto;font-size:11.5px;padding-inline-start:18px;margin:4px 0';
          const PAGE_SIZE = 25;
          let shown = 0;
          const renderChunk = (limit) => {
            const target = Math.min(limit, allDiagItems.length);
            for (let i = shown; i < target; i++) {
              const item = allDiagItems[i];
              const li = document.createElement('li');
              const loc = [item.source_file || item.path, item.line ? `L${item.line}` : ''].filter(Boolean).join(':');
              li.textContent = `[${item.severity || 'info'}] ${item.code} (${loc}) — ${item.reason_fa || item.message_fa || item.detail || ''}`;
              ul.append(li);
            }
            shown = target;
          };
          renderChunk(PAGE_SIZE);
          det.append(sum, ul);
          if (allDiagItems.length > PAGE_SIZE) {
            const moreBtn = button(`نمایش همهٔ ${allDiagItems.length} مورد تشخیصی`, () => {
              renderChunk(allDiagItems.length);
              moreBtn.remove();
            });
            moreBtn.id = 'btnShowAllDiagnostics';
            moreBtn.style.marginTop = '4px';
            det.append(moreBtn);
          }
          statusBox.append(det);
        }
        if ((result.product_slots || []).length && !data.products.length) {
          const emptyNotice = document.createElement('p');
          emptyNotice.style.cssText = 'font-size:11.5px;color:var(--ui-text-muted);margin:6px 0';
          emptyNotice.textContent = 'فروشگاه مرجع محصولی برای اتصال ندارد؛ جایگاه‌ها به صورت قابل حمل وارد می‌شوند و هر فروشگاه مقصد هنگام نصب یا در استودیو کالاهای خود را متصل می‌کند.';
          slotsBox.append(emptyNotice);
        }
        for (const slotInfo of result.product_slots || []) {
          const picker = productPicker(slotsBox, `محصول نمونه برای جایگاه ${slotInfo.slot + 1} (${(slotInfo.elements || []).join(', ')})`, '', 'بدون اتصال فعلی (جایگاه قابل حمل)');
          slotSelects.set(String(slotInfo.slot), picker);
        }
      } catch {
        if (requestId === preflightRequestId) {
          preflightValid = false;
          statusBox.textContent = 'خطای شبکه در ارتباط با سرور هنگام بررسی بسته رخ داد.';
        }
      } finally {
        setBusy(false);
      }
    });

    importBtn = button(privateMode ? 'تبدیل و ورود به کتابخانهٔ خصوصی' : 'تبدیل و ورود به Master Studio', async () => {
      if (htmlImportBusy) return;
      const file = fileInput.files[0];
      if (!file) {
        statusBox.textContent = 'ابتدا یک فایل HTML یا ZIP انتخاب کنید.';
        syncButtons();
        return;
      }
      const sig = fileSignature(file);
      if (!preflightValid || analyzedSignature !== sig) {
        statusBox.textContent = 'ابتدا «بررسی بسته و شناسایی عناصر» را با موفقیت انجام دهید.';
        syncButtons();
        return;
      }
      const productSlots = {};
      if (analyzedSignature === sig) {
        for (const [slot, picker] of slotSelects.entries()) {
          if (picker.value) productSlots[slot] = Number(picker.value);
        }
      }
      statusBox.textContent = 'در حال تبدیل به قالب Native موتور R4...';
      setBusy(true);
      try {
        const formData = new FormData();
        formData.append('action', 'import_html');
        formData.append('file', file);
        formData.append('name', nameInp.value.trim());
        formData.append('industry', industryInp.value.trim());
        formData.append('style', styleInp.value.trim());
        formData.append('preflight_required', '1');
        if (analyzedPackageSha256) formData.append('analyzed_package_sha256', analyzedPackageSha256);
        if (warningsAccepted) formData.append('warnings_accepted', 'true');
        if (Object.keys(productSlots).length) formData.append('product_slots', JSON.stringify(productSlots));
        const response = await fetch(targetEndpoint(), {
          method: 'POST',
          headers: {'X-CSRFToken': data.csrf},
          body: formData,
        });
        let result = null;
        try {
          result = await response.json();
        } catch {
          result = null;
        }
        if (!response.ok || !result?.ok) {
          statusBox.replaceChildren();
          const msg = response.status === 403 || response.status === 404
            ? scopeErrorMsg
            : (result?.message_fa || [result?.path, result?.error].filter(Boolean).join(' ') || `خطای سرور (${response.status})`);
          const mainMsg = document.createElement('p');
          mainMsg.style.cssText = 'margin:4px 0;color:var(--ui-danger);font-weight:600';
          mainMsg.textContent = 'ورود قالب ناموفق بود: ' + msg;
          statusBox.append(mainMsg);
          if (result?.remediation_fa) {
            const rem = document.createElement('p');
            rem.style.cssText = 'margin:4px 0;font-size:11.5px;color:var(--ui-text-muted)';
            rem.textContent = 'راهکار: ' + result.remediation_fa;
            statusBox.append(rem);
          }
          if (result?.error || result?.path) {
            const details = document.createElement('details');
            const summary = document.createElement('summary');
            summary.style.cssText = 'cursor:pointer;font-size:11px;color:var(--ui-text-muted)';
            summary.textContent = 'جزئیات فنی';
            const pre = document.createElement('code');
            pre.style.cssText = 'display:block;direction:ltr;font-size:11px;margin-top:4px;word-break:break-all';
            pre.textContent = [result.path, result.error].filter(Boolean).join(' · ');
            details.append(summary, pre);
            statusBox.append(details);
          }
          return;
        }
        closeModal();
        if (privateMode) editPrivate(result.id);
        else openMasterDraft(result.id);
      } catch {
        statusBox.textContent = 'خطای شبکه در ارتباط با سرور هنگام ورود قالب رخ داد.';
      } finally {
        setBusy(false);
      }
    }, 'btn-primary');

    syncButtons();
    modal(privateMode ? 'ورود قالب خصوصی HTML / ZIP' : 'ورود قالب HTML / ZIP', body, analyzeBtn, importBtn);
    setModalSize('is-wide');
  }

  function openMasterDraft(id) {
    const url = new URL(location.pathname, location.origin);
    url.searchParams.set('master', id);
    location.assign(url);
  }

  async function changeMaster(action, fields, template = null, openDraft = false) {
    if (masterBusy) return;
    masterBusy = true;
    const alert = masterImportAlert();
    alert.hidden = true;
    try {
      const response = await fetch(masterUrl(), {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': data.csrf},
        body: JSON.stringify({action, ...fields, ...(template ? {id: template.id, revision: template.revision} : {})}),
      });
      if (!response.ok) {
        if (response.status === 409) await loadMasterSources();
        const result = await response.json().catch(() => ({}));
        const detail = result.message || [result.path, result.code || result.error].filter(Boolean).join(' · ');
        if (action === 'import') {
          showMasterImportError(detail);
          return;
        }
        reportWriteError(detail || 'تغییر قالب ذخیره نشد. اطلاعات قالب و نسخهٔ جاری را بررسی کنید.');
        return;
      }
      if (openDraft) {
        const result = await response.json();
        openMasterDraft(result.id);
        return;
      }
      closeModal();
      await loadMasterSources();
    } catch {
      if (action === 'import') showMasterImportError();
      reportWriteError('تغییر قالب ذخیره نشد. اطلاعات قالب و نسخهٔ جاری را بررسی کنید.');
    } finally {
      masterBusy = false;
    }
  }

  function masterMetadata(action, template = null, registered = null, openDraft = false) {
    const body = document.createElement('div');
    const inputs = {};
    for (const [key, label] of [['name', 'نام قالب'], ['industry', 'صنف'], ['style', 'سبک']]) {
      inputs[key] = field(body, label, template?.[key] || (key === 'name' ? registered?.name : '') || '');
      inputs[key].maxLength = key === 'name' ? 120 : 60;
    }
    const thumbnail = template && field(body, 'صفحهٔ تصویر قالب', template.thumbnail_page || '', {
      choices: [['', 'خودکار'], ...template.pages],
    });
    modal(template ? 'ویرایش مشخصات قالب' : 'ساخت قالب', body, button('ذخیرهٔ قالب', () => {
      const metadata = Object.fromEntries(Object.entries(inputs).map(([key, control]) => [key, control.value]));
      if (thumbnail) metadata.thumbnail_page = thumbnail.value;
      if (registered) metadata.registered_preset = {key: registered.key, version: registered.version};
      changeMaster(action, metadata, template, openDraft);
    }, 'btn-primary'));
  }

  async function masterVersions(template, returnFocus) {
    try {
      const response = await fetch(masterUrl('versions', template.id));
      if (!response.ok) throw new Error();
      const {versions, pages} = await response.json();
      const controls = versions.map(number => button('پیش‌نمایش نسخه ' + number, () => {
        const url = masterUrl('preview', template.id);
        url.searchParams.set('version', number);
        closeModal();
        openPreview({label: template.name, preview_url: url, pages: pages[number]}, returnFocus);
      }));
      modal('نسخه‌های منتشرشده', ...controls);
    } catch {
      reportWriteError('خواندن نسخه‌های قالب انجام نشد.');
    }
  }

  function masterSourceCard(template) {
    const version = template.published_version;
    const card = templateCard({
      label: template.name, version: version || '', description: [template.industry, template.style].filter(Boolean).join(' • '),
      page_count: template.pages.length, colors: {}, thumbnail_url: masterUrl('preview', template.id) + '&thumbnail=1',
    }, true);
    const status = card.querySelector('.status-pill');
    status.className = 'status-pill ' + (template.archived ? 'st-arch' : version ? 'st-pub' : 'st-draft');
    status.textContent = template.archived ? 'آرشیو' : version ? 'نسخه ' + version : 'پیش‌نویس';
    const actions = card.querySelector('.tpl-card-actions');
    const metadata = button('ویرایش مشخصات', () => masterMetadata('metadata', template));
    metadata.disabled = template.archived;
    const preview = button('پیش‌نمایش', () => openPreview({label: template.name, preview_url: masterUrl('preview', template.id), pages: template.pages}, preview));
    const publish = button('انتشار نسخه', () => modal('انتشار نسخهٔ قالب',
      button('تأیید انتشار نسخه', () => changeMaster('publish', {gallery: true}, template), 'btn-primary')));
    publish.disabled = template.archived;
    const exportLink = (label, kind) => {
      const link = document.createElement('a');
      const url = masterUrl('export', template.id);
      if (kind) url.searchParams.set('format', kind);
      link.href = url;
      link.className = 'btn-secondary';
      link.textContent = label;
      return link;
    };
    const history = button('نسخه‌ها', () => masterVersions(template, history));
    const diagBtn = template.import_diagnostics ? button('گزارش تبدیل HTML', () => showImportDiagnosticsModal(template)) : null;
    history.disabled = !version;
    const edit = button('ویرایش Draft', () => openMasterDraft(template.id), 'btn-primary');
    edit.disabled = template.archived;
    actions.replaceChildren(edit, metadata, preview, ...(diagBtn ? [diagBtn] : []), history,
      button('کپی', () => changeMaster('duplicate', {}, template)),
      exportLink('JSON'), exportLink('HTML', 'html'), publish,
      button(template.archived ? 'بازگردانی' : 'آرشیو', () => changeMaster('archive', {}, template)));
    return card;
  }

  function renderTemplates(master) {
    const query = (el(master ? 'masterSearch' : 'gallerySearch')?.value || '').trim().toLowerCase();
    const grid = el(master ? 'masterTemplateGrid' : 'galleryTemplateGrid');
    if (!grid) return;
    const status = el('masterStatusFilter')?.value || 'all';
    const industry = el('galleryIndustryFilter')?.value || 'all';
    const style = el('galleryStyleFilter')?.value || 'all';
    grid.replaceChildren();
    if (master && data.urls.master) {
      for (const template of masterSources) {
        const state = template.archived ? 'archived' : template.published_version ? 'published' : 'draft';
        if ((status === 'all' || status === state) &&
            [template.name, template.industry, template.style].join(' ').toLowerCase().includes(query)) {
          grid.append(masterSourceCard(template));
        }
      }
    }
    if (master && !['all', 'published'].includes(status)) return;
    const sourceList = (master && Array.isArray(data.registered_presets) && data.registered_presets.length)
      ? data.registered_presets
      : data.templates;
    for (const template of sourceList) {
      if (master && template.install_url) continue;
      if (!master && ((industry !== 'all' && template.industry !== industry) ||
          (style !== 'all' && template.style !== style))) continue;
      if (!query || [template.label, template.description, template.style].join(' ').toLowerCase().includes(query)) {
        grid.append(templateCard(template, master));
      }
    }
  }

  function showEnvironment(name) {
    if (name === 'master' && !data.urls.master) return;
    for (const [key, view, control] of [
      ['master', 'viewMasterManager', 'envBtnMaster'],
      ['gallery', 'viewGallery', 'envBtnGallery'],
      ['customer', 'viewStudio', 'envBtnCustomer'],
    ]) {
      el(view)?.classList.toggle('active', name === key);
      el(control)?.classList.toggle('active', name === key);
    }
    if (name === 'customer') sizeCanvas();
    else if (name === 'master' && data.urls.master) loadMasterSources();
    else {
      renderTemplates(name === 'master');
      if (name === 'gallery') refreshGallery();
    }
  }

  function renderMasterStats(metrics) {
    const stats = el('masterStatsRow');
    if (!stats) return;
    const m = metrics || data.master_metrics || {};
    const masterCount = Number.isFinite(m.master_templates_count) ? m.master_templates_count : 0;
    const publishedCount = Number.isFinite(m.published_gallery_count) ? m.published_gallery_count : 0;
    const unpublishedCount = Number.isFinite(m.unpublished_changes_count) ? m.unpublished_changes_count : 0;
    const registeredCount = Number.isFinite(m.registered_presets_count)
      ? m.registered_presets_count
      : (Array.isArray(data.registered_presets) ? data.registered_presets.length : data.templates.length);
    const selectableCount = Number.isFinite(m.selectable_presets_count) ? m.selectable_presets_count : data.templates.length;
    stats.replaceChildren();
    for (const [value, label, key] of [
      [masterCount, 'قالب‌های کارخانه (Master)', 'master-templates'],
      [publishedCount, 'منتشرشده در گالری عمومی', 'published-gallery'],
      [unpublishedCount, 'دارای تغییرات پیش‌نویس منتشرنشده', 'unpublished-changes'],
      [registeredCount, 'پایه‌های ثبت‌شده موتور (انتخاب مشتری: ' + selectableCount + ')', 'registered-presets'],
    ]) {
      const card = document.createElement('div');
      card.className = 'stat-card';
      card.dataset.metricKey = key;
      const count = document.createElement('span');
      count.className = 'stat-val';
      count.textContent = String(value);
      const caption = document.createElement('span');
      caption.className = 'stat-lbl';
      caption.textContent = label;
      card.append(count, caption);
      stats.append(card);
    }
  }
  renderMasterStats(data.master_metrics);
  const galleryFilters = [['galleryIndustryFilter', 'industry'], ['galleryStyleFilter', 'style']];
  function updateGalleryControls() {
    el('galleryCountBadge').textContent = data.templates.length + ' قالب منتشرشده';
    for (const [id, key] of galleryFilters) {
      const filter = el(id);
      const options = new Set([...filter.options].map(option => option.value));
      for (const value of new Set(data.templates.map(template => template[key]).filter(Boolean))) {
        if (!options.has(value)) filter.add(new Option(value, value));
      }
    }
  }

  let galleryRequest = 0;
  async function refreshGallery() {
    if (!data.urls.gallery_catalogue) return;
    const generation = ++galleryRequest;
    try {
      const response = await fetch(data.urls.gallery_catalogue);
      if (!response.ok) return;
      const {templates} = await response.json();
      if (galleryRequest !== generation) return;
      const registered = data.templates.filter(template =>
        template.source ? template.source === 'registered_preset' : !String(template.key || '').startsWith('master-')
      );
      const seenKeys = new Set(registered.map(template => template.key));
      const incoming = (Array.isArray(templates) ? templates : []).filter(template => {
        if (!template || !template.key || seenKeys.has(template.key)) return false;
        seenKeys.add(template.key);
        return true;
      });
      const old = data.templates.slice(registered.length);
      const unchanged = old.length === incoming.length && old.every((template, index) => (
        template.key === incoming[index].key &&
        template.version === incoming[index].version &&
        template.label === incoming[index].label &&
        template.industry === incoming[index].industry &&
        template.style === incoming[index].style
      ));
      if (unchanged) return;
      data.templates = [...registered, ...incoming];
      updateGalleryControls();
      if (el('viewGallery').classList.contains('active')) renderTemplates(false);
    } catch {
      if (el('viewGallery').classList.contains('active')) reportWriteError('خواندن نسخه‌های تازهٔ گالری انجام نشد.');
    }
  }
  updateGalleryControls();
  for (const [id] of galleryFilters) el(id).addEventListener('change', () => renderTemplates(false));
  el('gallerySearch').addEventListener('input', () => renderTemplates(false));
  el('masterSearch')?.addEventListener('input', () => renderTemplates(true));
  el('masterStatusFilter')?.addEventListener('change', () => renderTemplates(true));

  const cleanFrame = document.createElement('iframe');
  cleanFrame.title = 'پیش‌نمایش پیش‌نویس';
  cleanFrame.style.cssText = 'display:block;border:0;width:100%;height:80vh';
  const pagePicker = el('previewPageSelect');
  for (const [key, label] of data.pages) pagePicker.add(new Option(label, key));
  let templatePreview = null;
  let publishedPreview = false;
  let previewReturnFocus = null;
  function previewUrl() {
    if (!templatePreview) {
      const url = urlFor('preview', pagePicker.value);
      if (publishedPreview) url.searchParams.set('version', 'published');
      return url;
    }
    const url = new URL(templatePreview.preview_url, location.origin);
    url.searchParams.set('data', 'merchant');
    url.searchParams.set('page', pagePicker.value);
    for (const id of templatePreview.product_ids || []) url.searchParams.append('product', id);
    for (const [slot, id] of Object.entries(templatePreview.product_slots || {})) url.searchParams.append('product_slot', `${slot}:${id}`);
    return url;
  }
  pagePicker.addEventListener('change', () => { cleanFrame.src = previewUrl(); });
  cleanFrame.addEventListener('load', () => {
    const doc = cleanFrame.contentDocument;
    if (!doc) return;
    doc.addEventListener('click', event => {
      const page = event.target.closest?.('[data-v4-preview-page]')?.dataset.v4PreviewPage;
      if (!page) return;
      event.preventDefault();
      if (![...pagePicker.options].some(option => option.value === page)) return;
      pagePicker.value = page;
      cleanFrame.src = previewUrl();
    });
    doc.addEventListener('auxclick', event => {
      if (event.target.closest?.('[data-v4-preview-page]')) event.preventDefault();
    });
  });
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

  function openPreview(template = null, returnFocus = el('btnStudioPreview'), {published = false} = {}) {
    templatePreview = template;
    publishedPreview = published;
    previewReturnFocus = returnFocus;
    const pages = published ? data.published_preview_pages : (template?.pages || data.pages);
    pagePicker.replaceChildren(...pages.map(([key, label]) => new Option(label, key)));
    if (pages.some(([key]) => key === data.page)) pagePicker.value = data.page;
    cleanFrame.src = previewUrl();
    setPreviewWidth(viewport.value);
    const label = published ? 'پیش‌نمایش نسخه منتشرشده — ' : 'پیش‌نمایش پیش‌نویس — ';
    el('previewTitle').textContent = template
      ? (isPlatformMaster ? 'پیش‌نمایش فقط‌خواندنی قالب — ' : 'پیش‌نمایش قالب — ') + template.label
      : label + data.store;
    const previewAction = el('btnPreviewAction');
    if (previewAction) {
      if (template && !isPlatformMaster && (!data.master || data.customer_draft) && (template.install_url || template.key)) {
        previewAction.hidden = false;
        previewAction.disabled = false;
        previewAction.style.display = 'inline-flex';
        previewAction.textContent = 'استفاده از این قالب';
        previewAction.onclick = () => {
          const chosen = template;
          closePreview();
          const boundCount = chosen.product_count ?? chosen.product_slots ?? 0;
          const boundSlots = Array.from({length: boundCount}, (_, i) => i);
          const unresolvedSlots = Array.isArray(chosen.unresolved_product_slots) ? chosen.unresolved_product_slots : [];
          const targetDraftId = data.master ? data.customer_draft : data.draft;
          if (!chosen.install_url) {
            const submitReg = () => write('template', {
              template_key: chosen.key, template_version: chosen.version, confirm_replace: true,
            }, undefined, {installed: true});
            modal('اعمال قالب به پیش‌نویس', button('تأیید اعمال قالب', submitReg, 'btn-primary'));
            return;
          }
          const boundBody = document.createElement('div');
          const boundPickers = boundSlots.map(s => [s, productPicker(boundBody, `محصول جایگزین برای محصول متصل ${s + 1}`, '', 'انتخاب محصول')]);
          const slotBody = document.createElement('div');
          const slotPickers = unresolvedSlots.map(s => [s, productPicker(slotBody, `محصول جایگاه قابل حمل ${s + 1}`, '', 'بدون اتصال فعلی (جایگاه قابل حمل)')]);
          const submit = button('تأیید اعمال قالب', () => {
            const boundIds = boundPickers.map(([, inp]) => Number(inp.value));
            const slotEntries = slotPickers.filter(([, inp]) => Boolean(inp.value)).map(([s, inp]) => [s, Number(inp.value)]);
            write('template', {
              draft_id: targetDraftId,
              confirm_replace: true,
              replace_composition: true,
              ...(boundSlots.length ? {product_ids: boundIds} : {}),
              ...(slotEntries.length ? {product_slots: Object.fromEntries(slotEntries)} : {}),
            }, chosen.install_url, {installed: true});
          }, 'btn-primary');
          const updatePrevSubmit = () => { submit.disabled = boundPickers.some(([, inp]) => !inp.value); };
          for (const [, inp] of boundPickers) inp.addEventListener('change', updatePrevSubmit);
          updatePrevSubmit();
          modal('اعمال قالب به پیش‌نویس', ...(boundSlots.length ? [boundBody] : []), ...(unresolvedSlots.length ? [slotBody] : []), submit);
        };
      } else {
        previewAction.hidden = true;
        previewAction.disabled = true;
        previewAction.style.display = 'none';
        previewAction.onclick = null;
      }
    }
    el('previewOverlay').classList.add('open');
    el('btnExitPreview').focus();
  }

  function closePreview() {
    el('previewOverlay').classList.remove('open');
    cleanFrame.removeAttribute('src');
    const previewAction = el('btnPreviewAction');
    if (previewAction) {
      previewAction.hidden = true;
      previewAction.disabled = true;
      previewAction.style.display = 'none';
      previewAction.onclick = null;
    }
    previewReturnFocus?.focus();
    previewReturnFocus = templatePreview = null;
    publishedPreview = false;
  }

  function applyPreferences(preferences) {
    const root = document.documentElement;
    root.dataset.theme = preferences.theme === 'dark' ? 'dark' : 'light';
    root.lang = preferences.lang === 'en' ? 'en' : 'fa';
    root.dir = root.lang === 'en' ? 'ltr' : 'rtl';
    el('langLabel').textContent = root.lang.toUpperCase();
    const simple = preferences.mode === 'simple';
    root.dataset.studioMode = simple ? 'simple' : 'pro';
    if (canvasDocument?.documentElement) {
      canvasDocument.documentElement.dataset.studioMode = simple ? 'simple' : 'pro';
    }
    el('modeSimpleBtn').classList.toggle('active', simple);
    el('modeSimpleBtn').setAttribute('aria-pressed', String(simple));
    el('modeProBtn').classList.toggle('active', !simple);
    el('modeProBtn').setAttribute('aria-pressed', String(!simple));
    if (simple && (rail === 'components' || rail === 'meta')) {
      rail = 'sections';
      document.querySelector('.rail .active')?.classList.remove('active');
      document.querySelector('.rail [data-rail="sections"]')?.classList.add('active');
    }
    if (panel) renderPanel();
    const vp = el('canvasViewport');
    const prevTop = vp ? vp.scrollTop : 0;
    const prevLeft = vp ? vp.scrollLeft : 0;
    if (el('elementEditor')?.classList.contains('open') && (selection || selectedSection || selectedRegisteredSection)) {
      const editorBody = el('inspectorBody');
      const prevScroll = editorBody ? editorBody.scrollTop : 0;
      editSelection();
      if (editorBody) editorBody.scrollTop = prevScroll;
    }
    if (vp) {
      vp.scrollTop = prevTop;
      vp.scrollLeft = prevLeft;
    }
  }

  function updatePreferences(changes) {
    const current = window.history.state || {};
    const v4Preferences = {...current.v4Preferences, ...changes};
    if (changes.mode) {
      try { sessionStorage.setItem('rastisi_v4_studio_mode', changes.mode); } catch {}
    }
    window.history.replaceState({...current, v4Preferences}, '');
    applyPreferences(v4Preferences);
    sizeCanvas();
  }

  {
    let storedMode = null;
    try { storedMode = sessionStorage.getItem('rastisi_v4_studio_mode'); } catch {}
    const defaultMode = data.studio_scope === 'customer' ? 'simple' : 'pro';
    const initialPrefs = {
      mode: (storedMode === 'simple' || storedMode === 'pro') ? storedMode : defaultMode,
      ...(window.history.state?.v4Preferences || {}),
    };
    applyPreferences(initialPrefs);
  }

  function openExport() {
    const grid = document.createElement('div');
    grid.className = 'field-grid-2';
    function download(label, kind, mime, filename, style) {
      const control = button(label, async () => {
        const url = new URL(location.href);
        url.searchParams.set('v4_export', kind);
        control.disabled = true;
        try {
          const response = await fetch(url);
          if (!response.ok || !response.headers.get('Content-Type')?.startsWith(mime)) {
            throw new Error('Design export failed');
          }
          const source = URL.createObjectURL(await response.blob());
          const link = document.createElement('a');
          link.href = source;
          link.download = filename;
          document.body.append(link);
          link.click();
          link.remove();
          setTimeout(() => URL.revokeObjectURL(source), 1000);
          closeModal();
        } catch {
          reportWriteError('دریافت خروجی طراحی انجام نشد.');
        } finally {
          control.disabled = false;
        }
      }, style);
      return control;
    }
    const json = download('دانلود Design JSON', 'json', 'application/json', 'rastisi-design.json', 'btn-secondary');
    const html = download('دانلود HTML ثابت صفحه (دسکتاپ)', 'html', 'text/html', 'rastisi-page.html', 'btn-primary');
    for (const control of [json, html]) control.style.cssText = 'justify-content:center;padding:10px;';
    grid.append(json, html);
    modal('خروجی JSON و HTML معنایی', grid);
    el('modalFoot').append(button('بستن', closeModal));
  }

  function confirmClearSharedRegion(placement) {
    const title = placement === 'shared_header' ? 'خالی کردن سربرگ مشترک' : 'خالی کردن پاورقی مشترک';
    const note = document.createElement('p');
    note.textContent = 'عناصر این بخش از پیش‌نویس همهٔ صفحه‌هایی که از آن استفاده می‌کنند حذف می‌شوند.';
    modal(title, note, button('تأیید تخلیه', () => composition('clear_shared_region', {
      placement, confirm_subtree: true,
    }), 'btn-primary'));
  }

  const bindings = {
    btnQuickClearHeader: () => confirmClearSharedRegion('shared_header'),
    btnQuickClearFooter: () => confirmClearSharedRegion('shared_footer'),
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
      updatePreferences({theme: document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'});
    },
    btnToggleLang: () => updatePreferences({lang: document.documentElement.lang === 'en' ? 'fa' : 'en'}),
    modeSimpleBtn: () => updatePreferences({mode: 'simple'}),
    modeProBtn: () => updatePreferences({mode: 'pro'}),
    modalClose: closeModal,
    closeElementEditor: () => el('elementEditor').classList.remove('open'),
    btnToggleRight: () => { el('rightPanel')?.classList.toggle('collapsed'); sizeCanvas(); },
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
      instructions.textContent = 'هدف: ' + selectionPath(selection) + ' — ' +
        (selection.node.type === 'container' ? 'تقسیم کل کانتینر به خانه‌ها' : 'تقسیم فقط همین خانه (کانتینر تودرتو)') +
        ' (تغییر ساختار ستون‌ها و ردیف‌ها روی تمام دستگاه‌ها اعمال می‌شود). سپس مرز بین خانه‌ها را بکشید. محتوای موجود حفظ می‌شود.';
      const grid = document.createElement('div');
      grid.className = 'v4-layout-options';
      for (const axis of ['inline', 'block']) {
        for (const count of [2, 3, 4]) {
          const columns = axis === 'inline';
          const isContainer = selection.node.type === 'container';
          const control = button(count + (columns ? ' ستون' : ' ردیف'), () => {
            closeModal();
            if (isContainer) composition('layout', {container_id: selection.id, axis, count});
            else composition('split', {cell_id: cell, axis, count});
          }, '');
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
      if (selection.node.type === 'cell') {
        const target = selection;
        const activeMode = breakpoint();
        const parent = nodeFor(target.parent?.[0]);
        const axis = parent?.node.overrides?.[activeMode]?.layout?.axis ||
          (activeMode === 'mobile' ? parent?.node.overrides?.tablet?.layout?.axis : null) || parent?.node.layout?.axis;
        if (axis !== 'free') {
          const modeNames = {base: 'دسکتاپ', tablet: 'تبلت', mobile: 'موبایل'};
          const label = document.createElement('strong');
          label.textContent = 'تراز محتوای همین خانه (' + (modeNames[activeMode] || activeMode) + ')';
          const positions = document.createElement('div');
          positions.className = 'v4-layout-options';
          positions.dir = 'ltr';
          const current = {...inheritedStyle(target, activeMode), ...selectedStyle(target, activeMode)};
          for (const [vertical, vLabel] of [['start', 'بالا'], ['center', 'وسط'], ['end', 'پایین']]) {
            for (const [horizontal, hLabel] of [['left', 'چپ'], ['center', 'وسط'], ['right', 'راست']]) {
              const title = vLabel + ' · ' + hLabel;
              const control = button(title, () => {
                if (layerLocked(target)) return;
                closeModal();
                composition('update', {node_id: target.id, breakpoint: activeMode,
                  style: {...selectedStyle(target, activeMode), cell_inline_align: horizontal, cell_block_align: vertical}}, target.region);
              }, 'btn-secondary');
              control.setAttribute('aria-label', 'تراز ' + title + ' در همین خانه');
              const active = current.cell_inline_align === horizontal && current.cell_block_align === vertical;
              control.setAttribute('aria-pressed', String(active));
              if (active) control.style.cssText = 'background:#5b5ce6;color:#fff;border-color:#5b5ce6';
              control.dir = 'rtl';
              positions.append(control);
            }
          }
          const resetAlign = button('بازنشانی تراز (پیش‌فرض / ارث‌بری)', () => {
            if (layerLocked(target)) return;
            closeModal();
            const nextStyle = {...selectedStyle(target, activeMode)};
            delete nextStyle.cell_inline_align;
            delete nextStyle.cell_block_align;
            composition('update', {node_id: target.id, breakpoint: activeMode, style: nextStyle}, target.region);
          }, 'btn-secondary');
          resetAlign.setAttribute('aria-label', 'بازنشانی تراز محتوای همین خانه');
          options.push(label, positions, resetAlign);
        }
      }
      const container = selection.node.type === 'container' ? selection : nodeFor(selection.parent?.[0]);
      const mode = breakpoint();
      const layout = container?.node.overrides?.[mode]?.layout || container?.node.layout;
      const tracks = layout?.tracks || [];
      if (container && tracks.length > 1 && ['inline', 'block'].includes(layout.axis)) {
        const add = button('＋ افزودن خانه', () => composition('add_cell', {container_id: container.id}));
        add.disabled = tracks.length >= 12;
        options.push(add,
          button('مساوی کردن اندازه‌ها', () => composition('equalize_tracks', {container_id: container.id, breakpoint: mode})),
          button('تغییر حالت تک‌ستونه در دستگاه فعلی', () => {
            closeModal();
            composition('update', {
              node_id: container.id, breakpoint: mode, axis: layout.axis === 'inline' ? 'block' : 'inline',
            });
          }),
        );
        if (selection.node.type === 'cell' && !selection.node.children.length) {
          options.push(button('حذف خانهٔ خالی', () => composition('remove_cell', {
            cell_id: selection.id, container_id: container.id,
          })));
        }
      }
      if (selection.id === selection.group.root) {
        const placeRow = document.createElement('div');
        placeRow.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin-top:4px';
        for (const [placement, title] of Object.entries(placements)) {
          if (placement === selection.group.placement) continue;
          if (placement.startsWith('home_') && data.page !== 'home') continue;
          if (placement !== 'unplaced' && Object.values(data.regions).some(group => group.placement === placement)) continue;
          const placeBtn = button(placement === 'unplaced' ? 'انتقال به ترکیب‌های بدون جایگاه' : 'قرار دادن ' + title,
            () => { closeModal(); composition('place', {placement, order: 0}); });
          placeBtn.style.cssText = 'flex:1 1 auto;font-size:11px;padding:4px 8px';
          placeRow.append(placeBtn);
        }
        if (placeRow.childElementCount) options.push(placeRow);
        const sections = canvasCommercialSections();
        if (sections.length) {
          const slotWrap = document.createElement('div');
          slotWrap.style.cssText = 'display:flex;flex-direction:column;gap:6px;margin-top:6px';
          const slotChoices = [];
          for (const sec of sections) {
            const anchor = sec.dataset.sectionAnchor;
            const lbl = sec.dataset.sectionLabel || 'بخش';
            slotChoices.push(['before_section:' + anchor, 'پیش از بخش «' + lbl + '»']);
            slotChoices.push(['after_section:' + anchor, 'پس از بخش «' + lbl + '»']);
          }
          const currentVal = slotChoices.some(([k]) => k === selection.group.placement)
            ? selection.group.placement : slotChoices[0][0];
          const slotSelect = field(slotWrap, 'جایگاه نسبت به بخش‌های صفحه', currentVal, {choices: slotChoices});
          const applySlotBtn = button('انتقال ترکیب به جایگاه انتخاب‌شده', () => {
            if (slotSelect.value && slotSelect.value !== selection.group.placement) {
              closeModal();
              composition('place', {placement: slotSelect.value, order: 0});
            }
          }, 'btn-secondary');
          slotWrap.append(applySlotBtn);
          options.push(slotWrap);
        }
      }
      if (tracks.length > 1) {
        const ratioRow = document.createElement('div');
        ratioRow.style.cssText = 'display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin-top:4px';
        for (const [index, leading] of tracks.slice(0, -1).entries()) {
          const trailing = tracks[index + 1];
          const form = document.createElement('form');
          form.style.cssText = 'display:flex;align-items:flex-end;gap:4px;flex:1 1 180px';
          const input = field(form, 'درصد مسیر ' + (index + 1), leading.weight / 100, {
            type: 'number', min: 0.01, max: (leading.weight + trailing.weight - 1) / 100,
          });
          input.step = '0.01';
          input.required = true;
          input.style.width = '76px';
          const applyBtn = button('اعمال نسبت', () => form.requestSubmit());
          applyBtn.style.cssText = 'white-space:nowrap;font-size:11px;padding:4px 8px';
          form.append(applyBtn);
          form.addEventListener('submit', event => {
            event.preventDefault();
            resizeTracks(container, leading, trailing, Math.round(input.valueAsNumber * 100), mode);
          });
          ratioRow.append(form);
        }
        options.push(ratioRow);
      }
      modal('چیدمان ' + (selection.node.name || el('hudTag').textContent), ...options);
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
    hudSaveComp: () => saveLibraryItem('component'),
    btnStudioPreview: () => openPreview(),
    btnStudioExport: openExport,
    btnExitPreview: closePreview,
  };


  for (const id of ['btnQuickClearHeader', 'btnQuickClearFooter']) {
    const topBtn = el(id);
    if (topBtn && !panel.contains(topBtn)) {
      topBtn.hidden = true;
      topBtn.style.display = 'none';
      topBtn.removeAttribute('id');
      topBtn.dataset.v4MovedToRegions = id;
    }
  }

  for (const [id, handler] of Object.entries(bindings)) el(id)?.addEventListener('click', handler);
  if (!data.dev_diagnostics_enabled) {
    for (const id of ['btnIsolationLab', 'btnOpenIsolationFromGallery', 'btnResetFactoryData']) {
      el(id)?.remove();
    }
  }
  for (const tag of document.querySelectorAll('.demo-tag')) {
    if ((tag.textContent || '').includes('محلی') || (tag.textContent || '').includes('بدون سرور')) {
      tag.remove();
    }
  }

  if (data.urls.master) {
    el('btnNewTplScratch').addEventListener('click', () => masterMetadata('create'));
    el('btnNewTplFromExisting').addEventListener('click', async () => {
      if (!registeredPresets.length) await loadMasterSources();
      const body = document.createElement('div');
      const choices = [
        ...(!isPlatformMaster && data.draft ? [['', 'ترکیب پیش‌نویس همین فروشگاه']] : []),
        ...masterSources.map(item => [String(item.id), item.name + ' · پیش‌نویس Master']),
        ...registeredPresets.map(item => ['registered:' + item.key, item.name + ' · قالب پایه ثبت‌شده']),
      ];
      if (!choices.length) {
        const empty = document.createElement('p');
        empty.textContent = 'هیچ قالب پلتفرم یا پایهٔ ثبت‌شده‌ای برای کپی موجود نیست. می‌توانید یک قالب جدید از ابتدا بسازید.';
        body.append(empty);
        modal('ساخت از طرح موجود', body, button('ساخت قالب از ابتدا', () => masterMetadata('create'), 'btn-primary'));
        return;
      }
      const source = field(body, 'منبع قالب', choices[0][0], {choices});
      modal('ساخت از طرح موجود', body, button('ادامه', () => {
        if (!source.value && !isPlatformMaster) masterMetadata('from_customer');
        else if (source.value.startsWith('registered:')) {
          const preset = registeredPresets.find(item => 'registered:' + item.key === source.value);
          if (preset) masterMetadata('from_registered', null, preset);
        } else {
          const found = masterSources.find(item => String(item.id) === source.value);
          if (found) changeMaster('duplicate', {}, found);
        }
      }, 'btn-primary'));
    });
    const input = el('templateImportInput');
    el('btnImportTemplateJson').addEventListener('click', () => input.click());
    if (!el('btnImportTemplateHtml')) {
      const htmlImportBtn = button('ورود قالب HTML / ZIP', () => openHtmlImportModal({privateMode: false}), 'btn-secondary');
      htmlImportBtn.id = 'btnImportTemplateHtml';
      el('btnImportTemplateJson').after(htmlImportBtn);
    }
    if (data.urls.master_instruction && !el('btnMasterInstructionBuilder')) {
      const instBtn = button('دستورالعمل ساخت قالب فروشگاهی', () => openInstructionBuilderModal({privateMode: false}), 'btn-secondary');
      instBtn.id = 'btnMasterInstructionBuilder';
      el('btnImportTemplateHtml').after(instBtn);
    }
    input.addEventListener('change', async () => {
      const file = input.files[0];
      input.value = '';
      if (!file) return;
      try {
        if (file.size > 2 * 1024 * 1024) throw new Error();
        await importMasterTemplate(JSON.parse(await file.text()));
      } catch (error) {
        showMasterImportError(error instanceof SyntaxError ? '' : error.message);
      }
    });
  } else {
    el('envBtnMaster')?.remove();
    el('viewMasterManager')?.remove();
    el('btnSavePublicTemplate')?.remove();
  }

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
  const storeSel = el('globalStoreSelect');
  if (storeSel) {
    const prevLabel = storeSel.previousElementSibling;
    if (prevLabel && prevLabel.tagName === 'SPAN') prevLabel.remove();
    const chip = document.createElement('span');
    chip.className = 'v4-store-chip';
    chip.id = 'v4ActiveStoreChip';
    chip.textContent = data.studio_scope === 'master' ? ('کارخانه قالب · ' + data.store) : data.store;
    storeSel.replaceWith(chip);
  }
  el('artboardPageTitle').textContent = el('pageSelect').selectedOptions[0].textContent;
  const contextTitle = document.createElement('strong');
  contextTitle.textContent = data.master
    ? (data.private_editor ? 'قالب خصوصی — ' : 'Master Studio — ') + data.master
    : 'Customer Studio — ' + data.store;
  function confirmMasterPublication() {
    const body = document.createElement('div');
    const verInp = field(body, 'برچسب یا توضیح نسخه (اختیاری)', '');
    verInp.id = 'pubVerInp';
    verInp.placeholder = 'مثلاً v2 یا اصلاح چیدمان موبایل';
    modal('انتشار نسخهٔ قالب', body,
      button('تأیید انتشار نسخه', () => write('publish', {gallery: true, ...(verInp.value.trim() ? {note: verInp.value.trim()} : {})}), 'btn-primary'));
  }

  if (data.master) {
    el('railBtnMeta').style.display = '';
    el('studioCtxBanner').classList.replace('ctx-customer', 'ctx-master');
    el('btnCustomerPublish').hidden = true;
    el('btnCustomerPublish').style.display = 'none';
    const publish = el('btnSavePublicTemplate');
    if (!data.private_editor) {
      el('envBtnMaster')?.classList.add('active');
      el('envBtnCustomer')?.classList.remove('active');
      publish.style.display = 'inline-flex';
      publish.textContent = 'انتشار در گالری عمومی';
      publish.addEventListener('click', confirmMasterPublication);
    }
  }
  el('studioCtxLeft').replaceChildren(contextTitle);
  const galleryShortcut = button('تغییر قالب از گالری', () => showEnvironment('gallery'));
  galleryShortcut.id = 'ctxGoGal';
  if (data.master) {
    if (data.private_editor) {
      const backPrivate = button('کتابخانهٔ قالب‌های خصوصی', privateLibrary);
      backPrivate.id = 'ctxBackPrivate';
      el('studioCtxRight').append(backPrivate, button('بازگشت به استودیوی مشتری', () => location.assign(location.pathname)));
    } else if (data.urls.master) {
      const backMaster = button('بازگشت به مدیریت قالب‌ها', () => showEnvironment('master'));
      backMaster.id = 'ctxBackM';
      el('studioCtxRight').append(backMaster);
      if (data.urls.platform_admin) {
        const backPlatform = document.createElement('a');
        backPlatform.id = 'ctxBackPlatform';
        backPlatform.className = 'btn-secondary';
        backPlatform.href = data.urls.platform_admin;
        backPlatform.textContent = 'بازگشت به پنل پلتفرم';
        el('studioCtxRight').append(backPlatform);
      }
      if (!data.platform_master) {
        el('studioCtxRight').append(button('بازگشت به استودیوی مشتری', () => location.assign(location.pathname)));
      }
    } else {
      el('studioCtxRight').append(button('بازگشت به استودیوی مشتری', () => location.assign(location.pathname)));
    }
  } else {
    if (data.master_upgrade) {
      const up = data.master_upgrade;
      const badge = document.createElement('span');
      badge.className = 'demo-tag';
      badge.textContent = 'نسخه جدید v' + up.number + ' منتشر شد';
      const applyUp = button('به‌روزرسانی به v' + up.number, () => {
        const preserveWrap = document.createElement('label');
        preserveWrap.style.cssText = 'display:flex;align-items:center;gap:8px;margin:8px 0;font-size:12px;font-weight:600;cursor:pointer';
        const preserveCb = document.createElement('input');
        preserveCb.type = 'checkbox';
        preserveCb.id = 'cbPreserveCustomerDesignSystem';
        preserveCb.checked = true;
        preserveWrap.append(preserveCb, document.createTextNode('حفظ سفارشی‌سازی‌های رنگ و تایپوگرافی فعلی فروشگاه در نسخه جدید'));
        const submitUpgrade = (values = []) => write('template', {
          draft_id: data.draft,
          confirm_replace: true,
          replace_composition: true,
          preserve_customer_design_system: preserveCb.checked,
          ...(up.product_slots ? {product_ids: values.map(([, id]) => Number(id))} : {}),
        }, up.install_url, {installed: true});
        if (up.product_slots) {
          const {body, submit} = templateProductControls(
            Array.from({length: up.product_slots}, (_, i) => i + 1),
            'تأیید به‌روزرسانی قالب',
            submitUpgrade,
          );
          body.prepend(preserveWrap);
          modal('به‌روزرسانی قالب به نسخه ' + up.number, body, submit);
        } else {
          const box = document.createElement('div');
          box.append(preserveWrap);
          modal('به‌روزرسانی قالب به نسخه ' + up.number, box,
            button('تأیید به‌روزرسانی قالب', () => submitUpgrade(), 'btn-primary'));
        }
      }, 'btn-primary');
      applyUp.id = 'ctxApplyUp';
      el('studioCtxRight').append(badge, applyUp);
    }
    if (data.urls.dashboard) {
      const backDash = document.createElement('a');
      backDash.id = 'ctxBackDashboard';
      backDash.className = 'btn-secondary';
      backDash.href = data.urls.dashboard;
      backDash.textContent = 'بازگشت به داشبورد';
      el('studioCtxRight').append(backDash);
    }
    if (data.urls.sliders_hub) {
      const slidersLink = document.createElement('a');
      slidersLink.id = 'ctxSlidersHub';
      slidersLink.className = 'btn-secondary';
      slidersLink.href = data.urls.sliders_hub;
      slidersLink.textContent = 'مدیریت اسلایدرها';
      el('studioCtxRight').append(slidersLink);
    }
    if (data.urls.design_history) {
      const historyLink = document.createElement('a');
      historyLink.id = 'ctxDesignHistory';
      historyLink.className = 'btn-secondary';
      historyLink.href = data.urls.design_history;
      historyLink.textContent = 'تاریخچه نسخه‌ها';
      el('studioCtxRight').append(historyLink);
    }
    el('studioCtxRight').append(galleryShortcut);
    const opsWrap = document.createElement('div');
    opsWrap.className = 'v4-dropdown-wrap';
    const opsMenu = document.createElement('div');
    opsMenu.id = 'v4TemplateOpsMenu';
    opsMenu.className = 'v4-dropdown-menu';
    opsMenu.setAttribute('role', 'menu');
    const opsBtn = button('قالب‌ها و فایل ▾', event => {
      event.stopPropagation();
      const open = opsMenu.classList.toggle('open');
      opsBtn.setAttribute('aria-expanded', String(open));
    }, 'btn-secondary');
    opsBtn.id = 'btnTemplateOpsMenu';
    opsBtn.setAttribute('aria-haspopup', 'menu');
    opsBtn.setAttribute('aria-expanded', 'false');
    const closeOpsMenu = () => {
      opsMenu.classList.remove('open');
      opsBtn.setAttribute('aria-expanded', 'false');
    };
    document.addEventListener('click', event => {
      if (!opsWrap.contains(event.target)) closeOpsMenu();
    });
    function addMenuItem(label, handler, id) {
      const item = button(label, () => { closeOpsMenu(); handler(); }, '');
      item.setAttribute('role', 'menuitem');
      if (id) item.id = id;
      opsMenu.append(item);
      return item;
    }
    if (data.urls.private) {
      addMenuItem('کتابخانهٔ قالب‌های خصوصی', privateLibrary, 'btnPrivateLibrary');
      addMenuItem('ذخیره به‌عنوان قالب خصوصی', () => privateMetadata('from_customer'), 'btnSavePrivateTemplate');
      if (data.urls.private_instruction) {
        addMenuItem('دستورالعمل ساخت قالب فروشگاهی', () => openInstructionBuilderModal({privateMode: true}), 'btnCustomerInstructionBuilder');
      }
      addMenuItem('ورود قالب HTML / ZIP', () => openHtmlImportModal({privateMode: true}), 'btnCustomerImportHtml');
    }
    addMenuItem('خروجی JSON و HTML', openExport, 'btnMenuStudioExport');
    addMenuItem('مدیریت صفحات و بخش‌های مشترک', () => {
      rail = 'pages';
      document.querySelector('.rail .active')?.classList.remove('active');
      document.querySelector('.rail [data-rail="pages"]')?.classList.add('active');
      el('leftPanel').classList.remove('collapsed');
      renderPanel();
      sizeCanvas();
    }, 'btnMenuManageRegions');
    opsWrap.append(opsBtn, opsMenu);
    el('studioCtxRight').append(opsWrap);
  }
  el('btnUndo').disabled = !data.history.can_undo;
  el('btnRedo').disabled = !data.history.can_redo;
  function handleWorkspaceKey(event) {
    if (event.defaultPrevented || !el('viewStudio').classList.contains('active')) return;
    if (event.key === 'Escape') {
      if (activeDrag) endDrag();
      if (el('previewOverlay').classList.contains('open')) closePreview();
      else if (el('elementEditor').classList.contains('open')) el('closeElementEditor').click();
      else if (el('modalBackdrop').classList.contains('open')) closeModal();
      else select(null);
      return;
    }
    const target = event.target;
    if (event.isComposing || target?.matches?.('input, textarea, select') || target?.isContentEditable ||
        el('previewOverlay').classList.contains('open') || el('modalBackdrop').classList.contains('open') ||
        el('elementEditor').classList.contains('open')) return;
    const key = event.key.toLowerCase();
    const modifier = (event.ctrlKey || event.metaKey) && !event.altKey;
    let control;
    if (modifier && key === 'z') control = event.shiftKey ? 'btnRedo' : 'btnUndo';
    else if (modifier && key === 'y') control = 'btnRedo';
    else if (modifier && key === 'd' && selectedElement) control = 'hudDuplicate';
    else if (!modifier && !event.altKey && ['delete', 'backspace'].includes(key) && selectedElement) control = 'hudDelete';
    if (!control) return;
    event.preventDefault();
    if (!busy && !event.repeat) el(control).click();
  }
  document.addEventListener('keydown', handleWorkspaceKey);
  if (savedWorkspace && Object.hasOwn(titles, savedWorkspace.rail)) {
    rail = savedWorkspace.rail;
    zoom = savedWorkspace.zoom;
    for (const id of savedWorkspace.collapsed) collapsedLayers.add(id);
    document.querySelector('.rail .active')?.classList.remove('active');
    document.querySelector('.rail [data-rail="' + rail + '"]')?.classList.add('active');
    el('leftPanel').classList.toggle('collapsed', savedWorkspace.panelClosed);
  }
  renderPanel();
  const {v4Saved, v4Installed, ...viewState} = window.history.state || {};
  status.textContent = typeof v4Saved === 'string' ? v4Saved : 'پیش‌نویس R4';
  if (v4Saved) window.history.replaceState(viewState, '');
  if (data.platform_master) {
    if (el('envBtnCustomer')) el('envBtnCustomer').style.display = 'none';
    if (el('btnGoToActiveStore')) el('btnGoToActiveStore').style.display = 'none';
  }
  function loadCanvas() {
    if (!data.urls.canvas) return;
    const url = urlFor('canvas');
    url.searchParams.set('v4_canvas', '1');
    url.searchParams.set('v4_revision', String(data.revision));
    frame.src = url;
  }
  loadCanvas();
  window.addEventListener('resize', sizeCanvas);
  sizeCanvas();
  setWorkspaceInert(false);
  if (v4Installed) {
    openPreview();
  } else {
    const bootParams = new URLSearchParams(location.search);
    const reqEnv = bootParams.get('env');
    const reqAction = bootParams.get('action');
    const reqPanel = bootParams.get('panel');
    if (data.platform_master && !data.master) {
      showEnvironment(reqEnv === 'gallery' ? 'gallery' : 'master');
    } else if (reqEnv === 'master' && data.urls.master) {
      showEnvironment('master');
    } else if (reqEnv === 'gallery') {
      showEnvironment('gallery');
    } else if (reqAction === 'private' && data.urls.private) {
      privateLibrary();
    } else if (reqAction === 'import' && data.urls.private) {
      openHtmlImportModal({privateMode: true});
    } else if (reqPanel && ['appearance', 'header', 'footer', 'structure'].includes(reqPanel)) {
      const targetRail = reqPanel === 'structure'
        ? 'layers'
        : (reqPanel === 'header' || reqPanel === 'footer')
          ? 'pages'
          : 'design_system';
      if (Object.hasOwn(titles, targetRail)) {
        rail = targetRail;
        document.querySelector('.rail .active')?.classList.remove('active');
        document.querySelector('.rail [data-rail="' + targetRail + '"]')?.classList.add('active');
        el('leftPanel')?.classList.remove('collapsed');
        renderPanel();
      }
    }
  }
})();
