# روش انتشار و بکاپ RastiSi

این سند سیاست همکاری و توالی اپراتوری را خلاصه می‌کند؛ جایگزین قرارداد فنی، تنظیمات سرور یا Workflow نیست. ابتدا نسخه واقعی ابزار، وضعیت فعال و مستندات مربوط را بررسی کنید.

## مراجع فنی موجود
- [Resumable releases](deployment/RESUMABLE_RELEASE.md): انتقال قابل ادامه، backup mode، receipt و ابزار نصب‌شده.
- [Release pipeline](deployment/RELEASE_PIPELINE.md): migration guard، lock، incident و rollback؛ سند دارای زمینه تاریخی است.
- [Backup and recovery](deployment/BACKUP_AND_RECOVERY.md): بازیابی و محدودیت‌ها؛ زمینه تاریخی و mode مربوط را رعایت کنید.
- [LAPTOP_DEPLOYMENT_FA](deployment/LAPTOP_DEPLOYMENT_FA.md): راه‌اندازی.
- [CI](../.github/workflows/ci.yml)، [Release](../.github/workflows/release.yml)، [Rollback](../.github/workflows/rollback.yml): پیاده‌سازی قابل بررسی.

## مسیر استاندارد
1. نسخه آزمایشی دقیق را با SHA مشخص کنید. بازبینی مستقل، تست مرتبط و پذیرش مالک در صورت نیاز ثبت شود.
2. تمام CI الزامی برای PR موفق باشد؛ Merge مطابق سیاست مخزن. SHA نهایی main و اختلاف محتوا با نسخه پذیرفته‌شده بررسی شود.
3. برای تغییر نیازمند استقرار، Release استاندارد همان SHA را یک بار آغاز کنید. Plan و Build، تست‌های دقیق commit/artifact و وضعیت gateها بررسی شوند. Skipped را PASS معرفی نکنید.
4. بسته بکاپ مربوط به مبدأ و مقصد دقیق را از قبل آماده کنید. زمان اجرای بکاپ و بازیابی با اعتبار رسید و gate انتشار هماهنگ باشد؛ به‌خصوص در laptop mode. اگر سیاست Workflow یا ورودی restore_drill_ref نیازمند evidence پیش از dispatch است، همان سیاست را رعایت کنید.
5. پیش از تأیید production، pending deployment، SHA مقصد و هویت نسخه فعال مبدأ را بررسی کنید.
6. در laptop mode، بکاپ دیتابیس و media طبق ابزار مصوب، رسید امضاشده معتبر و بازیابی واقعی در محیط PostgreSQL ایزوله همراه با بررسی manifest انجام شود. رسید به تنهایی بازیابی را ثابت نمی‌کند. RESTORE_OK و evidence مربوط به همان بکاپ بررسی شوند.
7. مالک با یک تأیید آگاهانه در GitHub همان deployment را مجاز می‌کند. اگر عامل مجوز approval ندارد، لینک مستقیم و دستور کوتاه ارائه دهد. هیچ bypass یا خودتأییدی غیرمجاز.
8. Stage، بررسی checksum و تطابق tooling، Activate and Verify، Server status after و Confirm approved release is still active بررسی شوند.
9. SHA فعال، نتیجه سلامت و در صورت نیاز مشاهده واقعی مالک ثبت شوند. از restart، بکاپ یا انتشار مجدد غیرضروری خودداری کنید.

## ایمنی و سرعت
- تست‌های خودکار اجباری حفظ شوند؛ آزمون دستی نامرتبط تکرار نشود. اجرای دوم برای SHA یکسان بدون دلیل شروع نشود. بسته بکاپ هم‌زمان با CI آماده شود، اما تازگی و اعتبار evidence حفظ شود.
- از deploy lock و safety fence ابزار رسمی استفاده کنید؛ عملیات هم‌زمان ناسازگار ممنوع. ابزار نصب‌شده باید با نسخه مخزن تطابق داشته باشد.
- code-only یا migration افزایشی مجاز طبق guard؛ migration ناشناخته، مخرب، غیراتمیک یا تغییر migration منتشرشده نیازمند طرح maintenance جداگانه است.
- Rollback معمولی فقط کد است، نه بازیابی دیتابیس یا reverse migration. در incident یا in_progress، ابتدا schema، داده‌ها، فرآیندها و release state بررسی شوند. بدون حل علت به اجبار ادامه ندهید.
- در قطع ارتباط، run ID و artifact اصلی را نگه دارید؛ طبق راهنمای resumable از follow/status و retry مجاز همان اجرا استفاده کنید. اجرای جدید نیازمند بررسی دوباره مبدأ و مجوز مربوط است.
- بکاپ، کلید امضا، SSH private key، ENV و اطلاعات مشتریان خارج Git بمانند. بازیابی روی DB زنده ممنوع؛ ابتدا scratch و بررسی سازگاری و حفظ داده‌های جدید.
- RASTISERVICE و rasti.service خارج از محدوده. سرویس‌ها، دیتابیس و مسیرهای RastiSi پیش از عملیات دقیقاً شناسایی شوند. انتشار بدون قطعی تضمین‌شده فرض نشود.

## گزارش پایان انتشار
PR، HEAD پذیرفته‌شده، SHA نهایی، لینک run، وضعیت CI/Deploy و steps اصلی، evidence غیرمحرمانه بکاپ و بازیابی، SHA فعال، تأیید مالک، ریسک‌های باز و اقدام بعدی ثبت شوند. بین گزارش Codex، شواهد GitHub و نتیجه واقعی مشاهده‌شده تمایز قائل شوید. به‌روزرسانی مستندات به‌تنهایی نیاز به deploy ندارد.
