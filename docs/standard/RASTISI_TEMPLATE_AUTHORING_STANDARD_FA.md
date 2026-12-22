# استاندارد رسمی طراحی و تولید قالب فروشگاهی راستی‌سی (RastiSi Template Authoring Standard)

- **نسخه استاندارد:** `1.0.0`
- **شناسه سازگاری موتور:** `rastisi-r4-composition-v1/ai-manifest-v0.2`
- **فرمت مانیفست هوشمند:** `rastisi-ai-template-manifest` (نسخه `0.2`)
- **امضای زنده قرارداد (SHA-256):** `a32c90cca607bdd7`

این سند مستقیماً از رجیستری‌های زندهٔ موتور بومی **R4** و کامپایلر **HTML/ZIP** تولید شده است و هیچ قابلیت پشتیبانی‌نشده‌ای را تبلیغ نمی‌کند.

## ۱. تفکیک محیط‌های ساخت قالب (بدون انتخابگر نوع قالب)
- **استودیوی مستر (Master Studio — مالک پلتفرم):** قالب‌های عمومی و قابل حمل برای انتشار در گالری عمومی می‌سازد. وابستگی به شناسه‌های خصوصی فروشگاه مرجع مجاز نیست.
- **استودیوی مشتری (Customer Studio — مدیر فروشگاه):** قالب‌های خصوصی اختصاصی همان فروشگاه را مستقیماً وارد، ویرایش، ذخیره و منتشر می‌کند و هرگز قالب عمومی یا رکورد گالری نمی‌سازد.
- مالکیت و مقصد قالب به‌صورت خودکار از محیط مجاز سمت سرور تعیین می‌شود.

## ۲. ساختار بسته (HTML تکی یا ZIP)
- **ورودی مجاز:** فایل تکی `.html` یا بسته `.zip` با کدگذاری `UTF-8` و فایل ورودی `index.html`.
- **رسانه‌های مجاز:** `image/jpeg, image/png, image/webp` با مسیر نسبی محلی (بدون `..` یا مسیر مطلق).
- **آیکون‌ها:** از `data-r4-icon="RS-xxxx"` (۳۳۵ آیکون استاندارد V3) استفاده کنید؛ SVG خام اجرایی نگهداری نمی‌شود.
- **فونت‌های مجاز:** `vazirmatn`, `vazirmatn_ui`, `system`, `tahoma`, `arial`, `georgia`, `serif`, `sans_serif`, `monospace`.
- **سقف‌های فنی واقعی کامپایلر:**
  - حداکثر حجم فایل HTML: `2 MB`
  - حداکثر حجم آرشیو ZIP و حجم بازشده: `24 MB` (نسبت فشرده‌سازی ≤ `100x`)
  - حداکثر تعداد فایل در آرشیو: `240` | حداکثر صفحات HTML: `32`
  - حداکثر گره منبع در هر صفحه: `220` | کل بسته: `2400` | حداکثر عمق: `14`
  - سقف سند بومی R4: `1536` گره، عمق `14`، حجم `1024 KB`
  - حداکثر حجم هر تصویر: `5 MB` | مجموع تصاویر: `18 MB`
- **فایل‌های ممنوع:** `.js, .mjs, .cjs, .php, .py, .sh, .exe, .bat, .svg (as raw executable), symlinks, absolute or .. paths`.

### نمونه ساختار استاندارد بسته ZIP
```text
storefront-template.zip
├── index.html
├── products.html
├── product-detail.html
├── categories.html
├── about.html
└── assets/
    ├── style.css
    ├── hero.png
    └── card-1.webp
```

## ۳. معماری هیبریدی صفحات
فرم‌های عمومی و فیلدهای بارگذاری‌شده به فرم عملیاتی R4 تبدیل نمی‌شوند. برای اطلاعات تماس از مؤلفه contact_info استفاده کنید. برای ارسال پیام، به صفحه محتوای منتشرشده فروشگاه که فرم تماس پلتفرم در آن فعال است پیوند دهید. پس از فعال‌سازی فرم، از مسیر واقعی صفحه، مانند /pages/support/، استفاده کنید.

حالت‌های پشتیبانی‌شدهٔ صفحه: `configurable, custom_native, standard`.

### صفحات اصلی قابل طراحی سفارشی (Principal Pages)
| مسیر کانونیکال | نقش صفحه | نام فایل استاندارد | وضعیت پشتیبانی |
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

### صفحات عملیاتی و حقوقی تأمین‌شده توسط پلتفرم (Standard System Pages)
نیازی به طراحی مجدد این صفحات در هر بسته نیست؛ پلتفرم آن‌ها را با ارث‌بری از Global Design System تأمین می‌کند (محتوای حقوقی هر فروشگاه جداگانه مدیریت می‌شود):

| نقش | مسیر اجرایی | تأمین خودکار | وضعیت پشتیبانی |
|---|---|---|---|
| `cart` | `/cart/` | بله (تأمین خودکار پلتفرم) | `fully_supported` |
| `checkout` | `/checkout/` | بله (تأمین خودکار پلتفرم) | `fully_supported` |
| `payment` | `/checkout/` | بله (تأمین خودکار پلتفرم) | `supported_with_restrictions` |
| `login` | `/account/login/` | بله (تأمین خودکار پلتفرم) | `fully_supported` |
| `account` | `/account/` | بله (تأمین خودکار پلتفرم) | `fully_supported` |
| `orders` | `/account/` | بله (تأمین خودکار پلتفرم) | `fully_supported` |
| `wishlist` | `/account/wishlist/` | بله (تأمین خودکار پلتفرم) | `fully_supported` |
| `legal_pages` | `/pages/<slug>/` | بله (تأمین خودکار پلتفرم) | `supported_with_restrictions` |
| `not_found` | `/404/` | بله (تأمین خودکار پلتفرم) | `fully_supported` |

## ۴. قرارداد HTML و CSS بومی
- **تعداد کل گره‌های بومی R4:** `58` نوع گره شامل `31` کامپوننت تجاری.
- **نشانگرهای معتبر HTML:**
  - جایگاه قابل حمل محصول: `data-product-slot="0"`
  - عنصر بومی: `data-r4-element="<type>"`
  - آیکون بومی: `data-r4-icon="<RS-xxxx>"`
  - کلاس‌های تجاری شناخته‌شده: `brand-logo, site-account, site-cart, site-logo, site-search, store-account, store-cart, store-logo, store-search`
  - کلاس‌های محصول شناخته‌شده: `add-to-cart, product-add-to-cart, product-discount, product-image, product-old-price, product-price, product-stock, product-title, product-variants, wishlist`
- **واکنش‌گرایی (Responsive):** `@media (max-width: 1024px) { ... } (tablet), @media (max-width: 640px) { ... } (mobile)`
- **ویژگی‌های CSS پشتیبانی‌شده:**

| ویژگی CSS | نگاشت بومی R4 | وضعیت | محدودیت / توضیح |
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

### موارد پشتیبانی‌نشده در CSS
- **Pseudo-elements (::before, ::after)** (`unsupported`): Compiled to static R4 nodes; decorative pseudo-elements are not preserved.
- **CSS Animations & Keyframes (@keyframes, animation)** (`unsupported`): Not part of deterministic R4 style schema.
- **position: fixed / position: sticky** (`unsupported`): Only static, relative, and absolute are supported on R4 nodes.
- **CSS calc(), clamp(), min(), max()** (`unsupported`): Use explicit px, rem, %, or fr track values.
- **External @import / @font-face remote URLs** (`unsupported`): Use approved built-in FONT_STACKS keys to guarantee offline/RTL typography.
- **Complex grid-template-areas / subgrid** (`unsupported`): Use grid-template-columns with 1..12 explicit tracks.
- **Universal selector '*' resets (non-box-sizing)** (`unsupported`): Triggers unsupported_css_selector; apply resets to body or explicit classes.
- **margin-left: auto / margin-right: auto / margin: 0 auto** (`unsupported`): R4 length parser accepts numeric px/rem only; use parent flex centering.
- **border-top-* / border-left-* / border-right-*** (`unsupported`): Only all-sides border-* and border-bottom-* are supported in R4 style schema.

## ۵. قرارداد اتصال داده (Data Bindings)
| شناسه اتصال | وضعیت | گره‌های بومی مجاز | نیازمند `data-product-slot` |
|---|---|---|---|
| `rastisi.data.cart` | `partially_supported` | `add_to_cart, cart` | خیر |
| `rastisi.data.catalog.brands` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.catalog.categories` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.catalog.collections` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.catalog.search` | `fully_supported` | `search` | خیر |
| `rastisi.data.content-pages` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.product.attributes.category-schema` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.product.card` | `fully_supported` | `add_to_cart, container, frame, group, product_discount, product_image, product_old_price, product_price, product_stock, product_title, product_variants, section, wishlist` | بله |
| `rastisi.data.product.discount` | `fully_supported` | `product_discount` | بله |
| `rastisi.data.product.media` | `fully_supported` | `product_image` | بله |
| `rastisi.data.product.old-price` | `fully_supported` | `product_old_price` | بله |
| `rastisi.data.product.price` | `fully_supported` | `product_price` | بله |
| `rastisi.data.product.stock` | `fully_supported` | `product_stock` | بله |
| `rastisi.data.product.variants` | `fully_supported` | `product_variants` | بله |
| `rastisi.data.resource-source` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.store.branding` | `fully_supported` | `logo` | خیر |
| `rastisi.data.store.identity` | `fully_supported` | `account, logo` | خیر |
| `rastisi.data.store.navigation` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.store.settings-public` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.store.social-links` | `supported_with_restrictions` | `—` | خیر |
| `rastisi.data.wishlist` | `partially_supported` | `wishlist` | بله |

## ۶. سیستم طراحی سراسری (Global Design System)
- **توکن‌های رنگ معنایی:** `primary` (رنگ اصلی), `secondary` (رنگ ثانویه), `accent` (رنگ تاکیدی), `background` (پس‌زمینه), `surface` (سطح کارت‌ها), `text` (رنگ متن), `muted` (متن فرعی), `success` (موفقیت), `warning` (هشدار), `error` (خطا)
- **پیشنهاد تعریف در CSS:** تعریف متغیرها در `:root` (مانند `--primary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`).
- **انتشار خودکار به صفحات استاندارد فروشگاه:** بله (شامل دکمه‌ها، ورودی‌ها، کارت‌ها، جداول و حالت‌های `:focus-visible` و `:disabled` با کنتراست حداقل `4.5:1`).

## ۷. اتصال فهرست تکرارشونده محصولات و ایمنی واکنش‌گرا
- **شبکه محصولات زنده (`catalog_grid`):** با ویژگی‌های `data-r4-element="catalog_grid"`، `data-r4-source="auto|newest|bestsellers|discounted"`، `data-r4-limit="6"` و `data-columns="3"` به کاتالوگ واقعی فروشگاه متصل می‌شود و در فروشگاه منتشرشده هرگز مقادیر نمونه طراحی نشت نمی‌دهد.
- **ایمنی واکنش‌گرای اجزای عملیاتی:** مخفی کردن اجزای عملیاتی الزامی (مستقیماً یا از طریق والد مخفی) در هر یک از نماهای دسکتاپ، تبلت یا موبایل (`display: none` / `overrides.*.hidden`) هنگام انتشار مسدود می‌شود (`hidden_mandatory_commercial_component` / `missing_mandatory_checkout_component`).
- **ناوبری موبایل (`mobile_nav`):** سلسله‌مراتب منوی واقعی هدر قالب و مقصدهای مجاز را حفظ می‌کند.

## ۸. قرارداد امنیتی (Security Contract)
- **Executable JavaScript (<script>, inline on* handlers, javascript: URLs, .js files)** (`stripped_or_blocked`)
- **Embedded frames & plugins (<iframe>, <frame>, <object>, <embed>)** (`stripped_or_blocked`)
- **Django / server template expressions ({{ }}, {% %}, {# #})** (`blocked`)
- **Imported payment logic, checkout form action overrides, or client-controlled prices/totals** (`blocked`)
- **External executable dependencies or remote unapproved asset hotlinks** (`blocked_or_warned`)
- **Cross-store / unauthorized resource IDs (store_id, tenant_id, foreign product_id/asset_id)** (`blocked`)
- **Archive path traversal (.., absolute paths, symlinks, zip bombs > 100x ratio)** (`blocked`)
- **Embedded credentials, API keys, tokens, or sensitive customer PII** (`blocked`)
