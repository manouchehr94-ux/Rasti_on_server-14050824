# وضعیت جاری RastiSi — گزارش انتقال

آخرین بازبینی این گزارش: 2026-11-29. این گزارش وضعیت آخرین شواهد ثبت‌شده را نشان می‌دهد. پیش از اقدام وضعیت GitHub و Production را مجدداً در صورت نیاز بررسی کنید. جزئیات خصوصی فروشگاه‌ها، بکاپ‌ها و سرور عمداً در این سند عمومی درج نشده‌اند.

## آخرین نسخه تأییدشده
- PR [#29](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/29): responsive merchant product list and variant headers.
- HEAD پذیرفته‌شده: `55a1aa7a80db50631b685dc29f5ba6084d4d1866`.
- آخرین نسخه‌ای که فعال‌شدن آن در GitHub تأیید شده: `6c5c4b52e7d036ad14210e5c2c0f3da52a030169`.
- [CI](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46137849879): 8/8 موفق.
- [Release #10](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46141839065): موفق، Activate and Verify و Confirm approved release is still active موفق؛ مالک پذیرش بصری لپ‌تاپ را تأیید کرد. موفقیت Workflow شاهد فعال‌سازی است. شواهد خام بازیابی و پذیرش بصری روی Production جداگانه بررسی نشده‌اند.
- UI جدول، نام/SKU/دسته‌بندی، مدیریت تنوع، منوی بیشتر، موبایل و RTL اصلاح شد. آزمون Chromium اختیاری است؛ اجرای محلی گزارش‌شده با CI یکسان فرض نشود.
- نسخهٔ ابزار در مخزن `4-resumable-staging` است. در اجرای فوق، بررسی تطابق tooling میزبان موفق بود.

## بک‌پورت هات‌فیکس تصاویر کالا برای Production — ۲۰۲۶-۱۲-۰۷

- مبنای زندهٔ Production: `df0d550979b200f5d83e05917a4b7c68593835e9` (شاخهٔ `hotfix/product-media-production-backport`). منبع تأییدشدهٔ کد: [PR #45](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/45) (HEAD `1a69f2371fe53e73543fccf42fbfa2ce32dc2cc9`، [Issue #44](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/issues/44)). تغییرات نامرتبط `main`، للفی و موتور ویترین کاملاً خارج از این شاخه‌اند.
- مهاجرت `catalog.0047_productimage_upload_token` مستقیم به `catalog.0044_store_media_namespaces` وابسته است (افزایشی `ADDITIVE` و سازگار با N-1 و بازگشت خودکار). شاخهٔ همگام‌سازی آینده (`gemini/reconcile-product-media-hotfix-migration`) همین مهاجرت و ادغام گراف `catalog.0048_merge_product_media_hotfix` را برای ارتقای بدون تعارض به `main` آماده کرده است.
- شواهد آزمون محلی ایزوله: ۱۱۰۵ آزمون هدفمند Django (آپلود، اعتبارسنجی، چندفایلی، retry/dedup، گالری، کاور، جداسازی مستأجر و `catalog`)، ۲ آزمون مرورگری Chromium (`RASTISI_PRODUCT_MEDIA_BROWSER=1`)، آزمون رسمی `migration_upgrade_test.py` (267 -> 268 + N-1) و ماتریس کامل PostgreSQL 15 (تولید->هات‌فیکس، تولید->main->main همگام‌شده، تولید->هات‌فیکس->main همگام‌شده و نصب تازه) همگی موفق بودند.
- رویهٔ لغو ایمن کمپین رهاشدهٔ للفی (`20261203T044511Z-bc5ebc7d`) همراه با ۱۱ آزمون رگرسیون fail-closed روی شاخهٔ مجزای `gemini/lelefi-campaign-cancellation` پیاده‌سازی و آزموده شد.
- وضعیت: آمادهٔ Push به GitHub، اجرای CI الزامی، بازبینی مستقل ChatGPT، آزمون پیش‌نمایش ویندوز مالک، لغو تأییدشدهٔ کمپین للفی، بکاپ تازه و تأیید انتشار Production. هیچ ادغام یا عملیات Production انجام نشده است.

## کارهای تکمیل‌شده
- ورود XLSX نسخه 3.3: PR #24، اصلاحات PR #28 و Issue #27 بسته‌شده. پنج شیت RTL، دسته برگ، لیست‌های وابسته، SKU یکتا، کد گروه مشترک، قیمت تومان، تراکنش و re-import بدون تغییر. موجودی خالی برای ایجاد و update رفتار متفاوت دارد؛ قرارداد موجود حفظ شود.
- حذف رکوردهای قدیمی به‌عنوان یک اقدام مدیریتی تکمیل‌شده در گزارش انتقال ثبت شده است. وضع پوشهٔ باقی‌ماندهٔ رسانه به بررسی جداگانه نیاز دارد.
- صنف سفارشی شمع، هدیه و محصولات دست‌ساز طبق اعلام مالک ایجاد و مشاهده شد؛ تعداد دقیق رکوردها و بقای آن بعد از انتشار مستقلاً بررسی نشده‌اند. هنگام seed و deploy حفظ شود.

## وضعیت CI
- مرحلهٔ اول Documentation-only Fast CI با [PR #31](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/31) روی `main` در SHA `573a387e2a5b15808df3ccd1ab89f3c067c125d4` ادغام شد. [CI خودکار main](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234474811) هر ۱۰ Job، از جمله CI Policy Gate و Release Rehearsal، را با موفقیت گذراند.
- [آزمون واقعی مسیر مستندات](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234511546) در **۳۲ ثانیه** با Gate موفق و ۸ Job در وضعیت `SKIPPED` پایان یافت. [لینک خراب](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234538123) و [راز مصنوعی](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234606422) طبق انتظار Gate را ناموفق کردند. [تغییر ترکیبی Markdown و Python](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234677685) مسیر کامل را با Gate موفق طی کرد.
- کنترل مستقل `AGENTS.md` [پیش از تأیید مالک ناموفق بود](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234511493/job/141257469194) و [پس از تأیید همان HEAD موفق شد](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234511493/job/141258384940). PRهای آزمایشی #32 و #33 بدون ادغام بسته شدند.
- این شواهد مربوط به CI مخزن‌اند. انتشار Production انجام نشد. الزام‌آور کردن بررسی‌ها در GitHub و مرحلهٔ دوم UI در انتظار تصمیم و تأیید جداگانه‌اند.

## ادغام کتابخانهٔ آیکون Premium Soft Gradient V3

- شاخهٔ `codex/rastisi-premium-icons-v3` از main با SHA `a0d6425abe72a3b67ea80f45a22b4f77dbcdc45e` جدا شد. [گزارش ممیزی، نگاشت‌ها و پیش‌نمایش](qa/PREMIUM_ICON_V3.md) شواهد همین تغییر را ثبت می‌کند.
- ۳۳۵ SVG و تمام checksumهای بسته تأیید شدند. رجیستری مرکزی شناسه‌های اصلی، نام‌های سازگار و مقادیر ایموجی شناخته‌شده را هنگام رندر نگاشت می‌کند. دو مقدار نامشخص دادهٔ صنفی به بررسی جداگانه نیاز دارند.
- تغییر فاقد migration است. شمارهٔ Draft PR، SHA قابل بازبینی و نتیجهٔ CI در GitHub ثبت می‌شود. بازبینی مستقل ChatGPT و پذیرش مالک برای همان HEAD در انتظار است.

- پیگیری بازبینی مستقل [PR #37](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/37) در [ممیزی تکمیلی V3](qa/PREMIUM_ICON_V3_FOLLOWUP.md) ثبت شد. گزارش تطابق بایت‌ها و راه‌انداز ویندوز در همان گزارش آمده‌اند.

- بازیابی CI در Draft #37 شامل اصلاح جداسازی SVG در انتخاب صنف و قرارداد تصاویر فروشگاه، به‌روزرسانی انتظارهای آیکون و ثبت مجدد پیش‌نمایش‌های واقعی Vision است. نتایج قطعی CI برای HEAD نهایی در همان Draft ثبت می‌شوند.

## اولویت‌های باز
| اولویت | کار | وضعیت / اقدام بعدی |
| --- | --- | --- |
| فوری | سهمیه `catalog.import_rows_monthly` فروشگاه واقعی | بر اساس گزارش انتقال، نسخهٔ تازهٔ پلن حرفه‌ای منتشر شده است. تخصیص نسخه و entitlement مؤثر به بررسی نیاز دارد. ابتدا PlanVersion واقعی و is_unlimited و مسیر تغییر نسخه را بررسی کنید؛ بدون تغییر مالی یا دوره، reset سهمیه یا مهاجرت جمعی غیرمجاز. اگر راه‌حل پنل موجود است PR نسازید. |
| فوری | ورود فایل ۸۹ ردیفی محصولات | طبق گزارش انتقال، قالب «نام: مقدار» در ستون T اصلاح شده است. موفقیت ثبت به تأیید نیاز دارد. پس از رفع سهمیه، اعتبارسنجی، کدها، رنگ/سایز، واحد تومان، موجودی و عدم تکرار بررسی شوند. فایل واقعی خارج Git نگهداری شود. |
| بعدی | راه‌اندازی فروشگاه شمع | نصب صنف موجود و بررسی نتیجه؛ مجموعه‌های مناسبتی و قالب اختصاصی هنوز تکمیل نشده‌اند. |
| بعدی | Web Push | زیرساخت PR #25 منتشر شد. ثبت دستگاه Android Chrome در گزارش انتقال آمده است. دریافت سفارش با صفحهٔ خاموش هنوز شواهد مستقل ندارد. سیاست عمومی و فروشگاه هدف پیش از pilot بررسی شود؛ رضایت کاربر و tenant isolation الزامی. |
| بعدی | Heartbeat Worker | [Issue #26](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/issues/26). فقط پس از poll موفق واقعی، حتی صف خالی، با lock معتبر و rate limit؛ عدم ارسال success جعلی و عدم افشای URL مانیتورینگ. |
| بعدی | بازطراحی قالب فروشگاه و نام برند | در حال بررسی؛ تصمیم نهایی ثبت نشده. |

نقاط فنی مسئله جاری: `apps/portal/platform_admin_views.py` (plan_form، plan_version_publish، store_change_plan) و `apps/subscriptions/services/plan_change_service.py` (execute_platform_admin_plan_override). نسخه منتشرشده پلن immutable است و انتشار نسخه جدید لزوماً اشتراک موجود را منتقل نمی‌کند. اثر مسیر تغییر پلن روی مالی، بازه اشتراک و فاکتور قبل از ثبت بررسی شود.

## مستندات همکاری
- [PR #30](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/30) مرجع همکاری، توسعه و انتشار را با تنظیمات GitHub و راهنماهای فنی تطبیق می‌دهد. این به‌روزرسانی مستندات انتشار برنامه ندارد. وضعیت ادغام و CI از خود PR خوانده شود.

## نگهداری
در پایان هر کار مهم، تاریخ، PR، SHA، نتیجه CI، وضعیت Production، پذیرش مالک و مسائل باز را به‌روز کنید. ادعاهای بررسی‌نشده را مشخص کنید. PRهای باز قدیمی را خودکار Merge نکنید؛ اتوماسیون انتشار پایان‌یافته نباید انتشار دوباره ایجاد کند. برای روش ثابت، [AGENTS.md](../AGENTS.md)، [توسعه](DEVELOPMENT_WORKFLOW.md) و [انتشار](RELEASE_WORKFLOW.md) مرجع هستند.
