# مستند معماری و راهنمای فنی سیستم یکپارچه رسانه‌های واکنش‌گرا در راستی‌سی (RastiSi Unified Responsive Media — RM-01 تا RM-10)

## ۱. منبع حقیقت واحد (Single Source of Truth — RM-01 / RM-02 / RM-03)

تمام مشخصات ابعاد، نسبت تصویر، سیاست نمایش (`cover` / `contain` / `natural`)، سیاست جایگزینی امن (`safe_contain`) و آستانه‌های اعتبارسنجی از یک منبع مشترک استخراج می‌شوند:

- `apps/storefront_builder/responsive_media.py`:
  - `ResponsiveMediaSpec` و `resolve_responsive_media_spec(...)` با پشتیبانی از `slot_index` و کش کردن متادیتای چیدمان در سطح درخواست (`layout_meta` روی `request._rm_layout_meta`) برای حذف کامل کوئری‌های تکراری دیتابیس (۰ کوئری اضافی پس از اولین راهنما در هر صفحه).
  - `resolve_responsive_pair(item)` برای تعیین حالت نمایش (`both` / `desktop_only` / `mobile_only` / `empty`) و URL/ابعاد دسکتاپ و موبایل.
  - `evaluate_image_compatibility(...)` هم‌تراز با `window.RastiSiImageGuide.verdict(...)` در `image_guide.js` (تطابق ۱۰۰٪ پایتون و جاوااسکریپت).
  - `audit_rollback_compatibility()` برای ممیزی غیرمخرب پیش از بازگشت نسخه (RM-06).
- `apps/storefront_builder/upload_frames.py`:
  - `HERO_VARIANT_SPECS`: منطبق بر تمام ۱۰ شناسهٔ واقعی `section_registry.HERO_STYLE_CHOICES` (`overlay`، `split`، `split_open`، `beauty_editorial`، `chocolate_carousel`، `atelier_triptych`، `luxury_showcase`، `poster_wide`، `clean_slider`، `duo_carousel`) با خواندن کلید واقعی `hero_style`، تنظیم `split_ratio` و نسبت‌های سفارشی `slider_ratio` / `slider_ratio_mobile`.
  - `BANNER_VARIANT_SPECS` و `MOSAIC5_SLOTS`: منطبق بر تمام ۱۲ چیدمان `MULTI_BANNER_KNOWN_LAYOUT_VARIANTS` به‌همراه سهم عرض واقعی هر جایگاه (`width_share`) و هندسه تفکیکی هر اسلات در `mosaic-5` و کادر مربعی `contain` در `panel-4`.
- `apps/core/templatetags/image_guide.py`:
  - تگ `image_guide` بدون `except Exception` خاموش، متصل به `request._rm_layout_meta` و `guide_slot_index`.

## ۲. نمایش واکنش‌گرا در ویترین و مرز شکست `680px / 681px` (RM-07)

- **فقط دسکتاپ (`desktop_only`)**: در دسکتاپ (`>= 681px`) به‌صورت `cover` تمام‌عرض و در موبایل (`<= 680px`) به‌صورت `contain` با حفظ نسبت ابعاد طبیعی نمایش داده می‌شود تا هیچ برش، حذف متن یا دکمهٔ خرید رخ ندهد.
- **فقط موبایل (`mobile_only`)**: در موبایل (`<= 680px`) تمام‌کادر و در دسکتاپ (`>= 681px`) به‌صورت `contain` امن نمایش داده می‌شود.
- **هر دو (`both`)**: از `<picture>` با `<source media="(max-width: 680px)">` استفاده می‌کند و در مرز `680px` تصویر موبایل و در `681px` تصویر دسکتاپ را بارگذاری می‌کند.

## ۳. ماشین حالت فرم‌های افزودن و ویرایش (RM-04 و RM-05)

- `apps/core/static/core/image_guide.js`:
  - در حالت **ویرایش (Edit)**، تصویر موجود هنگام بارگذاری صفحه و `htmx:afterSwap` ارزیابی می‌شود (بدون خطای کاذب فرمت فایل روی تصویر ذخیره‌شده) و هشدار جایگزین غیرمانع برای دستگاه مقابل نمایش داده می‌شود.
  - فعال کردن چک‌باکس `remove_desktop` یا `remove_mobile` هشدار و پیش‌نمایش کهنه را فوراً پاک می‌کند و برداشتن تیک آن وضعیت قبلی را بازمی‌گرداند.
  - انتخاب فایل نامعتبر (مانند SVG با پسوند PNG) با پیام قرمز مسدود می‌شود بدون آنکه تصویر معتبر فعلی یا وضعیت کارت مقابل تخریب شود.
- `apps/dashboard/views.py` (`hero_form` و `banner_form`):
  - هنگام جایگزینی با فایل آپلودی جدید، ارجاع قدیمی `desktop_asset_id` / `mobile_asset_id` پاک می‌شود تا تصویر قدیمی جای تصویر جدید را نگیرد.
  - در صورت بروز `ValidationError` یا `IntegrityError`، ارجاع فایل و `MediaAsset` قبلی بدون حذف مخرب `MediaAsset` مشترک بازگردانی می‌شود.

## ۴. گارد اتمیک و غیرمخرب بازگشت نسخه (RM-06)

در نسخهٔ پیش از یکپارچه‌سازی (`4c64df69`)، فیلد `desktop_image` روی `HeroSlide` و `PromotionalBanner` اجباری بود. پیش از هرگونه بازگشت کد، اجرای دستور زیر **الزامی** است:

```bash
python3 manage.py check_responsive_media_rollback
```

- اگر هیچ رکورد `mobile_only` وجود نداشته باشد: کد خروج `0` (بازگشت امن است).
- اگر حتی یک رکورد `mobile_only` وجود داشته باشد: کد خروج `2` (بازگشت به‌صورت اتمیک متوقف می‌شود و فهرست دقیق رکوردهای مسدودکننده بدون هیچ‌گونه حذف یا تغییر در دیتابیس گزارش می‌شود).
- اسکریپت `scripts/rollback_preflight_guard.ps1` در بستهٔ تحویل، این گارد را به‌صورت سخت‌گیرانه پیش از هر اقدام بازگشتی اجرا و اعمال می‌کند.
