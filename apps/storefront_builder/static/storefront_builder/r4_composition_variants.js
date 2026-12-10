(() => {
  const format = new Intl.NumberFormat('fa-IR');
  const money = value => format.format(value) + ' تومان';
  for (const picker of document.querySelectorAll('[data-composition-axis-picker]')) {
    if (picker.dataset.variantReady) continue;
    const source = document.getElementById(picker.dataset.compositionAxisPicker);
    if (!source) continue;
    const {matrix, default_key: defaultKey} = JSON.parse(source.textContent);
    const axes = [...picker.querySelectorAll('[data-variant-axis]')];
    const variantId = picker.querySelector('input[name="variant_id"]');
    const status = picker.querySelector('[data-variant-status]');
    const targets = picker.closest('.sfb-composition').querySelectorAll(
      '[data-variant-target="' + CSS.escape(variantId.id) + '"]'
    );
    const fallbackImages = new Map(
      [...targets].filter(target => target.dataset.variantKind === 'product_image')
        .map(target => [target, target.firstElementChild?.getAttribute('src')])
    );
    const initial = (defaultKey || Object.keys(matrix)[0])?.split('|') || [];
    axes.forEach((axis, index) => {
      if (initial[index]) axis.value = initial[index];
    });
    function update() {
      const current = matrix[axes.map(axis => axis.value).join('|')];
      const available = Boolean(current?.is_purchasable);
      variantId.value = available ? current.variant_id : '';
      status.textContent = current ? '' : 'این ترکیب وجود ندارد';
      for (const target of targets) {
        const element = target.firstElementChild;
        if (!element) continue;
        switch (target.dataset.variantKind) {
          case 'product_image': {
            const imageUrl = current?.image_url || fallbackImages.get(target);
            if (imageUrl) element.src = imageUrl;
            else element.removeAttribute('src');
            element.hidden = !current || !imageUrl;
            break;
          }
          case 'product_price':
            element.textContent = current ? money(current.price) : '—';
            break;
          case 'product_old_price':
            element.hidden = !current?.savings;
            if (current?.savings) element.textContent = money(current.regular_price);
            break;
          case 'product_discount': {
            const discountPercent = current?.discount_percent || 0;
            element.hidden = !discountPercent;
            if (discountPercent) element.textContent = format.format(discountPercent) + '٪';
            break;
          }
          case 'product_stock':
            element.textContent = available ? 'موجود' : 'ناموجود';
            break;
          case 'add_to_cart':
            element.disabled = !available;
            break;
        }
      }
    }
    picker.dataset.variantReady = '1';
    picker.addEventListener('change', update);
    update();
  }
})();
