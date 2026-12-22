# RastiSi Official Template Authoring Standard (English Technical Specification)

- **Standard Version:** `1.0.0`
- **Engine Compatibility ID:** `rastisi-r4-composition-v1/ai-manifest-v0.2`
- **AI Manifest Format:** `rastisi-ai-template-manifest` (`0.2`)
- **Live Contract Digest (SHA-256):** `a32c90cca607bdd7`

This specification is generated directly from the live RastiSi R4 composition engine and HTML/ZIP compiler registries.

## 1. Authoring Environments & Scope Separation
- **Master Studio (Platform Owner):** Authors portable public templates for the Template Gallery. Must not depend on private store IDs.
- **Customer Studio (Store Administrator):** Imports, edits, saves, and publishes private designs strictly within the authorized store. Never creates Master templates or Gallery releases.
- No template-type selector is exposed; scope is derived strictly from server-side authorization.

## 2. Package Structure & Limits
- **Inputs:** Single UTF-8 `.html` file or `.zip` archive with `index.html` at root (or single top-level folder).
- **Allowed Raster Media:** `image/jpeg, image/png, image/webp` via local relative paths.
- **Icons & SVG:** Use `data-r4-icon="<RS-xxxx>"` (335 Premium V3 icons). Raw inline SVG is not preserved as executable HTML.
- **Approved Font Stacks:** `vazirmatn, vazirmatn_ui, system, tahoma, arial, georgia, serif, sans_serif, monospace`.
- **Hard Compiler & Engine Limits:**
  - Max HTML file: `2097152` bytes | Max ZIP / decompressed: `25165824` bytes (ratio ≤ `100x`)
  - Max files: `240` | Max HTML pages: `32`
  - Max source nodes/page: `220` | Max package source nodes: `2400` | Max depth: `14`
  - Max native R4 nodes: `1536` | Max native depth: `14` | Max native JSON: `1048576` bytes
  - Max asset size: `5242880` bytes | Max total assets: `18874368` bytes
- **Prohibited Files:** `.js, .mjs, .cjs, .php, .py, .sh, .exe, .bat, .svg (as raw executable), symlinks, absolute or .. paths`.

## 3. Hybrid Page Architecture
Uploaded generic forms and form controls do not become functional R4 forms. Use the native contact_info component for contact details. For submissions, link to a published store content page with its platform contact form enabled. Use the actual page link, such as /pages/support/, after the merchant enables the form.

Supported page modes: `configurable, custom_native, standard`.

### Principal Custom-Designed Pages
| Canonical Path | Role | Canonical Filename | Support Status |
|---|---|---|---|
| `/` | `home` | `index.html` | `fully_supported` |
| `/products` | `product_listing` | `products.html` | `fully_supported` |
| `/product-detail` | `product_detail` | `product-detail.html` | `fully_supported` |
| `/collections` | `category` | `categories.html` | `fully_supported` |
| `/brands` | `brand` | `brands.html` | `fully_supported` |
| `/search` | `search` | `search.html` | `fully_supported` |
| `/journal` | `blog_listing` | `blog.html` | `fully_supported` |
| `/journal-article` | `blog_article` | `article.html` | `fully_supported` |
| `/about` | `about` | `about.html` | `fully_supported` |
| `/contact` | `contact` | `contact.html` | `fully_supported` |

### Standard Platform-Supplied Operational & Legal Pages
| Role | Runtime Route | Platform Supplied | Support Status |
|---|---|---|---|
| `cart` | `/cart/` | Yes (Platform-supplied) | `fully_supported` |
| `checkout` | `/checkout/` | Yes (Platform-supplied) | `fully_supported` |
| `payment` | `/checkout/` | Yes (Platform-supplied) | `supported_with_restrictions` |
| `login` | `/account/login/` | Yes (Platform-supplied) | `fully_supported` |
| `account` | `/account/` | Yes (Platform-supplied) | `fully_supported` |
| `orders` | `/account/` | Yes (Platform-supplied) | `fully_supported` |
| `wishlist` | `/account/wishlist/` | Yes (Platform-supplied) | `fully_supported` |
| `legal_pages` | `/pages/<slug>/` | Yes (Platform-supplied) | `supported_with_restrictions` |
| `not_found` | `/404/` | Yes (Platform-supplied) | `fully_supported` |

## 4. HTML & CSS Authoring Contract
- **Native R4 Node Types:** `58` (including `31` commercial components).
- **Valid Markers:** `data-product-slot="0"`, `data-r4-element="<type>"`, `data-r4-icon="<RS-xxxx>"`.
- **Responsive Media Queries:** `@media (max-width: 1024px) { ... } (tablet), @media (max-width: 640px) { ... } (mobile)`.

| CSS Property | Native R4 Mapping | Status | Restrictions |
|---|---|---|---|
| `align-items` | `align_items` | `fully_supported` | stretch, center, start, end, flex-start, flex-end, baseline, normal |
| `aspect-ratio` | `aspectRatio` | `supported_with_restrictions` | Validated against R4 composition_style schema |
| `background-color` | `background` | `fully_supported` | Hex (#RRGGBB) or :root CSS variable resolving to hex |
| `background-image` | `background_asset_id` | `supported_with_restrictions` | Local raster asset url(...) imported into target store MediaAsset |
| `border-bottom-color` | `border_bottom_color` | `fully_supported` | Hex (#RRGGBB) or :root CSS variable |
| `border-bottom-left-radius` | `borderRadiusBL` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `border-bottom-right-radius` | `borderRadiusBR` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `border-bottom-style` | `border_bottom_style` | `fully_supported` | none, solid, dashed, dotted, double |
| `border-bottom-width` | `border_bottom_width_px` | `fully_supported` | 0px..32px |
| `border-color` | `border_color` | `fully_supported` | Hex (#RRGGBB) or :root CSS variable |
| `border-radius` | `radius_corners` | `fully_supported` | 1-4 length values, 0px..256px per corner |
| `border-style` | `border_style` | `fully_supported` | none, solid, dashed, dotted, double |
| `border-top-left-radius` | `borderRadiusTL` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `border-top-right-radius` | `borderRadiusTR` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `border-width` | `border_width_px` | `fully_supported` | 0px..32px |
| `box-shadow` | `custom_shadow` | `supported_with_restrictions` | Single outer shadow (0 or px offsets + #hex/rgb/rgba) or none; inset/multi-shadow unsupported |
| `color` | `foreground` | `fully_supported` | Hex (#RRGGBB) or :root CSS variable resolving to hex |
| `column-gap` | `gap_px` | `supported_with_restrictions` | Normalized to unified gap_px (0..64px) |
| `column-span` | `colSpan` | `supported_with_restrictions` | Validated against R4 composition_style schema |
| `direction` | `direction` | `fully_supported` | rtl or ltr |
| `display` | `flow` | `supported_with_restrictions` | flex (row/column) and grid (1..12 tracks); inline-block/table normalized |
| `flex-wrap` | `flex_wrap` | `fully_supported` | wrap, nowrap, wrap-reverse |
| `font-family` | `font_family` | `supported_with_restrictions` | Mapped to approved FONT_STACKS keys |
| `font-size` | `font_size_px` | `fully_supported` | 10px..72px (px or rem converted at 16px base) |
| `font-weight` | `font_weight` | `fully_supported` | 100..900 integer or normal/bold |
| `gap` | `gap_px` | `fully_supported` | 0px..64px |
| `grid-template-columns` | `grid_tracks` | `supported_with_restrictions` | 1..12 tracks using fr, px, %, auto, or repeat(N, 1fr) |
| `height` | `height` | `supported_with_restrictions` | fixed px (0..4096), 100% -> fill, auto -> hug |
| `justify-content` | `justify_content` | `fully_supported` | stretch, center, start, end, flex-start, flex-end, space-between, space-around, space-evenly, normal |
| `left` | `x_px` | `supported_with_restrictions` | 0px..4096px (free/absolute positioning) |
| `letter-spacing` | `letter_spacing_px` | `fully_supported` | -20px..64px |
| `line-height` | `line_height` | `fully_supported` | 0.25..10 unitless |
| `margin` | `margin_edges` | `supported_with_restrictions` | 1-4 numeric px/rem values (-256px..256px); auto is UNSUPPORTED (use parent flex alignment) |
| `margin-bottom` | `marginBottom` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `margin-left` | `marginLeft` | `supported_with_restrictions` | Numeric px/rem (-256px..256px) ONLY; 'auto' is UNSUPPORTED (center with parent flex) |
| `margin-right` | `marginRight` | `supported_with_restrictions` | Numeric px/rem (-256px..256px) ONLY; 'auto' is UNSUPPORTED (center with parent flex) |
| `margin-top` | `marginTop` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `object-fit` | `objectFit` | `supported_with_restrictions` | Validated against R4 composition_style schema |
| `opacity` | `opacity_pct` | `fully_supported` | 0..1 normalized to 0..100% |
| `order` | `order` | `fully_supported` | -100..100 integer |
| `overflow` | `overflow` | `fully_supported` | visible, hidden, clip, auto, scroll |
| `padding` | `padding_edges` | `fully_supported` | 1-4 length values, 0px..256px per edge |
| `padding-bottom` | `paddingBottom` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `padding-left` | `paddingLeft` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `padding-right` | `paddingRight` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `padding-top` | `paddingTop` | `fully_supported` | 0px..256px (margin: -256px..256px; numeric only) |
| `position` | `position` | `supported_with_restrictions` | static, relative, absolute only (fixed/sticky normalized or warned) |
| `row-gap` | `gap_px` | `supported_with_restrictions` | Normalized to unified gap_px (0..64px) |
| `row-span` | `rowSpan` | `supported_with_restrictions` | Validated against R4 composition_style schema |
| `text-align` | `align` | `fully_supported` | start, center, end, left, right, justify |
| `text-decoration` | `text_decoration` | `fully_supported` | none, underline, overline, line-through |
| `top` | `y_px` | `supported_with_restrictions` | 0px..4096px (free/absolute positioning) |
| `white-space` | `whiteSpace` | `supported_with_restrictions` | Validated against R4 composition_style schema |
| `width` | `width` | `supported_with_restrictions` | fixed px (0..4096), 100% -> fill, auto -> hug |
| `z-index` | `z_index` | `fully_supported` | -100..100 integer |

### Unsupported CSS Features
- **Pseudo-elements (::before, ::after)** (`unsupported`): Compiled to static R4 nodes; decorative pseudo-elements are not preserved.
- **CSS Animations & Keyframes (@keyframes, animation)** (`unsupported`): Not part of deterministic R4 style schema.
- **position: fixed / position: sticky** (`unsupported`): Only static, relative, and absolute are supported on R4 nodes.
- **CSS calc(), clamp(), min(), max()** (`unsupported`): Use explicit px, rem, %, or fr track values.
- **External @import / @font-face remote URLs** (`unsupported`): Use approved built-in FONT_STACKS keys to guarantee offline/RTL typography.
- **Complex grid-template-areas / subgrid** (`unsupported`): Use grid-template-columns with 1..12 explicit tracks.
- **Universal selector '*' resets (non-box-sizing)** (`unsupported`): Triggers unsupported_css_selector; apply resets to body or explicit classes.
- **margin-left: auto / margin-right: auto / margin: 0 auto** (`unsupported`): R4 length parser accepts numeric px/rem only; use parent flex centering.
- **border-top-* / border-left-* / border-right-*** (`unsupported`): Only all-sides border-* and border-bottom-* are supported in R4 style schema.

## 5. Data Bindings Contract
| Binding ID | Status | Allowed Composition Nodes | Requires `data-product-slot` |
|---|---|---|---|
| `rastisi.data.cart` | `partially_supported` | `add_to_cart, cart` | No |
| `rastisi.data.catalog.brands` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.catalog.categories` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.catalog.collections` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.catalog.search` | `fully_supported` | `search` | No |
| `rastisi.data.content-pages` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.product.attributes.category-schema` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.product.card` | `fully_supported` | `add_to_cart, container, frame, group, product_discount, product_image, product_old_price, product_price, product_stock, product_title, product_variants, section, wishlist` | Yes |
| `rastisi.data.product.discount` | `fully_supported` | `product_discount` | Yes |
| `rastisi.data.product.media` | `fully_supported` | `product_image` | Yes |
| `rastisi.data.product.old-price` | `fully_supported` | `product_old_price` | Yes |
| `rastisi.data.product.price` | `fully_supported` | `product_price` | Yes |
| `rastisi.data.product.stock` | `fully_supported` | `product_stock` | Yes |
| `rastisi.data.product.variants` | `fully_supported` | `product_variants` | Yes |
| `rastisi.data.resource-source` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.store.branding` | `fully_supported` | `logo` | No |
| `rastisi.data.store.identity` | `fully_supported` | `account, logo` | No |
| `rastisi.data.store.navigation` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.store.settings-public` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.store.social-links` | `supported_with_restrictions` | `—` | No |
| `rastisi.data.wishlist` | `partially_supported` | `wishlist` | Yes |

## 6. Global Design System
- **Semantic Colors:** `primary, secondary, accent, background, surface, text, muted, success, warning, error`
- **Propagates to Standard Operational Pages:** Yes (WCAG AA contrast ≥ 4.5:1 on buttons, inputs, cards, tables, `:focus-visible`, `:disabled`).

## 7. Repeating Catalogue Bindings & Responsive Commercial Safety
- **Live Repeating Catalogue (`catalog_grid`):** Use `data-r4-element="catalog_grid"` with `data-r4-source="auto|newest|bestsellers|discounted"`, `data-r4-limit="6"`, and `data-columns="3"`. Published commercial storefronts always render authorized store records and never leak design-time sample cards.
- **Mandatory Responsive Commercial Safety:** Hiding mandatory operational components (directly or via a hidden ancestor) on Desktop, Tablet, OR Mobile is blocked before publication (`hidden_mandatory_commercial_component` / `missing_mandatory_checkout_component`).
- **Mobile Navigation (`mobile_nav`):** Preserves the authored header menu hierarchy and authorized destinations.

## 8. Security Contract
- **Executable JavaScript (<script>, inline on* handlers, javascript: URLs, .js files)** (`stripped_or_blocked`)
- **Embedded frames & plugins (<iframe>, <frame>, <object>, <embed>)** (`stripped_or_blocked`)
- **Django / server template expressions ({{ }}, {% %}, {# #})** (`blocked`)
- **Imported payment logic, checkout form action overrides, or client-controlled prices/totals** (`blocked`)
- **External executable dependencies or remote unapproved asset hotlinks** (`blocked_or_warned`)
- **Cross-store / unauthorized resource IDs (store_id, tenant_id, foreign product_id/asset_id)** (`blocked`)
- **Archive path traversal (.., absolute paths, symlinks, zip bombs > 100x ratio)** (`blocked`)
- **Embedded credentials, API keys, tokens, or sensitive customer PII** (`blocked`)
