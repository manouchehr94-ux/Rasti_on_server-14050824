# RastiSi Store Admin Dual Preview Infrastructure (Mission 01)

زیرساخت محلی و ایزوله برای اجرای هم‌زمان و مقایسه بصری/عملکردی پنل مدیریت فروشگاه بین شاخه مرجع (`main`) و شاخه توسعه (`ui/store-admin-redesign`) روی ویندوز، بدون تغییر در `main` و بدون دست‌زدن به ابزارهای قبلی (`Start-RastiSiPreview.ps1`، `local_preview.py`، `tools/windows-qa/`، `tools/qa/`).

## اجزای جدید (فقط در شاخه توسعه)

- `tools/rasti_preview/Invoke-StoreAdminPreview.ps1` — مدیر چرخه حیات (Start / Stop / Restart / Status / Capture / Reset / Sync / PrintVenv)
- `tools/rasti_preview/store_admin_preview.py` — رانر ایزوله Django برای اجرای هر Checkout دلخواه (`main` یا `development`) بدون آلودگی import
- `tools/rasti_preview/store_admin_seed.py` — Seed مصنوعی، قطعی و idempotent + تولید و مقایسه Manifest
- `tools/rasti_preview/store_admin_audit.py` — اسکرین‌شات خودکار دسکتاپ/موبایل و روشن/تاریک + بررسی خطای مرورگر، عدم تغییر داده و گزارش JSON/HTML
- `tools/rasti_preview/tests/test_store_admin_preview.py` — مجموعه تست‌های واحد و یکپارچه برای تمام الزامات A01–A07 و F01–F08

## پورت‌ها و دامنه‌ها

| نمونه | پورت | پنل مدیریت فروشگاه | ورود دستی مالک (Central Login) | پوشه وضعیت |
| :--- | :---: | :--- | :--- | :--- |
| `main` | `8101` | `http://main-admin.rastisi.localhost:8101/admin-portal/` | `http://rastisi.localhost:8101/login/` | `preview-main\` |
| `development` | `8102` | `http://dev-admin.rastisi.localhost:8102/admin-portal/` | `http://rastisi.localhost:8102/login/` | `preview-development\` |

## ورود دستی واقعی (F06)

در هر بار اجرای `-Action Start` یا `-Action Restart`:
- یک رمز عبور موقت و تصادفی تولید می‌شود (یا از `-OwnerPassword` ورودی استفاده می‌شود) و **فقط از طریق `stdin`** به فرآیند `store_admin_preview.py --mode set-owner-password` ارسال می‌گردد.
- رمز عبور هرگز در `CommandLine`، لاگ‌ها، `runtime.json` یا `pid.json` نوشته نمی‌شود و فقط در کنسول تعاملی نمایش داده می‌شود.
- برای ورود دستی، وارد `http://rastisi.localhost:8101/login/` (یا `8102`) یا مستقیم وارد آدرس `/admin-portal/` شوید (به‌صورت خودکار به صفحه ورود مرکزی هدایت و پس از ورود با ایمیل `preview-store-owner@example.invalid` و رمز موقت، از طریق handoff امضاشده به پنل مدیریت فروشگاه برمی‌گردید).

## ایزوله‌سازی شبکه خروجی و محدودیت‌های واقعی آن (F03)

- هیچ تغییری در Windows Firewall یا تنظیمات شبکه سیستم ایجاد **نمی‌شود**.
- در سطح تنظیمات Django: سرویس‌های واقعی SMS، ایمیل (`filebased`), پرداخت (Fake/Sandbox)، Web Push، DNS خارجی، Redis خارجی و Production غیرفعال هستند و محافظ `RASTISI_QA_SIMULATOR_DB_CONFIRM` رعایت می‌شود.
- در سطح فرآیند Python سرور پیش‌نمایش (`store_admin_preview.py`): محافظ `install_loopback_socket_guard()` فراخوانی‌های `socket.connect`، `connect_ex`، `sendto`، `sendmsg`، `create_connection`، `getaddrinfo`، `gethostbyname`، `gethostbyname_ex` و `gethostbyaddr` را برای هر مقصد غیر-loopback مسدود می‌کند.
- در سطح مرورگر Playwright (`store_admin_audit.py`): `context.route` با `urllib.parse.urlsplit` فقط scheme/host/port دقیق محلی را مجاز می‌داند و `service_workers="block"` فعال است.
- **محدودیت صادقانه:** محافظ سوکت در سطح ماژول `socket` پایتون عمل می‌کند؛ اگر یک اکستنشن C یا فرآیند فرزند بیرونی مستقیماً بدون عبور از ماژول `socket` پایتون ارتباط شبکه برقرار کند، این محافظ درون‌فرآیندی آن را رهگیری نمی‌کند. دفاع عمقی متکی بر ترکیب این محافظ + تنظیمات غیرفعال‌ساز Django + allowlist مرورگر است.

## انتخاب محیط مجازی Python و Playwright نسخه‌بندی‌شده (F07)

- اسکریپت `Invoke-StoreAdminPreview.ps1` فایل `requirements.txt` هر دو پوشه `MainDir` و `DevDir` و همچنین `tools/qa/requirements-management-browser.txt` (`playwright==1.62.0`) را همراه با نسخه `major.minor` پایتون بررسی می‌کند.
- اگر `requirements.txt` دو شاخه یکسان باشد، یک محیط مجازی مشترک (`tools\venv-shared-py312-<hash>\`) ساخته و مجدداً استفاده می‌شود.
- اگر وابستگی‌های دو شاخه متفاوت شوند، به‌صورت خودکار دو محیط مجازی جداگانه (`venv-main-...` و `venv-dev-...`) ایجاد می‌شود.
- برای دریافت مسیر دقیق Python محیط مجازی (بدون نیاز به `Select-Object -First 1`):

```powershell
powershell -ExecutionPolicy Bypass -File "C:\Users\hp\RastiSi-StoreAdmin-UI\development\tools\rasti_preview\Invoke-StoreAdminPreview.ps1" -Action PrintVenv
```

## دستورات اصلی PowerShell

```powershell
$Script = "C:\Users\hp\RastiSi-StoreAdmin-UI\development\tools\rasti_preview\Invoke-StoreAdminPreview.ps1"

# ۱) راه‌اندازی هم‌زمان main و development
powershell -ExecutionPolicy Bypass -File $Script -Action Start

# ۲) بررسی وضعیت، SHA واقعی و سلامت ایزوله‌سازی
powershell -ExecutionPolicy Bypass -File $Script -Action Status

# ۳) تصویربرداری دسکتاپ/موبایل و روشن/تاریک + گزارش JSON/HTML
powershell -ExecutionPolicy Bypass -File $Script -Action Capture

# ۴) توقف امن (بدون پاک شدن داده‌ها)
powershell -ExecutionPolicy Bypass -File $Script -Action Stop

# ۵) دریافت افزایشی تغییرات main (فقط پس از Stop و روی working tree تمیز)
powershell -ExecutionPolicy Bypass -File $Script -Action Sync

# ۶) بازنشانی صریح داده‌های مصنوعی (فقط با ConfirmReset و پس از Stop و با Marker معتبر)
powershell -ExecutionPolicy Bypass -File $Script -Action Reset -ConfirmReset -ResetTarget Both
```

## انعطاف نام و مسیر مخزن (F04)

هیچ مسیر یا نام مخزنی سخت‌کد نشده است؛ در صورت تغییر نام یا مسیر مخزن کافی است پارامترهای `-WorkspaceRoot` یا `-MainDir` / `-DevDir` / `-PreviewMainDir` / `-PreviewDevDir` را پاس دهید. تمام مسیرها از نظر عدم هم‌پوشانی، نبود Junction/ReparsePoint (در مسیر و والدها)، تطابق دقیق Git root و تطابق `origin` بین دو checkout اعتبارسنجی می‌شوند.
