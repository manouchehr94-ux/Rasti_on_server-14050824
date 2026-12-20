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

## Minimal Valid Product Card & Repeating Catalogue Examples
```html
<!-- Portable product slot card -->
<article class="product-card" data-product-slot="0">
  <div data-r4-element="product_image"></div>
  <h3 data-r4-element="product_title">Sample Product</h3>
  <span data-r4-element="product_price">2,500,000</span>
  <button data-r4-element="add_to_cart">افزودن به سبد خرید</button>
</article>

<!-- Live repeating catalogue grid bound to authorized store data -->
<section data-r4-element="catalog_grid" data-r4-source="newest" data-r4-limit="6" data-columns="3" data-empty-label="محصولی یافت نشد."></section>

<!-- Responsive Global Design System & Safe Breakpoints -->
<style>
  :root { --primary: #1a2433; --accent: #c59d5f; --background: #faf9f6; --surface: #ffffff; --text: #16181d; --muted: #64748b; }
  .hero-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
  @media (max-width: 767px) { .hero-grid { grid-template-columns: 1fr; } }
</style>
```
> **Mandatory Responsive Commercial Safety:** Never apply `display: none` (or hidden ancestors) to mandatory checkout or operational components at Desktop, Tablet, or Mobile breakpoints.
