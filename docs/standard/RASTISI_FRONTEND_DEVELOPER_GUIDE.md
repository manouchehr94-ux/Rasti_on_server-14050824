# RastiSi Frontend Developer Guide — Building Native R4 HTML/ZIP Templates

**Standard Version:** `1.0.0` | **Engine Compatibility:** `rastisi-r4-composition-v1/ai-manifest-v0.2`

## Quick Start Checklist
1. Create a UTF-8 folder with `index.html` (homepage) and optional principal pages (`products.html`, `product-detail.html`, `categories.html`, `about.html`, `contact.html`).
2. Place CSS in `assets/style.css` and local raster images (`.png`, `.jpg`, `.webp`) in `assets/images/`.
3. Define `:root` semantic colors (`--primary`, `--secondary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`) with ≥ 4.5:1 text contrast.
4. Put shared header inside `<header>` and shared footer inside `<footer>`.
5. Mark commercial widgets with exact R4 markers:
   - Store logo: `<a class="store-logo" href="/">...</a>`
   - Search: `<input type="search" placeholder="...">` or `data-r4-element="search"`
   - Account / Cart: `class="store-account"`, `class="store-cart"`
   - Product card slot: `<article class="product-card" data-product-slot="0">` containing `data-r4-element="product_image"`, `product_title`, `product_price`, `add_to_cart`, `wishlist`.
   - Catalog / PDP widgets: `data-r4-element="catalog_filters"`, `catalog_grid`, `catalog_pagination`, `product_gallery`, `product_description`, `product_attributes`, `related_products`.
6. Do **not** include `<script>`, `.js` files, `<iframe>`, inline `on*` handlers, Django template syntax, or custom checkout/payment backends.
7. Zip the folder and run RastiSi Preflight Validator in Master Studio or Customer Studio before importing.

## Minimal Valid Product Card Example
```html
<article class="product-card" data-product-slot="0">
  <div data-r4-element="product_image"></div>
  <h3 data-r4-element="product_title">Sample Product</h3>
  <span data-r4-element="product_price">2,500,000</span>
  <button data-r4-element="add_to_cart">افزودن به سبد خرید</button>
</article>
```
