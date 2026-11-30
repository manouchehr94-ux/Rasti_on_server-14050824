/* «پیش‌نمایش» (Draft customer view) — presentation only: no fetch, no storage, no write. Keeps the visitor inside the Draft view:
   an internal storefront link / search form is mapped to the matching Draft PAGE TYPE (home, listing, search, product, collection, cart) and opened
   here; anything else (checkout, account, add-to-cart, a domain page) is refused with a visible note — it never opens the published storefront. */
(function () {
  var script = document.currentScript;
  var base = script ? script.getAttribute('data-page-url') : '';
  var note = document.querySelector('[data-sfb-draft-note]');
  var timer = null;

  function say(text) {
    if (!note) return;
    note.textContent = text;
    note.hidden = false;
    clearTimeout(timer);
    timer = setTimeout(function () { note.hidden = true; }, 5000);
  }

  function pageTypeFor(url) {
    var path = url.pathname.replace(/\/+$/, '') || '/';
    if (path === '/') return 'home';
    if (path === '/products') return url.searchParams.get('q') ? 'search' : 'listing';
    if (/^\/products\/[^/]+$/.test(path)) return 'product_detail';
    if (path === '/collections' || /^\/collections\/[^/]+$/.test(path)) return 'collection';
    if (path === '/cart') return 'cart';
    return '';
  }

  function go(type, source) {
    var target = new URL(base, window.location.href);
    target.searchParams.set('page', type);
    if (source && (type === 'listing' || type === 'search')) {
      for (var key of ['category', 'brand', 'q', 'sort', 'min_price', 'max_price', 'discounted', 'availability', 'in_stock', 'out_of_stock']) {
        if (source.searchParams.has(key)) target.searchParams.set(key, source.searchParams.get(key));
      }
    }
    if (source && type === 'collection') {
      var match = source.pathname.match(/^\/collections\/([^/]+)\/?$/);
      if (match) target.searchParams.set('collection', decodeURIComponent(match[1]));
      if (source.searchParams.has('page')) target.searchParams.set('p', source.searchParams.get('page'));
    }
    window.location.assign(target);
  }

  document.addEventListener('click', function (evt) {
    var a = evt.target.closest ? evt.target.closest('a[href]') : null;
    if (!a || evt.defaultPrevented) return;
    var href = a.getAttribute('href') || '';
    if (!href || href.charAt(0) === '#' || /^(mailto|tel):/i.test(href)) return;
    var url;
    try { url = new URL(href, window.location.href); } catch (e) { return; }
    if (url.origin !== window.location.origin) return;               // an external link (e.g. Instagram) behaves as for a customer
    if (url.pathname === window.location.pathname) return;
    evt.preventDefault();
    var type = pageTypeFor(url);
    if (type) { go(type, url); return; }
    say('این پیوند در پیش‌نمایش پیش‌نویس باز نمی‌شود؛ پیش‌نمایش فقط صفحه‌های اصلی، محصولات، جستجو، کالکشن و سبد را نشان می‌دهد.');
  }, true);

  document.addEventListener('submit', function (evt) {
    var form = evt.target;
    if (form.method === 'dialog' && form.closest('[data-cart-drawer]')) return;
    evt.preventDefault();
    var q = form && form.querySelector ? form.querySelector('input[name="q"]') : null;
    if (q && /\/products\/?$/.test(new URL(form.getAttribute('action') || '/products/', window.location.href).pathname)) { go('search'); return; }
    say('در پیش‌نمایش پیش‌نویس ثبت فرم، افزودن به سبد و ورود انجام نمی‌شود.');
  }, true);
})();
