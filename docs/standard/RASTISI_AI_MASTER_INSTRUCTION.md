# دستورالعمل فنی ساخت قالب فروشگاهی راستی‌سی (کامپایلر قرارداد قطعی v2.0.0)
- **نسخه استاندارد:** `1.0.0`
- **شناسه سازگاری موتور:** `rastisi-r4-composition-v1/ai-manifest-v0.2`
- **امضای زنده رجیستری (SHA-256):** `4517f8c7d33df6b2`
- **امضای قرارداد کانونیکال (SHA-256):** `ce944bf75c6ebb34`
- **وضعیت اعتبارسنجی پیش از خروجی:** `READY` (`20` الزام ثبت‌شده)
- **پروفایل مدل / آداپتور:** `universal`
- مقصد این قالب **Master Studio (قالب عمومی قابل انتشار در گالری)** است؛ بنابراین قالب باید ۱۰۰٪ قابل حمل (Portable) باشد و هیچ شناسه محصول یا داده خصوصی فروشگاه مرجع را هاردکد نکند (`SCOPE-001`).

> آداپتور اجرا (`universal`): تمام شناسه‌های الزام MUST / MUST NOT را عیناً اجرا کنید و بسته کامل ZIP به همراه `VALIDATION_REPORT.md` و SHA-256 تحویل دهید.

## ۱. لایه ۲ — شرح طراحی اختصاصی فروشگاه
- **نام قالب:** قالب فروشگاهی مدرن راستی‌سی
- **صنف / حوزه کسب‌وکار:** فروشگاه آنلاین عمومی
- **سبک طراحی:** مدرن، تمیز و حرفه‌ای
- **زبان و جهت:** `fa` / `RTL`
- **پالت رنگ معنایی (`:root`):** `--primary: #1b3a6b`, `--secondary: #335c9e`, `--accent: #0f766e`, `--background: #f8fafc`, `--surface: #ffffff`, `--text: #0f172a` (کنتراست حداقل `4.5:1`)
- **ترجیحات رنگ:** پالت متعادل با کنتراست حداقل 4.5:1 برای متن و دکمه‌ها
- **ترجیحات تایپوگرافی:** Vazirmatn برای فارسی با سلسله‌مراتب واضح تیتر و متن
- **سربرگ مشترک (`<header>` ← `shared_header`):** لوگو، منوی اصلی دسته‌بندی‌ها، جستجو، حساب کاربری و سبد خرید
- **پاورقی مشترک (`<footer>` ← `shared_footer`):** معرفی برند، لینک‌های سریع، اطلاعات تماس (یا Placeholder شفاف)، شبکه‌های اجتماعی و کپی‌رایت
- **ساختار ناوبری (`<nav>`):** خانه (/), محصولات (/products), دسته‌بندی‌ها (/collections), درباره ما (/about), تماس (/contact)
- **بخش‌های صفحه اصلی:** بنر قهرمان (Hero)، نوار اعتماد، دسته‌بندی‌های منتخب، شبکه محصولات پرفروش (با جایگاه قابل حمل محصول)، بنر تبلیغاتی میانی، دیدگاه مشتریان
- **طراحی کارت محصول:** تصویر محصول، عنوان، قیمت، قیمت قبلی/تخفیف، دکمه افزودن به سبد خرید و علاقه‌مندی
- **طراحی صفحه جزئیات محصول:** مسیر راهنما، گالری محصول، عنوان، قیمت، انتخاب تنوع، تعداد، افزودن به سبد خرید، توضیحات، ویژگی‌ها و محصولات مرتبط
- **الزامات رسانه و تصاویر:** تصاویر محلی PNG/JPEG/WebP با مسیر نسبی در assets/images/ و نسبت ابعاد واقعی
- **الزامات واکنش‌گرایی:** چیدمان کامل در عرض‌های 1440، 1200، 1024، 768، 390 و 360 پیکسل بدون اسکرول افقی

### فهرست دقیق صفحات الزامی (`PAGE-001`، `PAGE-002` — مجموعاً 5 فایل HTML)
| نام دقیق فایل HTML | مسیر کانونیکال | نقش صفحه | بخش‌های الزامی |
|---|---|---|---|
| `index.html` | `/` | `home` | بنر قهرمان (Hero)، نوار اعتماد، دسته‌بندی‌های منتخب، محصولات منتخب (جایگاه قابل حمل یا catalog_grid)، بنر تبلیغاتی میانی، دیدگاه مشتریان (نمونه طراحی) |
| `products.html` | `/products` | `product_listing` | سربرگ کاتالوگ، فیلترهای کاتالوگ، شبکه زنده محصولات، صفحه‌بندی |
| `product-detail.html` | `/product-detail` | `product_detail` | مسیر راهنما (Breadcrumb)، گالری تصاویر محصول، عنوان، قیمت، قیمت قبلی، تخفیف و موجودی، انتخاب تنوع، تعداد، افزودن به سبد و علاقه‌مندی، توضیحات و ویژگی‌های فنی، محصولات مرتبط |
| `categories.html` | `/collections` | `category` | سربرگ دسته‌بندی‌ها، شبکه کارت‌های دسته‌بندی، محصولات منتخب کالکشن |
| `about.html` | `/about` | `about` | سربرگ درباره ما، داستان برند، مزیت‌های اصلی، فراخوان مشاهده محصولات |

> **قانون قطعی مسیرها:** هر مسیر کانونیکال باید دقیقاً یک فایل HTML در ریشه داشته باشد. از ساخت نسخه‌های تکراری `*/index.html` (مانند `about/index.html` در کنار `about.html`) و اختراع صفحات ناخواسته اکیداً خودداری کنید.

## ۲. صفحات عملیاتی تأمین‌شده توسط پلتفرم (`PAGE-003` — ساخت بک‌اند فروشگاهی ممنوع است)
پلتفرم راستی‌سی صفحات عملیاتی و حقوقی زیر را به‌صورت خودکار و امن با ارث‌بری از Global Design System تأمین می‌کند:
`cart (/cart/), checkout (/checkout/), payment (/checkout/), login (/account/login/), account (/account/), orders (/account/), wishlist (/account/wishlist/), legal_pages (/pages/<slug>/), not_found (/404/)`
اجزای الزامی تسویه‌حساب در صورت سفارشی‌سازی: `checkout_customer, checkout_payment, checkout_shipping, checkout_submit`.
**ممنوعیت صریح:** هیچ بک‌اند فروشگاهی جداگانه، سبد خرید جاوااسکریپتی، پرداخت سفارشی یا API خارجی نسازید.

## ۳. لایه ۱ — قرارداد عمومی تغییرناپذیر پلتفرم و سقف‌های قطعی (`ZIP-001`، `LAYOUT-002`)
- خروجی را به‌صورت یک بسته `.zip` با کدگذاری `UTF-8`، فایل `index.html` در ریشه و فایل CSS مستقل `assets/style.css` (`<link rel="stylesheet" href="assets/style.css">`) تحویل دهید (`<style>` داخلی توسط Importer نادیده گرفته می‌شود).
- فرمت‌های مجاز تصاویر محلی: `image/jpeg, image/png, image/webp` با هدر باینری معتبر و مسیر نسبی.
- سقف‌های قطعی کامپایلر و موتور R4 (استخراج‌شده از سورس زنده):
  - حجم HTML ≤ `2097152` بایت (`2 MB`) | حجم ZIP و بازشده ≤ `25165824` بایت (`24 MB`، نسبت ≤ `100x`)
  - تعداد فایل‌ها ≤ `240` | صفحات HTML ≤ `32` | هر تصویر ≤ `5242880` بایت | کل تصاویر ≤ `18874368` بایت
  - گره‌های منبع هر صفحه ≤ `220` | کل بسته ≤ `2400` | عمق HTML ≤ `14`
  - **قانون تودرتویی کانتینرها (`LAYOUT-002`):** تودرتویی کانتینرهای HTML را حداکثر `≤ 6` سطح نگه دارید (هر کانتینر تودرتو ۲ سطح بومی R4 ایجاد می‌کند؛ عمق ۷ باعث نقض سقف `native_max_depth = 14` می‌شود).
  - سقف سند بومی R4: حداکثر `1536` گره، عمق `14`، حجم `1048576` بایت.

## ۴. قرارداد دقیق نشانگرهای HTML، عناصر و اتصال داده (`ELEM-001`، `BIND-001`، `SLOT-001`)
- بخش‌های مشترک: `<header>` ← `shared_header` و `<footer>` ← `shared_footer`.
- کارت محصول قابل حمل: `<article class="product-card" data-product-slot="0">` (شماره‌گذاری یکتا و متوالی `0, 1, 2...`؛ تعداد جایگاه برنامه‌ریزی‌شده: `4`).
- مقادیر معتبر `data-r4-element` (`54`): `account, account_addresses, account_orders, account_profile, add_to_cart, auth_form, blog_article_body, blog_posts, button, cart, cart_actions, cart_coupon, cart_empty_state, cart_items, cart_summary, catalog_filters, catalog_grid, catalog_pagination, checkout_coupon, checkout_customer, checkout_payment, checkout_shipping, checkout_submit, checkout_summary, contact_info, divider, frame, group, legal_content, logo, menu, menu_item, mobile_nav, not_found_state, product_attributes, product_breadcrumbs, product_description, product_discount, product_gallery, product_image, product_old_price, product_price, product_quantity, product_stock, product_title, product_variants, related_products, search, section, shape, social_link, spacer, wishlist, wishlist_items`.
- منابع مجاز شبکه محصولات (`catalog_grid`، `related_products`): `data-r4-source="auto|newest|bestsellers|discounted|category|brand|collection"` و `data-r4-limit="1..24"`.
- آیکون‌های مجاز: `data-r4-icon="<RS-xxxx>"` (همچنین `data-icon` و `data-lucide`) از ۳۳۵ آیکون Premium V3. استفاده از SVG خام به‌جای کنترل‌های رابط کاربری ممنوع است.

### ۱۲ اتصال داده با نگاشت مستقیم تاییدشده به Composition Node
| شناسه اتصال | آمادگی | گره‌های بومی مجاز | نیازمند `data-product-slot` |
|---|---|---|---|
| `rastisi.data.cart` | `partial` | `add_to_cart, cart` | خیر |
| `rastisi.data.catalog.search` | `ready` | `search` | خیر |
| `rastisi.data.product.card` | `ready` | `add_to_cart, container, frame, group, product_discount, product_image, product_old_price, product_price, product_stock, product_title, product_variants, section, wishlist` | بله |
| `rastisi.data.product.discount` | `ready` | `product_discount` | بله |
| `rastisi.data.product.media` | `ready` | `product_image` | بله |
| `rastisi.data.product.old-price` | `ready` | `product_old_price` | بله |
| `rastisi.data.product.price` | `ready` | `product_price` | بله |
| `rastisi.data.product.stock` | `ready` | `product_stock` | بله |
| `rastisi.data.product.variants` | `ready` | `product_variants` | بله |
| `rastisi.data.store.branding` | `ready` | `logo` | خیر |
| `rastisi.data.store.identity` | `ready` | `account, logo` | خیر |
| `rastisi.data.wishlist` | `partial` | `wishlist` | بله |

- **اتصال‌های صرفاً سطح رجیستری/Runtime (فاقد نگاشت مستقیم به گره):** `rastisi.data.catalog.brands`, `rastisi.data.catalog.categories`, `rastisi.data.catalog.collections`, `rastisi.data.content-pages`, `rastisi.data.product.attributes.category-schema`, `rastisi.data.resource-source`, `rastisi.data.store.navigation`, `rastisi.data.store.settings-public`, `rastisi.data.store.social-links`. برای این موارد اتصال گره‌ای جعلی نسازید.
- **فرمت‌دهنده‌های امن:** `plain_text, toman_currency, fa_number, percent_fa, availability_label_fa, image_url, safe_url, safe_html`.

## ۵. قرارداد دقیق مقداری CSS و چیدمان واکنش‌گرا (`CSS-001`، `LAYOUT-001`)
- متغیرهای معنایی `:root`: `--primary`, `--secondary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`, `--success`, `--warning`, `--error` (کنتراست حداقل `4.5:1`).
- فونت‌های مجاز: `vazirmatn, vazirmatn_ui, system, tahoma, arial, georgia, serif, sans_serif, monospace`.
- ویژگی‌های CSS پشتیبانی‌شده (`55`): `align-items, aspect-ratio, background-color, background-image, border-bottom-color, border-bottom-left-radius, border-bottom-right-radius, border-bottom-style, border-bottom-width, border-color, border-radius, border-style, border-top-left-radius, border-top-right-radius, border-width, box-shadow, color, column-gap, column-span, direction, display, flex-wrap, font-family, font-size, font-weight, gap, grid-template-columns, height, justify-content, left, letter-spacing, line-height, margin, margin-bottom, margin-left, margin-right, margin-top, object-fit, opacity, order, overflow, padding, padding-bottom, padding-left, padding-right, padding-top, position, row-gap, row-span, text-align, text-decoration, top, white-space, width, z-index`.
- مدیاکوئری‌های واکنش‌گرا: `@media (max-width: 1024px) { ... } (tablet), @media (max-width: 640px) { ... } (mobile)` | عرض‌های آزمون بصری: `1440, 1200, 1024, 768, 390, 360px`.
- **ممنوعیت‌های حیاتی در سطح مقدار CSS:**
  - مقادیر `margin-left: auto`، `margin-right: auto` و `margin: 0 auto` **پشتیبانی نمی‌شوند** (فقط مقادیر عددی `px`/`rem` در بازه `-256px..256px` مجازند؛ برای وسط‌چین کردن از `display: flex; justify-content: center;` روی والد استفاده کنید).
  - انتخابگر عمومی `*` برای `margin`/`padding`/فونت **پشتیبانی نمی‌شود** (فقط `* { box-sizing: border-box; }` نادیده گرفته می‌شود؛ ریست را روی `body` یا کلاس‌ها بنویسید).
  - ویژگی‌های `border-top-*`، `border-left-*` و `border-right-*` **پشتیبانی نمی‌شوند** (فقط `border-*` چهارطرفه یا `border-bottom-*`).
  - ویژگی‌های `::before`/`::after`، `@keyframes`، `position: fixed/sticky`، `calc()/clamp()/min()/max()`، `@import`/`@font-face` خارجی و `subgrid` **پشتیبانی نمی‌شوند**.
  - ویژگی‌های کانتینری (`align-items`, `justify-content`, `gap`) را روی عناصر برگی `button` و `text` قرار ندهید.
  - سایه (`box-shadow`): فقط یک سایه بیرونی استاندارد (مانند `0 4px 20px rgba(28, 25, 23, 0.05)`) یا `none`.

## ۶. مانیفست دقیق فایل‌های رسانه محلی (`ASSET-001`)
| مسیر نسبی | فرمت | صفحه هدف | نسبت ابعاد | وضعیت | کاربرد |
|---|---|---|---|---|---|
| `assets/images/hero-main.webp` | `image/webp` | `index.html` | `16:9` | الزامی | تصویر شاخص بنر قهرمان برای فروشگاه آنلاین عمومی |
| `assets/images/promo-banner.webp` | `image/webp` | `index.html` | `21:9` | اختیاری | تصویر بنر تبلیغاتی میانی برای فروشگاه آنلاین عمومی |
| `assets/images/category-01.webp` | `image/webp` | `categories.html` | `4:3` | الزامی | تصویر کارت دسته‌بندی منتخب شماره 1 |
| `assets/images/category-02.webp` | `image/webp` | `categories.html` | `4:3` | الزامی | تصویر کارت دسته‌بندی منتخب شماره 2 |
| `assets/images/category-03.webp` | `image/webp` | `categories.html` | `4:3` | اختیاری | تصویر کارت دسته‌بندی منتخب شماره 3 |
| `assets/images/category-04.webp` | `image/webp` | `categories.html` | `4:3` | اختیاری | تصویر کارت دسته‌بندی منتخب شماره 4 |
| `assets/images/product-sample-01.jpg` | `image/jpeg` | `products.html` | `1:1` | الزامی | تصویر نمونه طراحی کارت محصول برای جایگاه 0 (در زمان اجرا با تصویر محصول واقعی فروشگاه جایگزین می‌شود) |
| `assets/images/product-sample-02.jpg` | `image/jpeg` | `products.html` | `1:1` | الزامی | تصویر نمونه طراحی کارت محصول برای جایگاه 1 (در زمان اجرا با تصویر محصول واقعی فروشگاه جایگزین می‌شود) |
| `assets/images/product-sample-03.jpg` | `image/jpeg` | `products.html` | `1:1` | اختیاری | تصویر نمونه طراحی کارت محصول برای جایگاه 2 (در زمان اجرا با تصویر محصول واقعی فروشگاه جایگزین می‌شود) |
| `assets/images/product-sample-04.jpg` | `image/jpeg` | `products.html` | `1:1` | اختیاری | تصویر نمونه طراحی کارت محصول برای جایگاه 3 (در زمان اجرا با تصویر محصول واقعی فروشگاه جایگزین می‌شود) |
| `assets/images/about-brand.jpg` | `image/jpeg` | `about.html` | `4:3` | اختیاری | تصویر معرفی برند در صفحه درباره ما |

## ۷. رجیستری الزامات هنجاری (شناسه‌های پایدار)
- **`CORE-001` [MUST]** (`fully_supported`): خروجی باید HTML/CSS معنایی و فایل‌های محلی باشد که به گره‌های بومی و قابل ویرایش R4 کامپایل شود؛ استفاده از iframe، اسکرین‌شات جایگزین یا موتور رندر موازی اکیداً ممنوع است.
- **`SCOPE-001` [MUST]** (`fully_supported`): قالب‌های Master Studio باید ۱۰۰٪ قابل حمل و بدون هرگونه شناسه خصوصی فروشگاه/مستأجر/محصول باشند؛ قالب‌های Customer Studio باید صرفاً در محدوده فروشگاه مجاز باقی بمانند.
- **`PAGE-001` [MUST]** (`fully_supported`): بسته باید دقیقاً شامل تمام صفحات الزامی فهرست صفحات فروشگاه (از جمله صفحه اصلی `/` در `index.html`) باشد و نباید صفحه الزامی را حذف یا صفحه ناخواسته اختراع کند.
- **`PAGE-002` [MUST NOT]** (`fully_supported`): هر مسیر کانونیکال باید دقیقاً یک فایل HTML داشته باشد؛ وجود نسخه‌های تکراری هم‌مسیر مانند `about.html` و `about/index.html` در آرشیو اکیداً ممنوع است.
- **`PAGE-003` [MUST NOT]** (`fully_supported`): صفحات عملیاتی پلتفرم (`/cart/`، `/checkout/`، `/account/login/`، `/account/`، `/account/wishlist/`، `/pages/<slug>/`، `/404/`) نباید با بک‌اند جاوااسکریپتی، سبد خرید جعلی یا فرم پرداخت مستقل جایگزین شوند.
- **`HEADER-001` [MUST]** (`fully_supported`): سربرگ مشترک فروشگاه باید درون یک تگ معنایی `<header>` (نگاشت به `shared_header`) قرار گیرد و در صفحات اصلی یکسان و هماهنگ باشد.
- **`FOOTER-001` [MUST]** (`fully_supported`): پاورقی مشترک باید درون یک تگ معنایی `<footer>` (نگاشت به `shared_footer`) قرار گیرد و نباید شماره تماس، نشانی، مجوز یا شبکه اجتماعی ساختگی تولید کند.
- **`NAV-001` [MUST]** (`fully_supported`): تمام لینک‌های ناوبری در `<nav>` باید صرفاً به صفحات موجود در بسته یا مسیرهای کانونیکال پلتفرم اشاره کنند؛ لینک مرده یا مسیر محلی ناموجود ممنوع است.
- **`ELEM-001` [MUST]** (`fully_supported`): هر ویژگی `data-r4-element` باید دقیقاً یکی از شناسه‌های ثبت‌شده در رجیستری زنده R4 باشد؛ اختراع نام عنصر ممنوع است. آیکون‌ها باید با `data-r4-icon` (یا `data-icon`/`data-lucide`) و کلید معتبر آیکون V3 نوشته شوند، نه SVG خام.
- **`BIND-001` [MUST]** (`supported_with_restrictions`): اتصال داده باید صرفاً از شناسه‌های معتبر `STABLE_DATA_BINDINGS_V02` روی نوع گره مجاز استفاده کند؛ برای ۹ شناسه فاقد نگاشت مستقیم به Composition Node نباید اتصال جعلی ساخت و Bindingهای `partial` (`cart`، `wishlist`) نباید کامل معرفی شوند.
- **`SLOT-001` [MUST]** (`fully_supported`): کارت‌های محصول قابل حمل باید دارای `data-product-slot="0..N"` یکتا و متوالی در کل بسته باشند و تمام عناصر محصول نیازمند جایگاه باید درون یک کانتینر Product Slot معتبر قرار گیرند.
- **`LAYOUT-001` [MUST]** (`fully_supported`): چیدمان‌ها باید از جریان‌های مجاز R4 (Flex Row/Column، Grid با ۱ تا ۱۲ ستون یا چیدمان آزاد) و مدیاکوئری‌های `@media (max-width: 1024px)` (تبلت) و `@media (max-width: 640px)` (موبایل) بدون سرریز افقی در عرض‌های 1440، 1200، 1024، 768، 390 و 360 پیکسل استفاده کنند.
- **`LAYOUT-002` [MUST]** (`fully_supported`): تودرتویی کانتینرهای HTML باید حداکثر ۶ سطح بماند، زیرا هر کانتینر تودرتو دو سطح بومی R4 (کانتینر + سلول) ایجاد می‌کند و عمق ۷ باعث نقض سقف قطعی عمق بومی (`14`) می‌شود.
- **`CSS-001` [MUST]** (`supported_with_restrictions`): استایل‌ها باید در فایل مستقل `assets/style.css` قرار گیرند و دقیقاً از دستور زبان مقداری CSS موتور R4 پیروی کنند: ممنوعیت `margin-left/right: auto`، ممنوعیت انتخابگر `*` (جز `box-sizing`)، ممنوعیت `border-top/left/right-*`، ممنوعیت `calc()/clamp()`، ممنوعیت `position: fixed/sticky`، ممنوعیت `::before/::after` و `@keyframes` و عدم اعمال `align-items/justify-content/gap` روی دکمه یا متن برگی.
- **`ASSET-001` [MUST]** (`fully_supported`): تمام تصاویر ارجاع‌شده باید واقعاً با مسیر نسبی محلی (مانند `assets/images/...`) درون ZIP موجود باشند، فرمت معتبر (`PNG`، `JPEG`، `WebP`) با هدر باینری سالم داشته باشند و از لینک خارجی، مسیر مطلق یا `..` استفاده نکنند.
- **`ZIP-001` [MUST]** (`fully_supported`): آرشیو ZIP با کدگذاری UTF-8 باید `index.html` را در ریشه قرار دهد و تمام سقف‌های قطعی کامپایلر را رعایت کند: HTML ≤ `2097152` بایت، ZIP/بازشده ≤ `25165824` بایت، نسبت فشرده‌سازی ≤ `100x`، فایل‌ها ≤ `240`، صفحات ≤ `32`، گره منبع هر صفحه ≤ `220`، کل گره‌های منبع ≤ `2400`، گره‌های بومی R4 ≤ `1536`، عمق بومی ≤ `14`، حجم سند بومی ≤ `1048576` بایت.
- **`SEC-001` [MUST NOT]** (`fully_supported`): بسته نباید شامل جاوااسکریپت اجرایی (`<script>`، `.js`، `on*`، `javascript:`)، قاب‌ها و افزونه‌ها (`<iframe>`/`<object>`/`<embed>`)، سینتکس قالب جنگو (`{{ }}`/`{% %}`/`{# #}`)، کلیدهای محرمانه یا اسکریپت خارجی باشد.
- **`IMPORT-001` [MUST]** (`fully_supported`): هر بسته باید از مسیر Preflight Analyzer و HTML Importer واقعی راستی‌سی عبور کند؛ رسیدن به سقف تشخیص‌ها یا توقف کامپایل هرگز نباید `READY` گزارش شود.
- **`STUDIO-001` [MUST]** (`fully_supported`): سند بومی R4 کامپایل‌شده باید بدون خطا در Customer Studio باز شود و تمام متن‌ها، تیترها، تصاویر، لینک‌ها، بخش‌ها و عناصر تجاری آن مستقیماً قابل ویرایش باشند.
- **`TEST-001` [MUST]** (`fully_supported`): مدل هوش مصنوعی باید بسته ZIP کامل و قابل دانلود را به همراه `VALIDATION_REPORT.md`، هش SHA-256 و وضعیت‌های صادقانه (`PASS`, `FAIL`, `BLOCKED`, `UNVERIFIED`, `CORRECTION_REQUIRED`, `READY_WITH_WARNINGS`, `READY`) تحویل دهد؛ آزمون اجرا‌نشده هرگز نباید `PASS` اعلام شود.

## ۸. شکاف‌های شناخته‌شده قرارداد و محدودیت‌های وفاداری
- **`GAP-CSS-AUTO-MARGIN`** (`FIDELITY_LIMITATION`): مقادیر `margin-left: auto` و `margin-right: auto` در مبدل طول R4 پشتیبانی نمی‌شوند (فقط مقادیر عددی px/rem مجازند). ← *جایگزین پشتیبانی‌شده:* Center containers using parent display: flex; justify-content: center; or align-items: center;.
- **`GAP-CSS-BORDER-SIDES`** (`FIDELITY_LIMITATION`): ویژگی‌های `border-top-*`، `border-left-*` و `border-right-*` پشتیبانی نمی‌شوند؛ فقط `border-*` چهارطرفه و `border-bottom-*` نگاشت بومی دارند. ← *جایگزین پشتیبانی‌شده:* Use border-width/style/color or border-bottom-width/style/color, or a native divider element.
- **`GAP-BINDINGS-NON-NODE`** (`FIDELITY_LIMITATION`): ۹ شناسه از ۲۱ شناسه ثبت‌شده در `STABLE_DATA_BINDINGS_V02` نگاشت مستقیم به Composition Node ندارند و فقط در سطح Runtime/Page Role عمل می‌کنند. ← *جایگزین پشتیبانی‌شده:* Use the 12 verified Composition-node bindings or native repeating components (catalog_grid, related_products, blog_posts).
- **`GAP-BINDINGS-PARTIAL`** (`FIDELITY_LIMITATION`): اتصال‌های `rastisi.data.cart` و `rastisi.data.wishlist` وضعیت `partial` دارند و منطق اجرایی سبد/تسویه/علاقه‌مندی متعلق به Runtime پلتفرم است. ← *جایگزین پشتیبانی‌شده:* Use native add_to_cart, cart, and wishlist markers and link operational actions to /cart/, /checkout/, and /account/wishlist/.
- **`GAP-HTML-FORM-INPUTS`** (`FIDELITY_LIMITATION`): تگ‌های `<input>` (به‌جز `type=search`) و `<textarea>` به کانتینر نگاشت می‌شوند و هشدار `semantic_tag_mapped_to_container` می‌دهند. ← *جایگزین پشتیبانی‌شده:* Use data-r4-element="contact_info" for contact pages and data-r4-element="search" / input[type=search] for search.

## ۹. گزارش اعتبارسنجی پیش از خروجی و قوانین پذیرش (`SEC-001`، `IMPORT-001`، `STUDIO-001`، `TEST-001`)
- **وضعیت اعتبارسنجی:** `READY` | **نتیجه دسته‌ها:** `{"completeness": "PASS", "consistency": "PASS", "technical_compatibility": "PASS", "security": "PASS", "version_integrity": "PASS"}`
- موردی یافت نشد (تمام بررسی‌های پیش از خروجی موفق بودند).
- **ممنوعیت مطلق (`SEC-001`):** `<script>`، فایل‌های `.js`/`.mjs`/`.cjs`، رویدادهای `on*`، لینک‌های `javascript:`، `<iframe>`، `<object>`، `<embed>`، سینتکس قالب جنگو (`{{ }}`, `{% %}`, `{# #}`)، کلیدهای محرمانه و منطق پرداخت سفارشی.
- **وضعیت‌های مجاز گزارش:** `READY, READY_WITH_WARNINGS, CORRECTION_REQUIRED, BLOCKED, UNVERIFIED, PASS, FAIL`. هیچ آزمون اجرا‌نشده‌ای (Importer، Runtime یا Studio) را `PASS` اعلام نکنید؛ `UNVERIFIED` گزارش دهید.
- **تحویل الزامی:** بسته کامل و قابل دانلود `.zip` با کدگذاری UTF-8 + `VALIDATION_REPORT.md` + هش SHA-256.
