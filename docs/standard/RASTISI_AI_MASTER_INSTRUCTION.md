# دستورالعمل فنی ساخت قالب فروشگاهی راستی‌سی (خودکفا و منطبق با موتور بومی R4)
- **نسخه استاندارد:** `1.0.0`
- **شناسه سازگاری موتور:** `rastisi-r4-composition-v1/ai-manifest-v0.2`
- **امضای زنده قرارداد:** `31214cbfe9166e5d`
- **پروفایل خروجی:** `universal`
- مقصد این قالب **Master Studio (قالب عمومی قابل انتشار در گالری)** است؛ بنابراین قالب باید کاملاً قابل حمل (Portable) باشد و هیچ شناسه محصول یا داده خصوصی فروشگاه مرجع را هاردکد نکند.

## ۱. مشخصات طراحی مورد نیاز
- **نام قالب:** قالب فروشگاهی مدرن راستی‌سی
- **صنف / حوزه کسب‌وکار:** فروشگاه آنلاین عمومی
- **سبک طراحی:** مدرن، تمیز و حرفه‌ای
- **زبان و جهت:** `fa` / `RTL`
- **صفحات اصلی مورد نیاز برای طراحی:** /, /products, /product-detail, /categories, /about
- **سربرگ مشترک (Header):** لوگو، منوی اصلی دسته‌بندی‌ها، جستجو، حساب کاربری و سبد خرید
- **پاورقی مشترک (Footer):** معرفی برند، لینک‌های سریع، اطلاعات تماس، شبکه‌های اجتماعی و کپی‌رایت
- **ساختار ناوبری (Navigation):** خانه (/), محصولات (/products), دسته‌بندی‌ها (/collections), درباره ما (/about), تماس (/contact)
- **بخش‌های صفحه اصلی (Homepage):** بنر قهرمان (Hero)، نوار اعتماد، دسته‌بندی‌های منتخب، شبکه محصولات پرفروش (با جایگاه قابل حمل محصول)، بنر تبلیغاتی میانی، دیدگاه مشتریان
- **طراحی کارت محصول:** تصویر محصول، عنوان، قیمت، قیمت قبلی/تخفیف، دکمه افزودن به سبد خرید و علاقه‌مندی
- **طراحی صفحه جزئیات محصول:** مسیر راهنما، گالری محصول، عنوان، قیمت، انتخاب تنوع، تعداد، افزودن به سبد خرید، توضیحات، ویژگی‌ها و محصولات مرتبط
- **ترجیحات رنگ:** پالت متعادل با کنتراست حداقل 4.5:1 برای متن و دکمه‌ها
- **ترجیحات تایپوگرافی:** Vazirmatn برای فارسی با سلسله‌مراتب واضح تیتر و متن
- **الزامات رسانه و تصاویر:** تصاویر محلی PNG/JPEG/WebP با مسیر نسبی در assets/ و نسبت ابعاد واقعی
- **الزامات واکنش‌گرایی (Responsive):** چیدمان کامل در عرض‌های 1440، 1200، 1024، 768، 390 و 360 پیکسل بدون اسکرول افقی


## ۲. صفحات عملیاتی تأمین‌شده توسط پلتفرم (ساخت بک‌اند فروشگاهی ممنوع است)
پلتفرم راستی‌سی صفحات عملیاتی و حقوقی زیر را به‌صورت خودکار و امن با ارث‌بری از Global Design System تأمین می‌کند:
`cart (/cart/), checkout (/checkout/), payment (/checkout/), login (/account/login/), account (/account/), orders (/account/), wishlist (/account/wishlist/), legal_pages (/pages/<slug>/), not_found (/404/)`
**ممنوعیت صریح:** هیچ بک‌اند فروشگاهی جداگانه، سبد خرید جاوااسکریپتی، پرداخت سفارشی یا API خارجی نسازید. هدف تولید یک طراحی بصری حرفه‌ای است که به گره‌های بومی و قابل ویرایش R4 کامپایل شود (استفاده از `iframe` یا جایگزین تصویری/اسکرین‌شاتی ممنوع است).

## ۳. ساختار فایل‌ها و محدودیت‌های واقعی بسته HTML/ZIP
- خروجی را به صورت یک بسته `.zip` با کدگذاری `UTF-8` و فایل `index.html` در ریشه تحویل دهید (یا یک فایل `.html` تکی برای تک‌صفحه‌ای).
- استایل‌ها در `assets/style.css` و تصاویر محلی (`image/png`, `image/jpeg`, `image/webp`) در پوشه `assets/` با مسیر نسبی قرار گیرند.
- محدودیت‌های قطعی موتور و کامپایلر:
  - حجم HTML ≤ `2 MB` | حجم ZIP و فایل بازشده ≤ `24 MB`
  - تعداد فایل‌ها ≤ `240` | تعداد صفحات HTML ≤ `32`
  - گره‌های منبع هر صفحه ≤ `220` | کل بسته ≤ `2400` | عمق ≤ `14`
  - سقف سند بومی R4: حداکثر `1536` گره، عمق `14`، حجم `1024 KB`.

## ۴. قرارداد دقیق نشانگرهای HTML و اتصال داده واقعی (Data Bindings)
- بخش‌های مشترک: `<header>` به `shared_header` و `<footer>` به `shared_footer` نگاشت می‌شود.
- کارت محصول قابل حمل: `<article class="product-card" data-product-slot="0">` (برای هر کارت جدید شماره جایگاه را `0, 1, 2, ...` افزایش دهید).
- مقادیر معتبر `data-r4-element`: `account, account_addresses, account_orders, account_profile, add_to_cart, auth_form, blog_article_body, blog_posts, button, cart, cart_actions, cart_coupon, cart_empty_state, cart_items, cart_summary, catalog_filters, catalog_grid, catalog_pagination, checkout_coupon, checkout_customer, checkout_payment, checkout_shipping, checkout_submit, checkout_summary, contact_info, divider, frame, group, legal_content, logo, menu, menu_item, mobile_nav, not_found_state, product_attributes, product_breadcrumbs, product_description, product_discount, product_gallery, product_image, product_old_price, product_price, product_quantity, product_stock, product_title, product_variants, related_products, search, section, shape, social_link, spacer, wishlist, wishlist_items`.
- آیکون‌های مجاز: `data-r4-icon="RS-xxxx"` از میان ۳۳۵ آیکون استاندارد V3.
- درون گره‌های متصل به داده، مقدار نمونهٔ خوانا (Design-time sample) قرار دهید تا در پیش‌نمایش زیبا باشد و در زمان اجرا با داده واقعی فروشگاه جایگزین شود.

## ۵. قرارداد CSS و سیستم طراحی سراسری (Global Design System)
- متغیرهای معنایی در `:root`: `--primary`, `--secondary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`, `--success`, `--warning`, `--error` (کنتراست متن و دکمه حداقل `4.5:1`).
- فونت‌های مجاز: `vazirmatn, vazirmatn_ui, system, tahoma, arial, georgia, serif, sans_serif, monospace`.
- ویژگی‌های CSS پشتیبانی‌شده: `align-items, aspect-ratio, background-color, background-image, border-bottom-color, border-bottom-left-radius, border-bottom-right-radius, border-bottom-style, border-bottom-width, border-color, border-radius, border-style, border-top-left-radius, border-top-right-radius, border-width, box-shadow, color, column-gap, column-span, direction, display, flex-wrap, font-family, font-size, font-weight, gap, grid-template-columns, height, justify-content, left, letter-spacing, line-height, margin, margin-bottom, margin-left, margin-right, margin-top, object-fit, opacity, order, overflow, padding, padding-bottom, padding-left, padding-right, padding-top, position, row-gap, row-span, text-align, text-decoration, top, white-space, width, z-index`.
- مدیاکوئری‌های واکنش‌گرا: `@media (max-width: 1024px)` (تبلت) و `@media (max-width: 640px)` (موبایل).
- از ویژگی‌های پشتیبانی‌نشده پرهیز کنید: `::before`/`::after`، `@keyframes`، `position: fixed/sticky`، `calc()/clamp()` و `@import` خارجی.

## ۶. الزامات قطعی تحویل، قرارداد امنیتی و چک‌لیست پیش از تحویل
- **تحویل بسته کامل و قابل دانلود:** خروجی باید یک بسته کامل و قابل دانلود HTML/ZIP شامل تمام صفحات اصلی درخواستی و فایل‌های محلی باشد؛ **ارائه صرفاً تکه‌کد یا توضیحات متنی قابل قبول نیست**.
- **ویرایش‌پذیری مستقل عناصر:** تمام متن‌ها، قیمت‌ها، دکمه‌ها و عناصر تجاری باید به‌صورت HTML واقعی و گره‌های مستقل قابل ویرایش پیاده‌سازی شوند؛ **قرار دادن دکمه، متن رابط کاربری یا کنترل‌های تجاری درون فایل تصویر ممنوع است**.
- **تصاویر حرفه‌ای و مجاز:** از تصاویر حرفه‌ای با لایسنس معتبر و فرمت استاندارد (`PNG`, `JPEG`, `WebP`) در پوشه محلی `assets/` استفاده کنید.
- **ممنوعیت مطلق:** `<script>`، فایل `.js`، رویدادهای `on*`، لینک‌های `javascript:`، `<iframe>`، `<object>`، `<embed>`، سینتکس قالب جنگو (`{{ }}` و `{% %}`)، اطلاعات احراز هویت و منطق پرداخت.
- **اعتبارسنجی پیش از تحویل:**
  1. تمام تصاویر در `assets/` موجود و با مسیر نسبی باشند.
  2. هر صفحه حداکثر `220` گره منبع و عمق تودرتویی حداکثر `14` داشته باشد و کل سند بومی از `1536` گره فراتر نرود.
  3. لینک‌های ناوبری به صفحات موجود در بسته یا مسیرهای کانونیکال راستی‌سی (`/products`, `/collections`, `/cart/`, `/checkout/`, `/account/`) اشاره کنند.
  4. چیدمان در عرض‌های 1440، 1200، 1024، 768، 390 و 360 پیکسل بدون سرریز افقی و کاملاً خوانا باشد.
