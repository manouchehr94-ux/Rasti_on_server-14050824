# راهنمای عملیاتی بسته انتشار قابل‌حمل و امضاشده راستی‌سی (Portable Verified Release Bundle — V3.1)

این راهنما مسیر روزمره، راه‌اندازی اولیه روی ویندوز و سرور، مدیریت کلیدهای اعتماد، سازگاری ارتقا (V18 به V19) و عیب‌یابی سیستم انتقال بسته انتشار راستی‌سی را بدون نیاز به دسترسی سرور Production به GitHub توضیح می‌دهد.

## ۱. مسیر روزمره انتشار (جریان یکپارچه ۱۰ مرحله‌ای)

در معماری جدید، **سرور Production هیچ اتصالی به GitHub و هیچ PAT روی سرور ندارد**. لپ‌تاپ مالک صرفاً نقش «حامل غیرقابل‌اعتماد» را دارد و اعتبار بسته در سرور به‌صورت کاملاً آفلاین با امضای نامتقارن **Ed25519** و لنگر اعتماد تحت مالکیت `root` بررسی می‌شود.

### گام ۱ — اجرای ابزار ویندوز روی لپ‌تاپ مالک
فایل زیر را روی ویندوز اجرا کنید و گزینه **`[1] همگام‌سازی کامل و خودکار آخرین انتشار (۱۰ مرحله‌ای)`** (یا دستور `rastisi_portable_sync.py sync`) را انتخاب کنید:
```text
C:\RastiSi\launcher\Start-RastiSi-Release.cmd
```
این جریان یکپارچه به‌صورت خودکار ۱۰ مرحله زیر را انجام می‌دهد:
1. بررسی پیش‌نیازها و خواندن پروفایل امن (`C:\RastiSi\config\profile.json`).
2. خواندن وضعیت فعلی سرور از مسیر `/ops/releases/portable/status/` (بدون دریافت هیچ secret).
3. خواندن آخرین `HEAD` شاخه `main` روی GitHub با احراز هویت مالک.
4. همگام‌سازی مخزن محلی و ایجاد اسنپ‌شات تمیز کد در `C:\RastiSi\source\main` (بدون ذخیره توکن در `.git/config` یا آرگومان خط فرمان).
5. استفاده مجدد از بسته محلی دارای امضای معتبر، منطبق با مخزن، source و main و منقضی‌نشده؛ در صورت نبود آن ایجاد اجرای جدید با request_id یکتا در Workflow رسمی `.github/workflows/release-candidate.yml` برای همان کامیت با `portable_mode=true`.
6. پایش اجرای `plan -> build -> ci -> finalize-portable-receipt` تا اتمام کامل هر ۱۲ job الزامی CI.
7. دانلود بسته امضاشده `portable-bundle-<sha>.zip` (شامل دقیقاً ۴ فایل: `release.tar.gz`، `final-receipt.json`، `final-receipt.sig` و `migration-report.json`).
8. راستی‌آزمایی محلی بسته پیش از ارسال.
9. آپلود تکه‌تکه و قابل ادامه (Resumable Chunked Upload) به قرنطینه سرور با توکن محدود آپلود و نهایی‌سازی (Finalize).
10. پایش وضعیت کار Worker تا ایجاد کاندید تأییدشده و نمایش لینک صفحه مرکز عملیات.

> **مسیر جایگزین دستی (وب):** در صورت نیاز می‌توانید همان فایل `portable-bundle-<sha>.zip` را مستقیم در صفحه **مرکز عملیات ← انتشارها** در کارت «بارگذاری مستقیم بسته انتشار قابل‌حمل» آپلود کنید.

### گام ۲ — بررسی، Stage، پشتیبان و فعال‌سازی در مرکز عملیات
1. پس از نهایی‌شدن آپلود، Worker سرور بسته را **کاملاً آفلاین** اعتبارسنجی کرده و در صورت تأیید امضا، ۱۲ job الزامی CI، `workflow_sha`، `artifact_id` و شناسه عددی مخزن (`1458492043`)، کاندید انتشار جدید با نشان «بسته قابل‌حمل تأییدشده» می‌سازد.
2. وارد صفحه جزئیات کاندید شوید و به ترتیب:
   - **Stage** (اجرای واقعی `rastisi_release.py stage --portable-bundle` با ثبت تغییرناپذیر `portable-bundle.zip` و `portable-receipt/` در نسخه مرحله‌بندی‌شده)
   - **پشتیبان پیش از انتشار** (Package B Backup + Restore Drill)
   - **تأیید مستقل مالک از طریق SSH** (امضای تک‌مصرفه Schema v2 مقید به `receipt_sha256`، `repository_id`، `ci_run_attempt` و `policy_epoch`)
   - **فعال‌سازی (Activate)** و بررسی سلامت پس از انتشار.

## ۲. راه‌اندازی اولیه روی ویندوز مالک (`C:\RastiSi\`)

راهنمای دقیق نصب: `tools/portable_release/README_FA.md`. Python 3.12+، Git، gh و OpenSSH لازم است. فایل‌های `portable_bundle.py` و `TOOLING_VERSION` را از همان کامیت بازبینی‌شده کنار لانچر قرار دهید. با گزینه 4 پروفایل را ایجاد کنید؛ کلیدهای دقیق `server_url`، `repo_slug`، `trusted_repo_id`، `default_branch` و `trust_dir` هستند. فقط فایل‌های عمومی اعتماد را از سرور با کانال احرازشده کپی کنید و ACL نوشتن را به مالک محدود کنید. توکن آپلود با getpass یا متغیر محیطی موقت دریافت می‌شود؛ Credential Manager اختصاصی پیاده نشده است. هیچ توکن یا کلید خصوصی در پروفایل نگهداری نشود.

## ۳. راه‌اندازی اولیه لنگر اعتماد روی سرور Production (توسط `root`)

> **پیش‌نیاز کمیسیونینگ مالک (BLOCKED تا انجام توسط مالک):** پیش از فعال‌سازی در Production، کلید امضای Ed25519 باید ساخته شود و کلید خصوصی در GitHub Environment (`release-receipt-signer`) ثبت گردد. ارائه‌دهنده `external_oidc_kms_ed25519` در این نسخه **پیاده‌سازی و آزمایش نشده است (NOT IMPLEMENTED / NOT TESTED)**.

### ۳.۱. ساخت کلید امضای CI (فقط یک‌بار توسط مالک در محیط امن)
```bash
ssh-keygen -t ed25519 -N "" -C "rastisi-ci-ed25519-2026-01" -f rastisi_ci_receipt_ed25519
```
- محتوای کلید خصوصی (`rastisi_ci_receipt_ed25519`) را در Secret محیط `release-receipt-signer` با نام دقیق **`RASTISI_CI_RECEIPT_SIGNING_KEY`** قرار دهید (سپس نسخه محلی کلید خصوصی را پاک کنید).
- متغیرهای محیطی GitHub را تنظیم کنید:
  - `RASTISI_CI_RECEIPT_KEY_ID` = `ci-ed25519-2026-01`
  - `RASTISI_PORTABLE_POLICY_EPOCH` = `1`
- کلید عمومی (`rastisi_ci_receipt_ed25519.pub`) را روی سرور در مسیر تحت مالکیت `root` قرار دهید.

### ۳.۲. پیکربندی `/etc/rastisi/portable-release-trust/` روی سرور
```bash
sudo install -d -o root -g root -m 0755 /etc/rastisi/portable-release-trust
sudo cp deploy/bootstrap/examples/portable-trust-policy.json.example /etc/rastisi/portable-release-trust/trust_policy.json
sudo chown root:root /etc/rastisi/portable-release-trust/trust_policy.json
sudo chmod 0644 /etc/rastisi/portable-release-trust/trust_policy.json
```
زمان‌های `trust_snapshot_issued_at` و `trust_snapshot_expires_at` نمونه را پیش از نصب به مقادیر UTC معتبر و تازه تغییر دهید؛ مقادیر نمونه برای استفاده زنده معتبر فرض نشوند.

فایل `ci_receipt_allowed_signers` را با مالکیت `root:root` و مجوز `0644` بسازید (توجه به قالب دقیق principal شامل `key_id`):
```text
rastisi-ci-release-signer:ci-ed25519-2026-01 namespaces="rastisi-ci-release-receipt-v1" ssh-ed25519 AAAA...کلید-عمومی...
```

### ۳.۳. قرارداد یکپارچه تنظیمات (`release_source` / `RASTISI_RELEASE_SOURCE`)
مقدار مجاز منبع انتشار در کل سیستم (وب، Worker، Gate و موتور انتشار) یکی از سه مقدار **`hybrid`** (هر دو مسیر)، **`github_live`** (فقط مستقیم) یا **`portable_bundle`** (فقط آفلاین) است:
- **فایل تنظیمات موتور انتشار (`/etc/rastisi/deploy.conf`):** کلید رسمی `release_source = hybrid` برای مسیر ترکیبی (نام جایگزین قدیمی `release_source_profile` فقط در صورت یکسان‌بودن مقدار پذیرفته می‌شود؛ هرگونه تعارض یا مقدار نامعتبر به‌صورت **fail-closed** خطا می‌دهد).
- **فایل محیطی سرویس‌های وب (`ops_center`) و Worker:**
  - `RASTISI_RELEASE_SOURCE=hybrid` (نام جایگزین `RASTISI_RELEASE_SOURCE_PROFILE` فقط در صورت تطابق مقدار پذیرفته می‌شود؛ تعارض یا مقدار نامعتبر به‌صورت fail-closed رد می‌شود و هرگز به `github_live` برنمی‌گردد)
  - `RASTISI_PORTABLE_TRUST_DIR=/etc/rastisi/portable-release-trust`
  - `RASTISI_PORTABLE_UPLOAD_TOKEN=<scoped-upload-token>`
  - مسیرهای پیش‌فرض نصب‌شده: `/var/lib/rastisi-ops/portable-quarantine` (مالک app، گروه app، 02770) و `/var/lib/rastisi-ops/portable-trusted` (مالک worker، گروه app، 02750). فایل ورودی 0640 و فایل تأییدشده 0440 است. از مسیر عمومی یا مجوز گسترده استفاده نکنید.
- در حالت `portable_bundle`، مسیر کامل Gate (`remote_client.py --portable-bundle -> local_gate_ssh.py -> rastisi_gate_local.py -> rastisi_gate.py -> rastisi_release.py`) بسته را به‌صورت تکه‌تکه و قابل ادامه (Resumable) به موتور انتشار تحویل می‌دهد و هرگونه تلاش برای Stage یا Activate نسخه legacy (`github_live`) روی هاست `portable_bundle` مسدود می‌شود.
- در hybrid اعتبارنامه محدود و worker-only مسیر مستقیم را حفظ کنید. فقط در portable_bundle-only پس از اطمینان از وضعیت درخواست‌های درحال اجرا، وابستگی GitHub سرور را حذف کنید.

## ۴. ارتقا به V20 و طرح Rollback

- V20 فقط پس از CI و بازبینی مستقل مجاز به استقرار است. ابتدا ابزار root-owned و برنامه سازگار را با سیاست فعلی نصب کنید؛ پس از تأیید نسخه‌ها و نبود عملیات در حال اجرا، هر دو مقدار `release_source` در deploy.conf و `RASTISI_RELEASE_SOURCE` در محیط وب/Worker را به `hybrid` تغییر دهید. نام مستعار متعارض پذیرفته نیست. این تنظیم یک‌باره است.
- لنگر اعتماد Ed25519 و شناسه عددی مخزن باید با مسیر مستقیم یکسان باشد. اعتبارنامه محدود GitHub برای مسیر مستقیم و کلید امضای CI برای Portable جدا باقی می‌مانند.
- در صفحه انتشار، روش مستقیم V18 و فرم مرورگری بسته معتبر همزمان ظاهر می‌شوند. فرم مرورگری با نشست سایت، RBAC و CSRF احراز هویت می‌شود و توکن دستی نمی‌خواهد. لانچر گزینه ۲ تنها main را می‌گیرد؛ گزینه ۱ انتقال خودکار با اعتبارنامه محدود موجود است؛ وضعیت خواندنی از سایت نیز در دسترس است.
- بسته Portable همیشه به Schema v2 و بازاعتبارسنجی مستقل نیاز دارد، حتی در hybrid. مسیر مستقیم از شواهد GitHub و مجوز قبلی استفاده می‌کند. Stage، Package B، Migration Guard، SSH مالک، فعال‌سازی و health مشترک‌اند.
- تغییر تنظیمات واقعی، نصب و بازگشت به نسخه قدیمی تنها با پنجره بازبینی و سیاست فعلی میزبان مجاز است. در rollback به V19 ابتدا سیاست تنظیمات را به مقدار معتبر آن نسخه برگردانید؛ در وضعیت active Portable از مسیر rollback معتبر استفاده کنید.

### تاریخچه ارتقا V18 به V19 (برای مرجع)

- نسخه ابزار انتشار به **`19-portable-verified-release-bundle`** ارتقا یافته است.
- Migration شماره `0007_portable_bundle_intake` کاملاً افزایشی (`ADDITIVE` با `rollback_safe=true`) است و هیچ جدول/ستون موجودی را تغییر نمی‌دهد.
- **مراحل ارتقای بدون ریسک (V18 -> V19):**
  1. ابتدا بدون تغییر `release_source` (در حالت `github_live`) ابزار V19 (`deploy/release/`) و کد جدید را مستقر و migration `0007` را اعمال کنید.
  2. روی سرور، لنگر اعتماد `/etc/rastisi/portable-release-trust/` را نصب و کلید عمومی CI را ثبت کنید و در GitHub Environment (`release-receipt-signer`) کلید خصوصی را بگذارید.
  3. پس از نصب و بازبینی لنگر اعتماد، ابتدا `release_source = portable_bundle` (در `deploy.conf`) و `RASTISI_RELEASE_SOURCE=portable_bundle` (در محیط وب و Worker) را هم‌زمان فعال و سرویس‌ها را reload کنید؛ سپس نخستین بسته امضاشده را از لپ‌تاپ بارگذاری کنید.
  4. چرخه کامل `Stage -> Package B Backup + Restore Drill -> SSH Owner Auth (Schema v2) -> Activate` را اجرا کنید.
- **طرح Rollback در صورت خطا:**
  - **بازگشت به نسخه قبلی فعال (از نسخه Portable به نسخه Legacy/V18):** مرکز عملیات (`build_rollback_owner_intent`) در حالت `portable_bundle` مجوز SSH با Schema v2 (مقید به `repository_id` و `release_source=portable_bundle`) تولید می‌کند و موتور انتشار بدون نیاز به بازگردانی دیتابیس به نسخه قبلی (حتی legacy) برمی‌گردد.
  - **بازگشت موقت به حالت `github_live`:** با تغییر هم‌زمان `release_source = github_live` در `deploy.conf` و `RASTISI_RELEASE_SOURCE=github_live` در محیط وب/Worker (و حذف هر کلید متعارض `*_profile`)، سیستم بدون آسیب به دیتابیس به مسیر قبلی برمی‌گردد.

## ۵. خصوصی‌سازی مخزن، تغییر نام مخزن و محدودیت پلن‌های GitHub

براساس مستندات رسمی GitHub Docs:
- **مخزن خصوصی + Environment (`release-receipt-signer`) و قانون شاخه (`Deployment branches and tags`):** روی مخازن خصوصی نیازمند حداقل **GitHub Pro** (حساب شخصی) یا **GitHub Team / Enterprise** (سازمانی) است و در **GitHub Free** پشتیبانی نمی‌شود.
- **قوانین `Required reviewers`، `Wait timers` و `Disallow admin bypass` روی مخزن خصوصی:** صرفاً در **GitHub Enterprise** در دسترس هستند.
- **تغییر نام مخزن (Rename):** چون سرور به **شناسه عددی تغییرناپذیر مخزن (`1458492043`)** مقید است، تغییر نام مخزن روی GitHub بدون هیچ تغییری در سرور کار می‌کند؛ لانچر نام فعلی را مستقیماً از شناسه عددی دریافت می‌کند.
- **جایگزینی کامل مخزن (شناسه عددی جدید):** تنها با به‌روزرسانی `trusted_repository_id` و افزایش `policy_epoch` در `/etc/rastisi/portable-release-trust/trust_policy.json` توسط `root` ممکن است.

## ۶. چرخش کلید و ابطال اضطراری (Rotation & Revocation)

1. **چرخش دوره‌ای کلید:** کلید عمومی جدید را با شناسه جدید (`rastisi-ci-release-signer:<new_key_id>`) به `ci_receipt_allowed_signers` و `allowed_key_ids` اضافه کنید، Secret و `RASTISI_CI_RECEIPT_KEY_ID` جدید را در GitHub ثبت کنید، پس از اولین انتشار موفق کلید قدیمی را حذف کرده و `policy_epoch` را یک واحد افزایش دهید.
2. **ابطال اضطراری کلید لو‌رفته:** شناسه کلید مشکوک را به `revoked_key_ids` اضافه و از `ci_receipt_allowed_signers` حذف کنید، با `ssh-keygen -k -f /etc/rastisi/portable-release-trust/revoked_keys.krl <old.pub>` به لیست ابطال اضافه کنید و `policy_epoch` را افزایش دهید.

## ۷. عیب‌یابی سریع

| خطا / وضعیت | علت | راه‌حل |
|---|---|---|
| قطع ارتباط یا خطای `502` حین آپلود | ناپایداری شبکه میانی | ابزار ویندوز را مجدداً اجرا کنید؛ آپلود از آخرین Chunk موفق ادامه می‌یابد (Resumable). |
| خطای `403` روی نشست آپلود | تلاش برای دسترسی به نشست متعلق به هویت (principal) دیگر یا نبود مجوز `can_approve_release` | با همان توکن یا همان حساب کاربری که نشست را ساخته ادامه دهید. |
| خطای `receipt expired` | گذشتن بیش از `max_receipt_age_hours` از زمان امضا | یک بسته جدید از `main` در GitHub Actions بسازید و منتقل کنید. |
| خطای `repository_id mismatch` | بسته از مخزن یا Fork غیرمجاز آمده است | مطمئن شوید Workflow روی مخزن اصلی با شناسه `1458492043` اجرا شده است. |
| خطای `invalid signature` یا `tampered` | فایل ZIP دستکاری شده یا کلید عمومی / `key_id` در سرور ثبت نشده است | بسته را مجدداً دانلود کنید و فایل `ci_receipt_allowed_signers` روی سرور را بررسی کنید. |
