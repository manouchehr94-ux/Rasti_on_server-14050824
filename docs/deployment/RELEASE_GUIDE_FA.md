# راهنمای عملیاتی انتشار راستی‌سی (مرحله دوم)

مرجع فنی کامل: [RELEASE_PIPELINE.md](RELEASE_PIPELINE.md) | آرشیو راه‌اندازی اولیه: [OPS_CENTER_BOOTSTRAP.md](OPS_CENTER_BOOTSTRAP.md) | بکاپ و بازیابی: [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md)

نسخه ابزار انتشار هدف این بسته: `13-stage2-release-hardening` (آماده روی شاخه بازبینی؛ **تا پیش از تأیید مالک و اجرای نصب تراکنشی روی سرور فعال نیست**).

---

## ۱. اصل کار سیستم انتشار

- سیستم انتشار کد نسخه فعال روی سرور (`state/active.json`) را با شاخه `main` مخزن معرفی‌شده GitHub مقایسه می‌کند.
- شاخه‌های کاری ایجنت‌ها تا پیش از تست و ادغام در `main` هرگز وارد Production نمی‌شوند.
- ادغام در `main` مجوز انتشار خودکار نیست؛ زمان انتشار را مالک تعیین می‌کند و فعال‌سازی با **تأیید SSH مالک** انجام می‌شود.
- انتشار فقط کد برنامه را به Commit انتخاب‌شده از `main` هم‌تراز می‌کند و هیچ‌گاه دیتابیس، اطلاعات مالی، فایل‌های کاربران (`media`)، Secretها یا تنظیمات Production را حذف یا بازنویسی نمی‌کند.

## ۲. انتشار عادی و انتشار تجمیعی (`A → B → C → D`)

1. پس از ادغام یک یا چند PR در `main`، گردش‌کار `Release candidate` یک Artifact امضاشده (`tar.gz` + `sha256` + `candidate.json`) می‌سازد.
2. برای انتشار تجمیعی چندین تغییر، نیازی به انتشار جداگانه هر Commit نیست؛ مرکز عملیات فاصله سرور تا `HEAD` شاخه `main` را نمایش می‌دهد و با **یک** Artifact و استفاده از wheelhouse/venv کش‌شده، همه تغییرات را یکجا منتشر می‌کند.
3. اگر نسخه مقصد با SHA فعال سرور برابر باشد:
   - در صورت سلامت فایل‌های کلیدی نسخه فعال (`manage.py` و فایل استودیو در صورت وجود)، انتشار بدون Restart و بدون خطا رد می‌شود (`no_op_same_sha`).
   - در صورت نقص یا خرابی فایل‌های نسخه فعال، عملیات متوقف می‌شود تا ترمیم با تأیید مالک انجام شود.
   - ارتقای خود ابزار انتشار از مسیر مستقل نصب Tooling انجام می‌شود، نه انتشار صوری برنامه.

## ۳. تغییر مخزن و پشتیبانی از مخزن Private

- مخزن متصل در صفحه تنظیمات اتوماسیون مرکز عملیات (`OpsAutomationConfig`) قابل تغییر است.
- **تغییر نام همان مخزن:** شناسه پایدار `ci_repo_id` حفظ می‌شود و کاندیدهای معتبر قبلی از بین نمی‌روند.
- **انتقال به مخزن جدید (شناسه عددی متفاوت):** تاریخچه Git بررسی می‌شود، تأیید صریح تغییر مخزن لازم است، کاندیدها و تأییدهای قبلی برای حسابرسی حفظ اما به عنوان منقضی (`is_superseded_by_repo_change`) علامت‌گذاری می‌شوند و زیر قفل پیش از فعال‌سازی اجازه اجرا ندارند.
- **مخزن Private:** فقط به یک توکن GitHub **صرفاً خواندنی** (`Contents: Read` و `Actions: Read` برای دانلود Artifact) نیاز است. هیچ توکن با مجوز نوشتن (`Actions: Write`) روی سرور نگهداری نمی‌شود.

## ۴. سیاست تأیید تک‌مالک در GitHub

برای PRهایی که فایل‌های حساس سیاست CI/انتشار را تغییر می‌دهند، کنترل `CI Policy Source Review` از کد مطمئن شاخه `main` اجرا می‌شود و علاوه بر Review استاندارد، تأیید صریح تک‌مالک متصل به SHA دقیق PR را می‌پذیرد:

```text
RASTISI-OWNER-CONFIRM-POLICY: <owner>/<repo>#<pr_number>@<head_sha_40>
```

هر Push جدید روی PR این تأیید را خودکار باطل می‌کند.

## ۵. مایگریشن‌ها، رولبک و بازیابی پس از شکست

- انتشار آنلاین فقط برای تغییرات بدون Migration یا Migrationهای افزایشی (`ADDITIVE`) با سازگاری N-1 مجاز است (مانند `ops_center.0005_repo_identity_and_candidate_binding`).
- رولبک فقط کد را به نسخه سالم قبلی برمی‌گرداند و دیتابیس را پاک یا reverse-migrate نمی‌کند.
- شکست در میانه Migration وضعیت را به حالت نیازمند بررسی می‌برد و جلوی انتشار یا رولبک خودکار بعدی را می‌گیرد تا ابتدا وضعیت دیتابیس و بکاپ بررسی شود.
- پس از فعال‌سازی، پلاگین‌های Smoke از جمله `30-studio-v4.py` سلامت فایل‌ها، هم‌ترازی نسخه فعال و پاسخ مسیرهای استودیو را بررسی می‌کنند.

## ۶. نصب کنترل‌شده و رولبک ابزار انتشار (Tooling v13)

ابزار واقعی و تراکنشی نصب Tooling در مخزن، `deploy/bootstrap/install_ops_tooling.py` است (نه اسکریپت مستقیم داخل `current`). پس از ادغام تأییدشده در `main` و دریافت سورس بررسی‌شده در مسیر موقت (مثلاً `/tmp/rastisi-tooling-src`):

```bash
# ۱. ساخت و بررسی هش Manifest روی سورس بازبینی‌شده:
python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py --make-manifest /tmp/tooling-v13.sha256 --source /tmp/rastisi-tooling-src
MANIFEST_SHA="$(sha256sum /tmp/tooling-v13.sha256 | awk '{print $1}')"

# ۲. پیش‌بررسی بدون تغییر (dry-run):
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py \
  --source /tmp/rastisi-tooling-src --manifest /tmp/tooling-v13.sha256 --expect-manifest-sha256 "$MANIFEST_SHA"

# ۳. اعمال تراکنشی (فقط پس از تأیید خروجی dry-run):
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py \
  --source /tmp/rastisi-tooling-src --manifest /tmp/tooling-v13.sha256 --expect-manifest-sha256 "$MANIFEST_SHA" --apply

# ۴. بازگردانی تراکنشی Tooling در صورت بروز خطا:
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py --status
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py --rollback /var/lib/rastisi-bootstrap/<TRANSACTION_DIR>
```
