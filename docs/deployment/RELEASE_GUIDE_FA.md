# راهنمای عملیاتی انتشار راستی‌سی (مرحله دوم)

مرجع فنی کامل: [RELEASE_PIPELINE.md](RELEASE_PIPELINE.md) | آرشیو راه‌اندازی اولیه: [OPS_CENTER_BOOTSTRAP.md](OPS_CENTER_BOOTSTRAP.md) | بکاپ و بازیابی: [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md)

نسخه ابزار انتشار هدف این بسته: `14-studio-smoke-host-isolation` (شامل تفکیک میزبان Smoke Test استودیو `studio_smoke_host` از میزبان عمومی `smoke_host`).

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

## ۴. سیاست تأیید تک‌مالک در GitHub و استثناهای موقت آسیب‌پذیری

- برای PRهایی که فایل‌های حساس سیاست CI/انتشار را تغییر می‌دهند، کنترل `CI Policy Source Review` منحصراً از کد مطمئن شاخه `main` اجرا می‌شود (هرگز کد PR را checkout یا اجرا نمی‌کند) و علاوه بر Review استاندارد، دستور تأیید صریح تک‌مالک متصل به SHA دقیق PR را می‌پذیرد:

```text
RASTISI-OWNER-CONFIRM-POLICY: <owner>/<repo>#<pr_number>@<head_sha_40>
```

- برای لغو تأیید روی همان SHA، مالک می‌تواند دستور زیر را ثبت یا کامنت تأیید را حذف کند:

```text
RASTISI-OWNER-REVOKE-POLICY: <owner>/<repo>#<pr_number>@<head_sha_40>
```

- **محدودیت ابطال خودکار و الزام ارزیابی مجدد پیش از Merge:** در این مخزن GitHub، رویداد `issue_comment` اجازه تریگر کردن GitHub Actions را ندارد و از `.github/workflows/ci-policy-source.yml` حذف شده است؛ همچنین برای پرهیز از افزودن مسیر اعتماد جدید، هیچ تریگر دستی اضافی (`workflow_dispatch`) اضافه نشده و این گردش‌کار صرفاً با `pull_request_target` روی شاخه `main` اجرا می‌شود. بنابراین **ویرایش یا حذف کامنت مالک یا ثبت دستور لغو، وضعیت `success` قبلی همان SHA را به‌صورت خودکار باطل نمی‌کند** (تنها Push جدید و تغییر `head_sha` وضعیت قبلی را خودکار بی‌اثر می‌کند). مالک باید پس از ثبت/لغو/ویرایش کامنت و **بلافاصله پیش از Merge**، آخرین اجرای `pull_request_target` مربوط به `CI Policy Source Review` همان PR را با روش اثبات‌شده Re-run بازاجرا کند:
  ```bash
  # بازاجرا پس از ثبت تأیید روی اجرای ناموفق قبلی:
  gh run rerun <RUN_ID> --failed
  # یا بازاجرا برای بازنویسی یک job قبلاً موفق پس از لغو، ویرایش یا حذف کامنت:
  gh run rerun <RUN_ID> --job <JOB_ID>
  ```
- **استثنای موقت ممیزی وابستگی (`CVE-2026-137940` روی `Pillow 13.0.0`):** تا زمان انتشار نسخه رسمی `Pillow 13.1.0` (برنامه‌ریزی‌شده برای `2027-01-02`)، استثنای موقت با تأیید صریح مالک فقط برای `pillow==13.0.0` و `CVE-2026-137940` با `reviewed_at: 2026-12-22`، انقضای `2027-01-09` و `auto_renew: false` در `tools/ci/audit_exceptions.json` ثبت شده است (زیرا `PIL.ImageMath` در کد و وابستگی‌های قفل Production استفاده نمی‌شود و تمام اعتبارسنجی‌های آپلود، فرمت `TIFF` را رد می‌کنند). به محض انتشار `Pillow 13.1.0`، ارتقای قفل وابستگی به `Pillow>=13.1.0` و حذف این استثنا از `tools/ci/audit_exceptions.json` الزامی است.

## ۵. مایگریشن‌ها، رولبک و بازیابی پس از شکست

- انتشار آنلاین فقط برای تغییرات بدون Migration یا Migrationهای افزایشی (`ADDITIVE`) با سازگاری N-1 مجاز است (مانند `ops_center.0005_repo_identity_and_candidate_binding`).
- رولبک فقط کد را به نسخه سالم قبلی برمی‌گرداند و دیتابیس را پاک یا reverse-migrate نمی‌کند.
- شکست در میانه Migration وضعیت را به حالت نیازمند بررسی می‌برد و جلوی انتشار یا رولبک خودکار بعدی را می‌گیرد تا ابتدا وضعیت دیتابیس و بکاپ بررسی شود.
- پس از فعال‌سازی، `rastisi_smoke.py` صفحات عمومی را با `smoke_host` (میزبان عمومی پلتفرم) بررسی می‌کند و افزونه `30-studio-v4.py` مسیر استودیو (`/admin-portal/storefront-builder/r4/v4/`) را منحصراً با `studio_smoke_host` (ساب‌دامنه ادمین یک فروشگاه معتبر، تعریف‌شده در `/etc/rastisi/deploy.conf` تحت مالکیت `root`) بررسی می‌نماید. نبود یا نامعتبر بودن `studio_smoke_host` (یا برابر بودن آن با `smoke_host`) برای نسخه‌های دارای Studio V4 در مرحله `preflight` (پیش از Migration و پیش از تعویض نسخه فعال) و پیش از Rollback به‌صورت fail-closed متوقف می‌شود.
- **مسیر رسمی بازیابی `INCIDENT`:** فایل `state/INCIDENT` هرگز نباید به‌صورت دستی حذف شود. پس از بررسی وضعیت Migrationهای پایگاه‌داده (`showmigrations`)، هم‌ترازی `current` و رفع علت ریشه‌ای، باید از دستور رسمی زیر با کاربر `rastisi-deploy` استفاده شود تا رویداد `incident-resolved` در `state/history.jsonl` ثبت گردد:
  ```bash
  sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py resolve --note "توضیح ممیزی حداقل ۱۰ کاراکتر درباره بررسی دیتابیس و رفع خطا"
  ```

## ۶. مسیر ارتقا به Tooling v14، تنظیم `studio_smoke_host` و بازیابی امن `INCIDENT`

- **نصب تراکنشی Tooling v14 (`14-studio-smoke-host-isolation`):** ابزار تراکنشی نصب Tooling در مخزن، `deploy/bootstrap/install_ops_tooling.py` است. ساخت Manifest و محاسبه هش آن باید **روی سیستم امین یا CI مستقل از سرور Production** انجام شود:

```bash
# گام ۱ — روی سیستم امین یا CI مستقل (خارج از سرور Production):
python3 deploy/bootstrap/install_ops_tooling.py --source . --make-manifest tooling-v14.sha256
sha256sum tooling-v14.sha256
# خروجی ۶۴ کاراکتری این دستور را به عنوان MANIFEST_SHA یادداشت کنید و فایل tooling-v14.sha256 را منتقل نمایید.

# گام ۲ — روی سرور Production (بررسی dry-run پیش از اعمال):
MANIFEST_SHA="<هش-مستقل-گام-۱>"
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py \
  --source /tmp/rastisi-tooling-src --manifest /tmp/tooling-v14.sha256 --expect-manifest-sha256 "$MANIFEST_SHA"

# گام ۳ — اعمال تراکنشی Tooling v14 (فقط پس از تأیید خروجی dry-run):
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py \
  --source /tmp/rastisi-tooling-src --manifest /tmp/tooling-v14.sha256 --expect-manifest-sha256 "$MANIFEST_SHA" --apply

# بررسی وضعیت یا بازگردانی تراکنشی Tooling در صورت بروز خطا:
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py --status
sudo python3 /tmp/rastisi-tooling-src/deploy/bootstrap/install_ops_tooling.py --rollback /var/lib/rastisi-bootstrap/<TRANSACTION_DIR>
```

- **حفظ شناسه پایدار مخزن مورد اعتماد (`RASTISI_TRUSTED_GITHUB_REPO_ID`):** مقدار `RASTISI_TRUSTED_GITHUB_REPO_ID=1458492043` باید در فایل محیطی root-owned سرور حفظ شود تا انطباق کاندیدهای انتشار با مخزن رسمی به‌صورت اجباری (fail-closed) بررسی گردد.
- **تنظیم root-owned میزبان استودیو در `/etc/rastisi/deploy.conf`:** کلید `studio_smoke_host` باید به ساب‌دامنه پنل مدیریت یک فروشگاه **واقعی، فعال و غیرسیستمی** (تحت پسوند ادمین پلتفرم، متمایز از `smoke_host`) اشاره کند و فایل `/etc/rastisi/deploy.conf` تحت مالکیت `root` باقی بماند. در مرحله `preflight` و پیش از Migration و تغییر Symlink، هم اعتبار واقعی مستاجر فروشگاه (`studio-host-check`) و هم سلامت مسیر استودیو روی نسخه فعال بررسی می‌شود.
- **ترتیب اجباری پیش از رفع رسمی `INCIDENT`:** دستور `resolve` **فقط** پس از اثبات سلامت نسخه فعال و سازگاری پایگاه‌داده اجرا می‌شود:
  1. بررسی وضعیت `current` و وضعیت Migrationهای پایگاه‌داده (`manage.py showmigrations`، از جمله تأیید سازگاری Migrationهای افزایشی اعمال‌شده مانند `ops_center.0005_repo_identity_and_candidate_binding` با نسخه فعال).
  2. بررسی پیکربندی با `rastisi_release.py check-config` و اجرای فقط‌خواندنی `rastisi_app_task.py studio-host-check` و `rastisi_app_task.py smoke` روی نسخه فعال (`current`) با میزبان عمومی `smoke_host` و میزبان فروشگاه `studio_smoke_host`.
  3. تنها پس از موفقیت کامل گام‌های ۱ و ۲، اجرای دستور رسمی `rastisi_release.py resolve --note "..."` (حذف دستی `state/INCIDENT` ممنوع است) و سپس انتشار کاندید جدید `main` از چرخه عادی با تأیید مالک.
