# راهنمای عملیاتی جامع و خودبسنده توسعه و انتشار راستی‌سی (مرحله دوم)

> **راهنمای جاری V17:** [UPDATE_RUNBOOK_FA.md](UPDATE_RUNBOOK_FA.md) را ابتدا بخوانید. جزئیات ۲۵ گام و بخش‌های تکمیلی این سند همچنان مرجع هستند؛ بخش‌های تاریخی V14 و قدیمی‌تر، محدودیت‌های مسیر آفلاین و دستورهای SSH قدیمی با راهنمای V17 و قرارداد [OFFLINE_REVIEW_RELEASE](OFFLINE_REVIEW_RELEASE.md) تطبیق داده شوند. برای issue-code از جداکننده `--` قبل از request ID استفاده کنید.

## استثنای عملیاتی دامنه‌ها در PR #51

پیش از ارتقا، راهنمای `docs/domains/OWNERSHIP_HISTORY.md` را اجرا کنید. در کل گذار 0029 تا 0035 نویسنده‌ها را متوقف نگه دارید. اگر ترتیب مالکیت، ارتباط داده‌ها یا اتمام عملیات خارجی مبهم است، ادامه ندهید. برای بازگشت برنامه، با نسخهٔ جدید و پس از توقف فرایندها `python manage.py domain_rollback_gate freeze` را اجرا و مسیریابی نسخهٔ قبلی را کنترل کنید. پایگاه داده روی نسخهٔ جدید باقی می‌ماند. پس از توقف نسخهٔ قبلی و تطبیق شواهد، با نسخهٔ جدید `python manage.py domain_rollback_gate resume` را اجرا کنید. فعال‌سازی مجدد به بررسی و تأیید تازه نیاز دارد. بازگشت خودکار شِمای دارای تاریخچه و ادغام چند توکن سبد خرید در یک فیلد مجاز نیست. کنترل انتشار و پشتیبان‌گیری همچنان الزامی است.

> **نقطه ورود رسمی سیستم انتشار:** [OPS_CENTER_BOOTSTRAP.md](OPS_CENTER_BOOTSTRAP.md) | **مرجع فنی خط لوله:** [RELEASE_PIPELINE.md](RELEASE_PIPELINE.md) | **پشتیبان و بازیابی:** [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md) | **سیاست CI:** [CHANGE_AWARE_CI.md](CHANGE_AWARE_CI.md) | **وضعیت پروژه:** [PROJECT_STATUS.md](../PROJECT_STATUS.md)

این سند راهنمای عملیاتی رسمی و خودبسنده **راستی‌سی (RastiSi)** است. هر مدیر فنی، برنامه‌نویس یا ایجنت هوش مصنوعی بدون هیچ شناخت قبلی از پروژه و بدون دسترسی به گفتگوهای گذشته باید بتواند صرفاً با خواندن این سند و کد مخزن، کل چرخه توسعه، تست، ادغام، ساخت نسخه انتشار، فعال‌سازی روی Production، پایش سلامت، تغییر مخزن، ارتقای ابزار انتشار، بازگشت (Rollback) و بازیابی بحران را به‌صورت امن و دقیق اجرا کند.

> **مرجع سابقه تأییدشده (نمونه تاریخی — نه پارامتر ثابت برای انتشارهای آینده):**
> - **مخزن فعال:** `manouchehr94-ux/Rasti_on_server-14050824` (شناسه پایدار GitHub: `1458492043`)
> - **آخرین SHA تأییدشده `main` و Production:** `c4073b7319507833c7a6c32f46ffce2d13d6f235`
> - **نسخه فعال ابزار انتشار (Tooling):** `14-studio-smoke-host-isolation`
> - **شناسه نسخه فعال سرور:** `20261222T095550Z-c4073b731950` (نسخه قبلی: `20261221T090517Z-8bebd7c4ed8b`)
> - **PRهای تکمیل مرحله دوم:** PR #69 (تکمیل سیستم انتشار مرحله دوم) و PR #70 (اصلاح Studio Smoke و تکمیل کنترل‌های CI)
> - **Release Candidate موفق:** Run `51018140834` (نتیجه CI: `22/22 successful`) | **پشتیبان تأییدشده:** `20261222T095613Z-0fb8a734a59b`
> - **زمان انتشار واقعی:** `2026-12-22` ساعت `10:00:23 UTC` (`busy: false`، `in_progress: null`، `incident: null`، `rollback_safe_to_previous: true`، هر سه سرویس اصلی `active`).
> - **تذکر مهم:** تمام دستورالعمل‌های زیر با متغیرهای پویا (`$sourceSha`، `$targetSha`، `$githubRepo`) نوشته شده‌اند تا برای تمام انتشارهای آینده معتبر باشند. هیچ‌گاه SHA تاریخی بالا را به عنوان مقصد انتشار آینده وارد نکنید.

---

## بخش A — معرفی پروژه و معماری انتشار

### مفاهیم پایه
- **GitHub:** بستر میزبانی کد منبع، تاریخچه تغییرات (Git)، بررسی خودکار کیفیت (GitHub Actions / CI) و تولید بسته‌های انتشار (Artifacts). GitHub در راستی‌سی **مرجع رسمی کد** است، اما دسترسی مستقیم و خودکار برای تغییر سرور Production ندارد.
- **Repository (مخزن):** کل کد برنامه، تست‌ها، اسکریپت‌های ابزار انتشار و مستندات پروژه که یک نام نمایشی (`owner/repo`) و یک **شناسه عددی پایدار و تغییرناپذیر** (`repository_id`، برای مخزن فعلی `1458492043`) در GitHub دارد.
- **Branch (شاخه):** مسیر کاری جداگانه برای توسعه. شاخه `main` شاخه رسمی و محافظت‌شده پروژه است. هر تغییر جدید باید روی شاخه مستقل (مانند `codex/...` یا `gemini/...`) انجام شود.
- **Commit و SHA:** هر ثبت تغییر در Git یک شناسه ۴۰ کاراکتری هگزادسیمال یکتا به نام **SHA** (مانند `c4073b7319507833c7a6c32f46ffce2d13d6f235`) دارد. در راستی‌سی، مبنای تشخیص دقیق نسخه `main` و نسخه Production همیشه SHA کامل ۴۰ کاراکتری است، نه حدس یا نام شاخه.
- **Pull Request (PR) و Merge:** درخواست بررسی و ادغام یک شاخه کاری در `main`. ادغام (Merge) تنها پس از بازبینی و سبز شدن کنترل‌های CI مجاز است.
- **CI (یکپارچه‌سازی پیوسته):** مجموعه تست‌ها و ممیزی‌های خودکار در `.github/workflows/ci.yml` (تست‌های برنامه، پایگاه‌داده، Migration، مرورگر، امنیت، ممیزی وابستگی‌ها و تمرین انتشار).
- **تفاوت `main` با Production:** شاخه `main` جدیدترین کد تأییدشده در GitHub است؛ اما سرور **Production** همچنان روی آخرین نسخه‌ای می‌ماند که با مجوز مالک فعال شده است (`state/active.json`). **Merge شدن یک PR در `main` هرگز به معنی انتشار روی سرور نیست.** هیچ انتشار خودکاری پس از Merge وجود ندارد.
- **تفاوت کد برنامه با Tooling انتشار:**
  - **کد برنامه:** فایل‌های Django در `/srv/rastisi/releases/<release_id>/app` که در هر انتشار روزمره جایگزین می‌شوند.
  - **Tooling انتشار:** اسکریپت‌های اجرایی و امنیتی تحت مالکیت `root` در `/usr/local/lib/rastisi/` و `/usr/local/lib/rastisi-backup/` (نسخه فعلی: `14-studio-smoke-host-isolation`). بسته‌های انتشار روزمره برنامه هرگز `deploy/` را شامل نمی‌شوند و Tooling را تغییر نمی‌دهند؛ ارتقای Tooling یک عملیات مستقل و تراکنشی است (بخش K).
- **مفاهیم چرخه انتشار:**
  - **Release Candidate (کاندید انتشار):** اجرای دستی گردش‌کار `.github/workflows/release-candidate.yml` روی `main` برای یک جفت دقیق `(from_sha, sha)`. این گردش‌کار یک بسته دارای هش SHA-256 (`release-<sha>`) همراه با شواهد معتبر GitHub (`candidate-<sha>`) می‌سازد، Migration Guard و کل CI را روی همان بسته اجرا می‌کند و هرگز روی سرور تغییری نمی‌دهد.
  - **Artifact و قرارداد واقعی `candidate.json`:** دو فایل خروجی GitHub Actions شامل بسته کد + wheelhouse قفل‌شده (`release-<sha>`) و رکورد JSON (`candidate-<sha>` حاوی `candidate.json`).
    - **تولیدکننده (`.github/workflows/release-candidate.yml`):** برای سازگاری انتقال v12→v13+ همچنان `"schema": 1` را به همراه فیلدهای افزودنی `repository_id`، `changed_paths` (حداکثر ۵۰۰ مسیر)، `changed_paths_truncated` و `diff_ok` تولید می‌کند.
    - **خواننده (`apps/ops_center/services/ci_integration.py`):** هر دو نسخه `schema: 1` (با الزام تطابق دقیق نام مخزن و اعتبارسنجی `repository_id` در صورت وجود) و `schema: 2` (با الزام قطعی `repository_id` عددی منطبق با مخزن Run) را می‌پذیرد و هر نسخه دیگر را رد می‌کند.
    - **تمایز دقیق امنیتی:** خود Artifactهای GitHub **امضای رمزنگاری‌شده ندارند**، بلکه دارای هش SHA-256 و شواهد معتبر از GitHub API هستند؛ آنچه **امضای رمزنگاری‌شده واقعی (`Ed25519 SSHSIG` یا `WebAuthn`)** دارد، **مجوز یک‌بارمصرف فعال‌سازی یا بازگشت مالک** است که توسط `rastisi-owner-signer.service` صادر می‌شود.
  - **Stage (مرحله‌بندی):** دانلود بسته توسط سرور Production، راستی‌آزمایی SHA-256، استخراج در پوشه جدید و مستقل `/srv/rastisi/releases/<release_id>/` و نصب آفلاین وابستگی‌ها در محیط مجازی (`venv`) بدون تغییر سرویس زنده.
  - **Activate (فعال‌سازی):** اجرای کنترل‌های پیش‌نیاز (`preflight`)، بررسی میزبان استودیو (`studio-host-check`)، اجرای Migrationهای مجاز (`NONE` یا `ADDITIVE`)، انتشار فایل‌های Static، تغییر اتمیک Symlink `/srv/rastisi/current`، ریستارت سرویس برنامه و اجرای Smoke Test.
  - **Rollback (بازگشت):** برگرداندن Symlink `/srv/rastisi/current` به نسخه سالم قبلی و ریستارت سرویس برنامه. دو نوع بازگشت وجود دارد: **(۱) بازگشت خودکار حفاظتی موتور** هنگام شکست تعویض یا Smoke در انتشار آنلاین `NONE`/`ADDITIVE` (در شرایط `rollback_safe`)؛ و **(۲) بازگشت دستی کنترل‌شده با مجوز مستقل مالک** از صفحه `/ops/releases/history/`. **Rollback صرفاً بازگشت کد است** و هیچ‌گاه دیتابیس را پاک یا reverse-migrate نمی‌کند.

### نقش‌ها و مسئولیت‌ها
| نقش | مسئولیت مجاز | محدودیت قطعی |
| --- | --- | --- |
| **مالک (Owner)** | تعیین نیاز و اولویت، تأیید PR حساس، تأیید انتشار و بازگشت با کد یکبارمصرف SSH (یا WebAuthn)، تأیید تغییر مخزن، ارتقای Tooling و تصمیم در بحران `INCIDENT` | بدون مجوز مالک هیچ انتشاری فعال نمی‌شود |
| **مدیر فنی / اپراتور** | بررسی سلامت، اجرای `release-candidate.yml`، همگام‌سازی و مرحله‌بندی کاندید در پنل، پایش پشتیبان و لاگ‌ها | بدون تأیید مستقل مالک امکان فعال‌سازی انتشار یا بازگشت ندارد |
| **توسعه‌دهنده / ایجنت کدنویس** | دریافت `main`، ساخت شاخه مستقل، پیاده‌سازی، نوشتن تست، ایجاد Draft PR و رفع ایرادهای بازبینی | هیچ دسترسی به سرور Production، تغییر مستقیم `main`، دورزدن CI یا انتشار ندارد |
| **بازبین مستقل** | بررسی کد، پچ، تست‌ها و شواهد واقعی CI پیش از ادغام | گزارش عامل دیگر را بدون شواهد واقعی تأیید نمی‌کند |

### نمودار مسیر کامل توسعه تا انتشار

```text
[توسعه‌دهنده / ایجنت]
  │  1. شاخه مستقل از main + کدنویسی + تست محلی
  ▼
[Pull Request در GitHub]
  │  2. اجرای خودکار CI + (در صورت تغییر فایل سیاست CI/انتشار: تأیید دقیق HEAD مالک)
  ▼
[ادغام کنترل‌شده در main]  ◄── هنوز هیچ تغییری روی سرور Production انجام نشده است
  │  3. اجرای دستی workflow: release-candidate.yml (from_sha = Production, sha = main)
  ▼
[Release Candidate: Plan -> Build Artifact -> Full CI]
  │  4. تولید release-<sha> + candidate-<sha> (schema: 1 + فیلدهای افزودنی repository_id/diff + SHA256)
  ▼
[پنل مرکز عملیات: https://platformadmins.rastisi.ir/ops/releases/]
  │  5. کشف خودکار کاندیدهای آماده -> بررسی ۸ گیت امنیتی (۷ گیت پیش‌نیاز + گیت مستقل owner_approval)
  │  6. مرحله‌بندی بسته (Stage) + پشتیبان تازه و تست بازیابی ایزوله (در صورت نیاز)
  │  7. شروع تأیید مالک از طریق سرور (SSH) -> دریافت کد ۸ رقمی با root روی سرور
  ▼
[فعال‌سازی اتمیک روی سرور توسط rastisi-ops-worker -> rastisi-deploy]
  │  8. Preflight (شامل studio-host-check) -> Migrate (فقط NONE/ADDITIVE) -> Static -> تعویض current
  │  9. Restart سرویس rastisi-rc-20261111.service -> Smoke Test (عمومی + استودیو)
  ├── [موفق]  ──► ثبت در state/active.json و history.jsonl (پایان انتشار)
  └── [ناموفق] ──► در خطای قبل از Migration یا Smoke پس از ADDITIVE: بازگشت خودکار کد
                   در خطای میانه Migration یا شکست Rollback: ثبت state/INCIDENT (توقف fail-closed)
```

---

## بخش B — پیش‌نیازها و محیط‌های اجرایی

### دسترسی‌های لازم برای مدیر جدید
1. **حساب GitHub** با دسترسی مشاهده/اجرای Actions روی مخزن `manouchehr94-ux/Rasti_on_server-14050824` (و برای ادغام یا تأیید سیاست CI، دسترسی مالک).
2. **دسترسی SSH به سرور Production** با کلید SSH مجاز و مجوز `sudo` به کاربر `root` (فقط برای صدور کد تأیید مالک `rastisi-ops issue-code`، بررسی وضعیت سرویس‌ها یا ارتقای Tooling).
3. **حساب کاربری مجاز در پنل مدیریت پلتفرم** (`https://platformadmins.rastisi.ir/ops/`) با مجوزهای مرکز عملیات (`OpsOperatorPermission`).

### تفکیک محیط‌های اجرا و کاربران مجاز
| محیط اجرا | کاربرد دقیق | نکته مهم |
| --- | --- | --- |
| **Windows PowerShell** | کار روزمره روی لپ‌تاپ: بررسی `git`، اجرای `gh` برای ساخت Release Candidate، بررسی PR و محاسبه `Get-FileHash` | متغیرها با `$var` و دستورات GitHub CLI مستقیماً در PowerShell اجرا می‌شوند؛ دستورات Bash را در PowerShell کپی نکنید |
| **WSL (Ubuntu روی ویندوز)** | فقط زمانی که بخواهید اسکریپت‌های Linux-only (مانند ساخت Manifest ابزار انتشار یا تست‌های ایزوله لینوکسی) را روی لپ‌تاپ اجرا کنید | برای انتشار روزمره نیازی به WSL نیست |
| **SSH روی سرور Production** | پایش فقط‌خواندنی وضعیت سرور، صدور کد یکبارمصرف مالک (`root`)، بازیابی رسمی `INCIDENT` (`rastisi-deploy`) و ارتقای مستقل Tooling (`root`) | هرگز فایل‌های کد برنامه را مستقیماً از طریق SSH روی سرور ویرایش نکنید |
| **پنل مرکز عملیات (مرورگر)** | `https://platformadmins.rastisi.ir/ops/` — کشف کاندید، بررسی ۸ گیت (۷ پیش‌نیاز + تأیید مالک)، Stage، پشتیبان، ثبت کد تأیید مالک، فعال‌سازی و Rollback | تنها رابط رسمی عملیات روزمره انتشار و پشتیبان‌گیری |

### تفکیک کاربران سیستم‌عامل روی سرور Production
- **`root`:** فقط برای صدور کد تأیید مالک (`rastisi-ops`), خواندن/ویرایش فایل‌های پیکربندی root-owned (`/etc/rastisi/deploy.conf`، `/etc/rastisi/ops-center.env`)، نصب تراکنشی Tooling (`install_ops_tooling.py`) و مدیریت واحدهای `systemd`.
- **`rastisi-deploy`:** مالک پوشه `/srv/rastisi/` و مجری موتور انتشار (`rastisi_release.py`، `resolve`، `check-config`، `status`). هرگز دسترسی به کلیدها و رمزهای برنامه ندارد.
- **`rastisi`:** کاربر اجرای سرویس وب (`rastisi-rc-20261111.service`) و اجرای `rastisi_app_task.py` و `rastisi_backup.py`.
- **`rastisi-ops` و `rastisi-owner-signer`:** حساب‌های سیستمی غیرلاگین برای صف عملیات (`rastisi-ops-worker.service`) و سرویس امضای مستقل مالک (`rastisi-owner-signer.service`).

### بررسی پیش‌نیازهای لپ‌تاپ (Git و GitHub CLI)

- **محل اجرا:** لپ‌تاپ مدیر (Windows PowerShell) | **کاربر:** کاربر عادی ویندوز | **نوع:** فقط‌خواندنی (بدون اثر جانبی)
- **پیش‌نیاز:** نصب بودن `git` و `gh` (GitHub CLI) و دسترسی اینترنت به GitHub.
- **پارامترهای قابل تغییر:** `githubRepo` (نام مخزن فعال).
- **خروجی مورد انتظار:** نسخه `git` و `gh`، وضعیت `Logged in to github.com` و چاپ نام مخزن و شناسه عددی آن (`1458492043`).
- **معیار موفقیت:** کد خروج `0` و تطابق نام و شناسه مخزن.
- **رفتار در شکست:** اگر `gh auth status` خطا داد، پیش از ادامه با `gh auth login` وارد حساب مجاز شوید و متوقف شوید.

```powershell
$githubRepo = "manouchehr94-ux/Rasti_on_server-14050824"
git --version
gh --version
gh auth status
gh api "repos/$githubRepo" --jq '{full_name: .full_name, id: .id, default_branch: .default_branch, private: .private}'
```

### تنظیمات پیش‌فرض که باید از قبل روی سرور برقرار باشند
1. `/etc/rastisi/deploy.conf` (مالک `root`، مجوز خواندنی برای موتور انتشار): دارای `smoke_host=rastisi.ir`، `studio_smoke_host=<ساب‌دامنه-ادمین-فروشگاه-واقعی>` (متمایز از `smoke_host`)، `edge_probe_enabled=true` و `jobs_follow_current=true`.
2. `/etc/rastisi/ops-center.env` (مالک `root`، گروه مجاز برنامه، مجوز محدود `0640`): دارای `RASTISI_TRUSTED_GITHUB_REPO_ID=1458492043` و توکن صرفاً خواندنی GitHub (`RASTISI_GITHUB_TOKEN` با دسترسی `Contents: Read` و `Actions: Read`؛ **مطابق کد `verify_and_bind_repository` حتی برای مخزن عمومی نیز اجباری است** و نبود آن خطای `missing_github_token` می‌دهد).
3. **قانون امنیتی مطلق:** هیچ رمز عبور، توکن واقعی GitHub، کلید خصوصی SSH، رمز Restic یا کد یکبارمصرف ۸ رقمی هرگز نباید در Git، مستندات، تیکت یا لاگ قرار گیرد.

---

## بخش C — معرفی مخزن فعال و تغییر Repository

مرکز عملیات راستی‌سی هویت مخزن GitHub را **صرفاً از روی URL یا نام متنی تشخیص نمی‌دهد**؛ بلکه آن را به **شناسه عددی تغییرناپذیر GitHub** گره می‌زند:
- **`OpsAutomationConfig` (مسیر پنل: `/ops/automation/`):** رکورد تنظیمات اتوماسیون شامل `ci_repo_slug` (مانند `owner/repo`)، `ci_repo_id` (شناسه عددی تأییدشده)، `ci_repo_url` و `ci_default_branch`.
- **`repository_id` در `candidate.json` (`schema: 1` با فیلدهای افزودنی؛ خواننده پذیرای `schema` 1 و 2):** توسط `release-candidate.yml` داخل هر کاندید ثبت می‌شود و در `ReleaseCandidate.ci_repo_id` ذخیره می‌گردد.
- **الزام توکن فقط‌خواندنی حتی برای مخزن عمومی (`missing_github_token`):** مطابق کد واقعی `verify_and_bind_repository` (`apps/ops_center/services/ci_integration.py`)، نبود متغیر `RASTISI_GITHUB_TOKEN` به‌صورت fail-closed خطای `missing_github_token` برمی‌گرداند. بنابراین یک توکن Fine-grained صرفاً خواندنی با دو دسترسی **`Contents: Read`** و **`Actions: Read`** برای عملیات اتصال (Bind)، کشف کاندید و دانلود Artifact **حتی در مخزن عمومی** الزامی است (هیچ توکن با دسترسی Write روی سرور مجاز نیست).
- **تمایز دو لایه کنترل هویت مخزن:**
  1. **کنترل پنل/دیتابیس (گیت ۷: `repo_identity`):** تطابق `candidate.ci_repo_id` با `OpsAutomationConfig.ci_repo_id` و نبود پرچم `is_superseded_by_repo_change`.
  2. **لنگر اعتماد `root`-owned سرور (`_trusted_server_repo_id(required_in_production=True)`):** خواندن `RASTISI_TRUSTED_GITHUB_REPO_ID` از `/etc/rastisi/ops-center.env`. در Production نبود یا نامعتبر بودن این شناسه یا عدم انطباق آن با مخزن/کاندید، به‌صورت **fail-closed** مانع اتصال، همگام‌سازی CI و فعال‌سازی در موتور (`runner.py`) می‌شود.
- **تمایز امکان Bind مخزن با امکان انتشار به `HEAD` آن:** موفق بودن اتصال (Bind) در `/ops/automation/` فقط اثبات می‌کند شناسه مخزن با لنگر اعتماد منطبق است و تاریخچه مشترک با `active_sha` دارد (`compare/<active_sha>...main` دارای `merge_base_commit` است)؛ اما **امکان انتشار از سرور به `HEAD` مخزن جدید** منوط به وضعیت `ahead` (نبود واگرایی)، سبز بودن CI روی `main` مخزن جدید، ساخت Release Candidate تازه با `from_sha` دقیق سرور و عبور از تمام ۸ گیت امنیتی است.
- **پارامترها و دکمه‌های واقعی پنل (`/ops/automation/`):** فیلد ورودی `ci_repo_slug` (برچسب: **`مخزن GitHub متصل به CI`**، فرمت `owner/repo` یا URL کامل)، نمایشگرهای فقط‌خواندنی `شناسه پایدار مخزن (GitHub ID)` و `شاخه پیش‌فرض`، و دکمه‌های **`فقط ذخیره تنظیمات`**، **`ذخیره و اعمال زمان‌بندی`** و **`اعمال و بازخوانی زمان‌بندی`**.

### هشت حالت عملیاتی اتصال و تغییر مخزن

| # | حالت | رفتار واقعی سیستم در کد | ترتیب اقدام مجاز |
| --- | --- | --- | --- |
| **۱** | **اتصال اولیه به مخزن عمومی** | شناسه عددی از GitHub API با `RASTISI_GITHUB_TOKEN` (الزامی حتی برای عمومی) خوانده شده و با `RASTISI_TRUSTED_GITHUB_REPO_ID` و تاریخچه `active_sha...main` تطبیق داده می‌شود | تنظیم `RASTISI_TRUSTED_GITHUB_REPO_ID=<id>` و `RASTISI_GITHUB_TOKEN=<ro-token>` در `/etc/rastisi/ops-center.env` (توسط `root`) -> ریستارت کنترل‌شده فقط سرویس وب و Worker -> ورود به `/ops/automation/` -> ثبت `owner/repo` در `ci_repo_slug` و کلیک **`فقط ذخیره تنظیمات`** |
| **۲** | **اتصال به مخزن خصوصی (Private)** | دقیقاً همان توکن **Fine-grained Read-only** (`Contents: Read` و `Actions: Read`) لازم است؛ بدون آن خطای `missing_github_token` یا `404/403` برمی‌گردد (هیچ مجوز `Write` روی سرور مجاز نیست) | ساخت توکن فقط‌خواندنی روی مخزن خصوصی -> قرار دادن در `/etc/rastisi/ops-center.env` توسط `root` -> ریستارت فقط سرویس وب و Worker -> ثبت در `/ops/automation/` با **`فقط ذخیره تنظیمات`** |
| **۳** | **تغییر نام همان مخزن (Rename)** | شناسه عددی `ci_repo_id` ثابت می‌ماند (`is_rename=True`). کاندیدهای معتبر قبلی که به همان `ci_repo_id` متصل هستند حفظ می‌شوند و نیازی به تغییر `RASTISI_TRUSTED_GITHUB_REPO_ID` نیست | صرفاً نام جدید `owner/new-repo` را در فیلد `ci_repo_slug` صفحه `/ops/automation/` وارد و **`فقط ذخیره تنظیمات`** را کلیک کنید |
| **۴** | **انتقال به مخزن دیگری با شناسه عددی متفاوت** | دو لایه قفل دارد: (الف) `RASTISI_TRUSTED_GITHUB_REPO_ID` باید توسط `root` تغییر کند؛ (ب) در `/ops/automation/` سیستم خطای `repo_switch_confirmation_required` می‌دهد و **تأیید صریح مالک** می‌خواهد. پس از تأیید، کاندیدهای مخزن قبلی برای حسابرسی حفظ اما با `is_superseded_by_repo_change=True` از چرخه انتشار خارج و تأییدهای معلق آن‌ها باطل (`revoked_at`) می‌شوند | اجرای کامل رویه گام‌به‌گام ایمن زیر (کنترل نبود عملیات فعال -> بررسی شناسه و تاریخچه -> پشتیبان‌گیری از `ops-center.env` -> ویرایش و ریستارت فقط سرویس‌های لازم -> تأیید در `/ops/automation/` -> ساخت کاندید تازه) |
| **۵** | **مخزن جدید دارای تاریخچه مشترک** | درخواست `compare/<active_sha>...main` وضعیت `identical`، `ahead` یا `behind` و `merge_base_commit` معتبر برمی‌گرداند | پس از رعایت مراحل حالت ۴ اتصال برقرار می‌شود؛ اما انتشار تنها زمانی ممکن است که `main` مقصد نسبت به `active_sha` سرور جلوتر (`ahead`) باشد و کاندید تازه ساخته شود |
| **۶** | **مخزن جدید بدون تاریخچه مشترک** | سیستم به‌صورت fail-closed با خطای `unrelated_history` اتصال را رد می‌کند و تنظیمات قبلی را تغییر نمی‌دهد | **توقف.** ابتدا تاریخچه Git شامل `active_sha` فعلی Production باید به مخزن جدید منتقل و روی `main` قرار گیرد |
| **۷** | **عدم تطابق شناسه مورد اعتماد (`RASTISI_TRUSTED_GITHUB_REPO_ID`)** | هم در زمان ذخیره در `/ops/automation/`، هم در گیت ۷ (`repo_identity`) و هم زیر قفل DB در لحظه فعال‌سازی (`runner.py`) عملیات به‌صورت fail-closed مسدود می‌شود | بررسی شناسه واقعی مخزن با `gh api repos/<slug> --jq .id` و تطبیق با `/etc/rastisi/ops-center.env`؛ در صورت جابه‌جایی مجاز مخزن، اجرای رویه ایمن زیر با تأیید مالک |
| **۸** | **مخزن غیرقابل‌دسترسی یا توکن منقضی** | کشف کاندید و همگام‌سازی CI خطای اتصال/احراز هویت ثبت می‌کنند؛ نسخه فعال Production بدون هیچ اختلالی به کار خود ادامه می‌دهد | بررسی وضعیت شبکه سرور به `api.github.com` و جایگزینی توکن صرفاً خواندنی جدید (`Contents: Read`, `Actions: Read`) با پشتیبان‌گیری از `/etc/rastisi/ops-center.env` و ریستارت فقط سرویس وب و Worker |

### رویه گام‌به‌گام ایمن تغییر مخزن و مسیر بازگشت تنظیمات
1. **بررسی نبود عملیات فعال یا در صف (فقط‌خواندنی):** در `/ops/jobs/` اطمینان حاصل کنید هیچ job نوع `Stage`، `Activate` یا `Rollback` در حال اجرا یا در صف نیست؛ و روی سرور با `rastisi_release.py status` مطمئن شوید `busy: false` و `in_progress: null` است.
2. **بررسی شناسه عددی و اشتراک تاریخچه مقصد (فقط‌خواندنی — PowerShell):** پیش از تغییر تنظیمات سرور، شناسه واقعی و اشتراک تاریخچه با `$sourceSha` فعال Production را بسنجید:
   ```powershell
   $newRepo = "owner/new-repo"
   $sourceSha = "<40-char-active-production-sha>"
   gh api "repos/$newRepo" --jq '{full_name: .full_name, id: .id, default_branch: .default_branch}'
   gh api "repos/$newRepo/compare/$sourceSha...main" --jq '{status: .status, ahead_by: .ahead_by, behind_by: .behind_by, merge_base: .merge_base_commit.sha}'
   ```
3. **پشتیبان‌گیری امن از فایل تنظیمات (تغییردهنده روی فایل پشتیبان — SSH با `root`):**
   - **اثر جانبی و شرط مجاز:** ساخت نسخه پشتیبان زمان‌دار از `/etc/rastisi/ops-center.env` با مجوز `0600` (بدون تغییر فایل فعال؛ مجاز فقط پس از موفقیت گام ۱ و ۲).
   ```bash
   BACKUP_ENV="/root/ops-center.env.bak.$(date -u +%Y%m%dT%H%M%SZ)"
   sudo install -m 0600 -o root -g root /etc/rastisi/ops-center.env "$BACKUP_ENV"
   echo "Backup created at: $BACKUP_ENV"
   ```
4. **ویرایش کنترل‌شده و ریستارت فقط سرویس‌های لازم (تغییردهنده — SSH با `root`):**
   - **اثر جانبی و شرط مجاز:** ویرایش مقدار `RASTISI_TRUSTED_GITHUB_REPO_ID` (و در صورت نیاز `RASTISI_GITHUB_TOKEN`) در `/etc/rastisi/ops-center.env` و ریستارت **فقط** `rastisi-rc-20261111.service` و `rastisi-ops-worker.service` (ایجاد وقفه کوتاه لحظه‌ای وب؛ **دست‌نزدن** به `rastisi-owner-signer.service`، PostgreSQL، Nginx یا `rasti.service`).
   ```bash
   sudo systemctl restart rastisi-rc-20261111.service rastisi-ops-worker.service
   systemctl is-active rastisi-rc-20261111.service rastisi-ops-worker.service rastisi-owner-signer.service
   ```
5. **ثبت و تأیید در پنل (`/ops/automation/`):** نام مخزن جدید را در `ci_repo_slug` ثبت کنید، در صورت تغییر شناسه تیک تأیید صریح مالک را بزنید و **`فقط ذخیره تنظیمات`** را کلیک کنید.
6. **مسیر بازگشت امن تنظیمات در صورت شکست (تغییردهنده — SSH با `root`):** اگر اتصال در پنل شکست خورد یا شناسه ناهماهنگ بود، بدون دست‌زدن به کد برنامه، فایل پشتیبان را برگردانید و همان دو سرویس را ریستارت کنید:
   ```bash
   sudo cp -p "$BACKUP_ENV" /etc/rastisi/ops-center.env
   sudo chown root:rastisi /etc/rastisi/ops-center.env && sudo chmod 0640 /etc/rastisi/ops-center.env
   sudo systemctl restart rastisi-rc-20261111.service rastisi-ops-worker.service
   ```

---

## بخش D — چرخه استاندارد توسعه توسط ایجنت‌ها

> **قانون غیرقابل مذاکره:** هیچ توسعه‌دهنده یا ایجنتی هرگز نباید مستقیم روی شاخه `main` کامیت کند یا فایل‌های نسخه فعال Production را روی سرور ویرایش نماید.

### مراحل توسعه تا Merge (روی لپ‌تاپ — Windows PowerShell)

- **محل اجرا:** لپ‌تاپ توسعه‌دهنده (Windows PowerShell) | **کاربر:** کاربر محلی | **نوع:** ابتدا فقط‌خواندنی (کلون/بررسی)، سپس تغییردهنده روی مخزن محلی و شاخه کاری (بدون اثر روی Production)
- **پیش‌نیاز:** نصب `git` و `gh`، ورود معتبر `gh auth status`، و آماده‌سازی محیط مجازی و تست محلی مطابق راهنمای معتبر [DEVELOPMENT_WORKFLOW.md](../DEVELOPMENT_WORKFLOW.md) (و نصب وابستگی‌ها از `requirements-prod.txt` در `venv` محلی).
- **پارامترهای قابل تغییر:** `$githubRepo`، `$repoDir`، `$branchName` (نام شاخه جدید و تکراری‌نبودن آن)، `$commitMsg`، `$prTitle`.
- **خروجی مورد انتظار:** کلون/ورود به پوشه مخزن، تأیید سلامت Remote و پاک بودن Worktree، ساخت شاخه جدید بدون بازنویسی شاخه‌های موجود، اجرای تست محلی با نتیجه `OK` و ایجاد Draft PR.
- **معیار موفقیت:** پاک بودن Worktree، تست‌های هدفمند محلی سبز، `git diff --check` بدون خطا، و ایجاد PR روی پایه دقیق `origin/main`.
- **رفتار در شکست:** اگر Worktree پاک نیست یا شاخه `$branchName` از قبل وجود دارد، **متوقف شوید** و هرگز از `git checkout -B` برای بازنشانی ناخواسته شاخه موجود استفاده نکنید.

```powershell
$githubRepo = "manouchehr94-ux/Rasti_on_server-14050824"
$repoDir    = "Rasti_on_server-14050824"

# ۰. کلون اولیه (فقط اگر مخزن را هنوز کلون نکرده‌اید) و ورود به پوشه صحیح
if (-not (Test-Path $repoDir)) {
  gh repo clone $githubRepo $repoDir
}
Set-Location $repoDir

# ۱. بررسی Remote و پاک بودن Worktree پیش از ساخت شاخه (فقط‌خواندنی)
git remote -v
if (git status --porcelain) { throw "Worktree پاک نیست؛ ابتدا تغییرات ذخیره‌نشده را بررسی کنید." }

# ۲. دریافت آخرین main و ساخت امن شاخه جدید (بدون git checkout -B)
$branchName = "feature/short-clear-name"
git fetch origin main
git show-ref --verify --quiet "refs/heads/$branchName"
if ($LASTEXITCODE -eq 0) { throw "شاخه $branchName از قبل وجود دارد؛ نام جدید انتخاب کنید یا عمداً به آن سوییچ کنید." }
git switch -c "$branchName" origin/main

# ۳. آماده‌سازی محیط تست مطابق docs/DEVELOPMENT_WORKFLOW.md (در صورت نبود .venv) و اجرای تست‌های هدفمند
#    python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements-prod.txt
git diff --check
python manage.py test <app_or_test_module> --verbosity=2

# ۴. ثبت کامیت و ارسال شاخه کاری (تغییردهنده روی شاخه کاری)
$commitMsg = "feat(scope): clear summary of change"
git status -sb
git add <changed_files>
git commit -m "$commitMsg"
git push -u origin "$branchName"

# ۵. ایجاد Draft Pull Request برای بازبینی مستقل و اجرای CI
$prTitle = "توضیح کوتاه تغییر"
gh pr create --base main --head "$branchName" --draft --title "$prTitle" --body "شرح تغییر، محدوده و نتایج تست محلی."

# ۶. دریافت شماره PR، SHA دقیق HEAD و مشاهده نتیجه کامل چک‌ها (فقط‌خواندنی)
$prInfo = gh pr view --repo "$githubRepo" --json number,headRefOid,isDraft,url | ConvertFrom-Json
$prNum = $prInfo.number
$prHeadSha = $prInfo.headRefOid
Write-Host "PR #$prNum | HEAD: $prHeadSha | Draft: $($prInfo.isDraft)"
gh pr checks $prNum --repo "$githubRepo"
```

### مسیر ویژه تغییر فایل‌های حساس سیاست CI و انتشار (`.github/`, `tools/ci/`, `deploy/`, `AGENTS.md`, `requirements.txt`)
هر PR که فایل‌های مرز سیاست CI/انتشار را تغییر دهد، علاوه بر CI عادی، نیازمند سبز شدن چک مستقل **`CI Policy Source Review`** (اجراشده از `.github/workflows/ci-policy-source.yml` منحصراً روی کد مطمئن شاخه `main`) برای **SHA دقیق نهایی PR (`HEAD`)** است:
- **تذکر مهم حاکمیتی:** تأیید تک‌مالک Policy Source صرفاً کنترل سیاست فایل‌های حساس را برآورده می‌کند و **جایگزین سایر الزامات Ruleset، چک‌های اجباری CI یا Review رسمی در GitHub نیست**.

1. اگر نویسنده PR فردی غیر از مالک است، **Approve** استاندارد مالک روی همان SHA دقیق کافی است.
2. در حالت تک‌مالک (نویسنده PR خود مالک است)، مالک دستور زیر را به‌صورت یک خط مستقل در کامنت همان PR ثبت می‌کند:
   ```text
   RASTISI-OWNER-CONFIRM-POLICY: <owner>/<repo>#<pr_number>@<head_sha_40>
   ```
   و برای لغو تأیید روی همان SHA از دستور زیر (یا حذف کامنت) استفاده می‌کند:
   ```text
   RASTISI-OWNER-REVOKE-POLICY: <owner>/<repo>#<pr_number>@<head_sha_40>
   ```
3. **بازاجرای اجباری پس از ثبت/تغییر کامنت و بلافاصله پیش از Merge:** در این مخزن GitHub، رویداد `issue_comment` مسدود است و از `ci-policy-source.yml` حذف شده است (و هیچ تریگر `workflow_dispatch` اضافی نیز وجود ندارد). بنابراین **ثبت، ویرایش یا حذف کامنت، چک را به‌طور خودکار بازاجرا یا باطل نمی‌کند**؛ تنها Push جدید و تغییر `HEAD` تأیید قبلی را خودکار باطل می‌کند.

- **محل اجرا:** لپ‌تاپ مالک (Windows PowerShell) | **کاربر:** مالک مخزن | **نوع:** تغییردهنده روی GitHub Actions (بازاجرای workflow بدون اثر روی Production)
- **پیش‌نیاز:** ثبت کامنت تأیید (یا لغو) با SHA دقیق ۴۰ کاراکتری `$prHeadSha` فعلی PR.
- **پارامترهای قابل تغییر:** `$githubRepo`، `$prNum`، `$prHeadSha`.
- **خروجی مورد انتظار:** یافتن قطعی Run مربوط به `ci-policy-source.yml`، یافتن Job دقیق با نام `CI Policy Source Review` (نه فرض `jobs[0]`)، بازاجرای آن حتی اگر اجرای قبلی موفق بوده باشد، و تأیید وضعیت `Exact-HEAD`.
- **معیار موفقیت:** وضعیت `success` برای `CI Policy Source Review` روی آخرین `$prHeadSha`.
- **رفتار در شکست:** تطابق دقیق `<owner>/<repo>`، شماره PR و ۴۰ کاراکتر `$prHeadSha` را بررسی کنید و از Merge خودداری نمایید.

```powershell
# ۱. پیدا کردن Run صحیح CI Policy Source مربوط به دقیقاً همین PR (فقط‌خواندنی — بدون fallback به آخرین Run)
$policyRunId = gh api "repos/$githubRepo/actions/workflows/ci-policy-source.yml/runs?event=pull_request_target&per_page=20" `
  --jq "[.workflow_runs[] | select(.pull_requests | any(.number == $prNum))][0].id"
if (-not $policyRunId) {
  throw "Run دقیق CI Policy Source برای PR #$prNum یافت نشد؛ متوقف شوید و Run صحیح همان PR را مستقیماً از بخش Actions گیت‌هاب انتخاب کنید."
}
Write-Host "Policy Run ID: $policyRunId"

# ۲. پیدا کردن Job دقیق با نام "CI Policy Source Review" (به‌جای فرض jobs[0])
$policyJobId = gh run view $policyRunId --repo "$githubRepo" --json jobs `
  --jq '.jobs[] | select(.name == "CI Policy Source Review") | .databaseId'
if (-not $policyJobId) { throw "Job دقیق CI Policy Source Review یافت نشد." }

# ۳. بازاجرا حتی اگر اجرای قبلی موفق بوده باشد (تغییردهنده روی GitHub Actions) و انتظار برای تکمیل
gh run rerun $policyRunId --repo "$githubRepo" --job $policyJobId
gh run watch $policyRunId --repo "$githubRepo" --exit-status

# ۴. بررسی وضعیت Exact-HEAD روی چک‌های PR (فقط‌خواندنی)
gh pr checks $prNum --repo "$githubRepo"
gh api "repos/$githubRepo/commits/$prHeadSha/statuses" --jq '.[] | select(.context | test("Policy|policy")) | {context: .context, state: .state, description: .description}'
```

### خروج از Draft، بررسی Ruleset/Review و Merge کنترل‌شده (Windows PowerShell)
- **محل اجرا:** لپ‌تاپ مالک (Windows PowerShell) | **کاربر:** مالک مخزن | **نوع:** تغییردهنده روی GitHub (`gh pr ready` و `gh pr merge`؛ **بدون هیچ تغییری روی Production**)
- **پیش‌نیاز:** سبز بودن تمام چک‌های اجباری CI و (در PR حساس) بازاجرای موفق `CI Policy Source Review` روی `$prHeadSha` دقیق.
- **معیار موفقیت:** `mergeStateStatus == "CLEAN"`، ادغام دقیق همان `$prHeadSha` با `--match-head-commit`، دریافت `$mergedMainSha` جدید و سبز شدن `CI` روی شاخه `main` برای همان `$mergedMainSha`.
- **تذکر مهم برای مستندات:** ادغام PRهای صرفاً مستندات (مانند به‌روزرسانی `docs/PROJECT_STATUS.md`) هرچند SHA شاخه `main` را تغییر می‌دهد، اما **به‌خودی‌خود به معنی نیاز به Restart یا انتشار فوری برنامه روی Production نیست**.

```powershell
# ۱. خروج PR از حالت Draft (تغییردهنده روی GitHub)
gh pr ready $prNum --repo "$githubRepo"

# ۲. بررسی دقیق شرایط Ruleset، Review و وضعیت چک‌ها (فقط‌خواندنی)
gh pr view $prNum --repo "$githubRepo" --json number,headRefOid,isDraft,reviewDecision,mergeStateStatus,statusCheckRollup

# ۳. Merge کنترل‌شده با قفل روی SHA دقیق HEAD (تغییردهنده روی main در GitHub — بدون اثر روی Production)
gh pr merge $prNum --repo "$githubRepo" --merge --match-head-commit "$prHeadSha"

# ۴. دریافت SHA نهایی Merge روی main و تأیید CI معتبر روی شاخه main (فقط‌خواندنی)
git fetch origin main
$mergedMainSha = git rev-parse origin/main
Write-Host "Merged main SHA: $mergedMainSha"
gh run list --repo "$githubRepo" --workflow ci.yml --branch main --commit "$mergedMainSha" --limit 5 --json databaseId,status,conclusion,headBranch,headSha,createdAt
```

---

## بخش E — راهنمای انتشار روزمره، از ابتدا تا انتها (۲۵ گام کامل)

این بخش مسیر کامل یک انتشار معمول را نشان می‌دهد. تفکیک مسئولیت‌ها در هر گام مشخص است:
- **خودکار (توسط GitHub Actions یا Worker سرور):** اجرای تست‌ها، ساخت Artifact، محاسبه SHA-256، مرحله‌بندی، بکاپ، بازیابی ایزوله، Migration مجاز، تعویض Symlink و Smoke Test.
- **نیازمند اقدام مدیر/مالک:** اجرای `release-candidate.yml`، انتخاب کاندید در پنل، بررسی ۸ گیت (۷ گیت پیش‌نیاز + گیت مستقل `owner_approval`)، بازخوانی مجدد SHA `main` و Production، اجرای دستور `rastisi-ops issue-code` با `root` روی سرور، بررسی مشخصات درخواست و وارد کردن کد ۸ رقمی در پنل، و پایش نهایی.

### گام ۱ — پیدا کردن SHA فعال Production و نسخه Tooling
- **محل اجرا:** سرور Production (SSH) | **کاربر:** کاربر دارای دسترسی خواندن `/srv/rastisi/state/active.json` (یا `sudo -u rastisi-deploy`) | **نوع:** فقط‌خواندنی
- **پیش‌نیاز:** اتصال SSH سالم به سرور Production (در صورت استفاده از `jq` نصب بودن آن؛ در غیر این صورت از دستور جایگزین Python استاندارد زیر استفاده کنید).
- **پارامترهای قابل تغییر:** ندارد.
- **خروجی مورد انتظار:** چاپ SHA دقیق ۴۰ کاراکتری (`sha`)، شناسه نسخه فعال (`current`) و نسخه قبلی (`previous`) از `active.json` (توجه: کلیدهای `release_id` و `previous_release_id` در `active.json` وجود ندارند)، خواندن نسخه Tooling از `/usr/local/lib/rastisi/TOOLING_VERSION`، و تأیید `incident: null` و `busy: false`.
- **معیار موفقیت:** دریافت `sha` ۴۰ کاراکتری غیرخالی، `busy=false` و `incident=null`.
- **رفتار در شکست:** اگر `incident` غیرخالی است یا `busy=true`، **متوقف شوید** و به بخش I (جدول خطاها) مراجعه کنید.

```bash
cat /usr/local/lib/rastisi/TOOLING_VERSION
sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py status

# خواندن active.json بدون وابستگی به jq (روش جایگزین با Python استاندارد):
python3 - << 'PY'
import json
d = json.load(open("/srv/rastisi/state/active.json"))
print(json.dumps({"current": d.get("current"), "previous": d.get("previous"), "sha": d.get("sha")}, indent=2))
PY
# (اگر jq نصب است معادل آن:)
# jq -r '{current: .current, previous: .previous, sha: .sha}' /srv/rastisi/state/active.json
```
مقدار ۴۰ کاراکتری `sha` را به عنوان `$sourceSha` یادداشت کنید.

### گام ۲ تا ۴ — پیدا کردن SHA فعلی `main`، بررسی ارتباط تاریخچه و موفقیت CI روی `main`
- **محل اجرا:** لپ‌تاپ مدیر (Windows PowerShell) | **کاربر:** کاربر مجاز GitHub | **نوع:** فقط‌خواندنی
- **پیش‌نیاز:** مقدار `$sourceSha` از گام ۱ و ورود معتبر در `gh`.
- **پارامترهای قابل تغییر:** `$githubRepo`، `$sourceSha`.
- **خروجی مورد انتظار:** چاپ `$targetSha` (۴۰ کاراکتر)، وضعیت مقایسه `ahead` (با تعداد کامیت‌های جدید)، و وجود یک اجرای معتبر `CI` **روی شاخه `main`** با `headSha == $targetSha` و `conclusion == "success"`.
- **معیار موفقیت:** `$targetSha` با `$sourceSha` متفاوت باشد (اگر برابرند نیازی به انتشار نیست)، وضعیت مقایسه `ahead` باشد، و اجرای CI روی شاخه `main` برای همان `$targetSha` کاملاً `success` باشد (نه صرفاً هر اجرای CI روی یک شاخه دیگر حاوی آن کامیت).
- **رفتار در شکست:** اگر وضعیت مقایسه `diverged` بود یا CI روی شاخه `main` برای `$targetSha` ناموفق/در حال اجرا بود، **متوقف شوید** و Release Candidate نسازید.

```powershell
$githubRepo = "manouchehr94-ux/Rasti_on_server-14050824"
$sourceSha  = "<40-char-active-production-sha-from-step-1>"

# گام ۲: دریافت SHA دقیق HEAD شاخه main
$targetSha = gh api "repos/$githubRepo/commits/main" --jq '.sha'
Write-Host "Source (Production): $sourceSha"
Write-Host "Target (main):       $targetSha"

# گام ۳: بررسی ارتباط تاریخچه مبدأ و مقصد
gh api "repos/$githubRepo/compare/$sourceSha...$targetSha" --jq '{status: .status, ahead_by: .ahead_by, behind_by: .behind_by}'

# گام ۴: تأیید موفقیت CI معتبر روی شاخه main برای دقیقاً همین targetSha
$mainCiRuns = gh run list --repo "$githubRepo" --workflow ci.yml --branch main --commit "$targetSha" --limit 10 `
  --json databaseId,status,conclusion,headBranch,headSha,createdAt | ConvertFrom-Json
$validMainCi = $mainCiRuns | Where-Object { $_.headBranch -eq "main" -and $_.headSha -eq $targetSha -and $_.status -eq "completed" -and $_.conclusion -eq "success" } | Select-Object -First 1
if (-not $validMainCi) { throw "اجرای موفق CI روی شاخه main برای $targetSha یافت نشد؛ متوقف شوید." }
Write-Host "Verified main CI Run ID: $($validMainCi.databaseId)"
```

### گام ۵ تا ۷ — اجرای Release Candidate، انتخاب قطعی Run و تطبیق کامل شواهد
- **محل اجرا:** لپ‌تاپ مدیر (Windows PowerShell) | **کاربر:** مدیر/مالک دارای مجوز اجرای Workflow | **نوع:** تغییردهنده روی GitHub Actions (ساخت Artifact؛ **هیچ تغییری روی سرور Production نمی‌دهد**)
- **پیش‌نیاز:** موفقیت گام‌های ۱ تا ۴.
- **پارامترهای قابل تغییر:** `$githubRepo`، `$targetSha`، `$sourceSha`.
- **خروجی مورد انتظار:** ایجاد یک Run جدید `workflow_dispatch` برای `release-candidate.yml`، انتخاب قطعی همان Run (بدون تکیه بر `--limit 1` که در اجراهای هم‌زمان ممکن است Run دیگری برگرداند)، پایان با `conclusion: success`، و تطبیق هر ۸ مورد الزامی: Repository، Workflow، Run ID، شاخه `main`، `$targetSha`، مقدار `from_sha` داخل `candidate.json`، هر دو Artifact (`release-<sha>` و `candidate-<sha>`) و موفقیت همان Run.
- **معیار موفقیت:** `conclusion == "success"` و انطباق ۱۰۰٪ تمام ۸ مورد بالا.
- **رفتار در شکست:** اگر `plan` سطح Migration را `REVIEW` یا `DESTRUCTIVE` اعلام کرد، انتشار آنلاین مجاز نیست (`REVIEW` فقط از مسیر آفلاین `OFFLINE_REVIEW_RELEASE.md`؛ و آن مسیر مجوز عمومی برای `DESTRUCTIVE` نیست). اگر هر job یا تطبیق شواهد شکست خورد، لاگ آن را با `gh run view $rcRunId --log-failed` بررسی و انتشار را متوقف کنید.

```powershell
# گام ۵: ثبت زمان UTC پیش از Dispatch و آغاز رسمی Release Candidate روی main
$dispatchedAt = (Get-Date).ToUniversalTime().AddSeconds(-5).ToString("yyyy-MM-ddTHH:mm:ssZ")
gh workflow run release-candidate.yml --repo "$githubRepo" --ref main -f sha="$targetSha" -f from_sha="$sourceSha"

# گام ۶: انتخاب قطعی Run مربوط به همین workflow_dispatch و شاخه main (بدون اتکا به --limit 1)
$rcRun = $null
for ($i = 0; $i -lt 12 -and -not $rcRun; $i++) {
  Start-Sleep -Seconds 5
  $runs = gh run list --repo "$githubRepo" --workflow release-candidate.yml --event workflow_dispatch --branch main --created ">=$dispatchedAt" --limit 20 `
    --json databaseId,workflowName,headBranch,headSha,status,conclusion,createdAt | ConvertFrom-Json
  $rcRun = $runs | Where-Object { $_.headBranch -eq "main" -and $_.headSha -eq $targetSha } | Sort-Object createdAt -Descending | Select-Object -First 1
}
if (-not $rcRun) { throw "Run قطعی Release Candidate برای $targetSha یافت نشد؛ فهرست Actions را دستی بررسی کنید." }
$rcRunId = $rcRun.databaseId
Write-Host "Matched Release Candidate Run ID: $rcRunId"
gh run watch $rcRunId --repo "$githubRepo" --exit-status

# گام ۷: تطبیق کامل Repository، Workflow، Run ID، main، targetSha، Artifactها و from_sha داخل candidate.json
$runMeta = gh run view $rcRunId --repo "$githubRepo" --json databaseId,workflowName,headBranch,headSha,status,conclusion,url | ConvertFrom-Json
if ($runMeta.conclusion -ne "success" -or $runMeta.headBranch -ne "main" -or $runMeta.headSha -ne $targetSha) {
  throw "عدم انطباق مشخصات Run #$rcRunId"
}
$artifacts = gh api "repos/$githubRepo/actions/runs/$rcRunId/artifacts" --jq '.artifacts[] | {name: .name, size_in_bytes: .size_in_bytes}'
$artifacts

# دانلود موقت فقط candidate-<sha> در پوشه یکتا برای تطبیق قطعی from_sha و repository داخل candidate.json
$verifyDir = Join-Path ([System.IO.Path]::GetTempPath()) ("rastisi-rc-verify-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $verifyDir | Out-Null
gh run download $rcRunId --repo "$githubRepo" --name "candidate-$targetSha" --dir $verifyDir
$cand = Get-Content (Join-Path $verifyDir "candidate.json") -Raw | ConvertFrom-Json
if ($cand.repository -ne $githubRepo -or $cand.sha -ne $targetSha -or $cand.from_sha -ne $sourceSha -or [string]$cand.run_id -ne [string]$rcRunId) {
  throw "عدم انطباق شواهد candidate.json با Run/SHA/from_sha موردانتظار!"
}
Write-Host "Verified candidate.json: schema=$($cand.schema) repo=$($cand.repository) repo_id=$($cand.repository_id) from_sha=$($cand.from_sha) sha=$($cand.sha)"
```

### گام ۸ تا ۱۶ — عملیات داخل پنل مرکز عملیات (کشف، بررسی گیت‌ها، Stage و پشتیبان)
- **محل اجرا:** مرورگر وب — پنل مرکز عملیات (`https://platformadmins.rastisi.ir/ops/releases/`) | **کاربر:** مدیر/مالک دارای مجوز مرکز عملیات | **نوع:** ابتدا فقط‌خواندنی (گام‌های ۸ تا ۱۲)، سپس آماده‌سازی غیرمخرب (گام‌های ۱۳ تا ۱۵)
- **مراحل دقیق داخل پنل (با نام واقعی دکمه‌های فارسی):**
  8. وارد آدرس `https://platformadmins.rastisi.ir/ops/releases/` شوید.
  9. روی دکمه **`کشف خودکار کاندیدهای آماده`** کلیک کنید تا پنل از GitHub API کاندیدهای موفق `release-candidate.yml` را بخواند و با شناسه مخزن (`1458492043`) تطبیق دهد.
  10. از فهرست کاندیدها، ردیف منطبق با `$targetSha` (و `$rcRunId`) را باز کنید (`/ops/releases/<id>/`).
  11. در صفحه جزئیات کاندید، چهار شناسه کلیدی را کنترل کنید: **Source SHA** (دقیقاً برابر Production)، **Target SHA** (دقیقاً برابر `main`)، **Artifact SHA-256** و **CI Run ID** (`$rcRunId`).
  12. نتیجه **ایمنی مهاجرت‌های پایگاه‌داده (Migration Guard)** را بررسی کنید؛ برای انتشار آنلاین فقط **`NONE`** یا **`ADDITIVE`** مجاز است.
  13. **مرحله‌بندی بسته (Stage):** روی دکمه **`مرحله‌بندی بسته (Stage)`** کلیک کنید و منتظر پایان job بمانید (یا اجازه دهید هنگام شروع تأیید مالک، سیستم به‌صورت خودکار و قابل ردیابی آن را انجام دهد). در پایان، `شناسه بسته مرحله‌بندی‌شده` (`release_id`) نمایش داده می‌شود.
  14. **پشتیبان تازه (در صورت نیاز):** اگر گیت شواهد پشتیبان هنوز سبز نیست، روی **`فقط آماده‌سازی پشتیبان تازه`** (یا در `/ops/backups/` روی **`اجرای پشتیبان‌گیری کامل جدید`**) کلیک کنید.
  15. **آزمایش بازیابی ایزوله:** پنل به‌صورت خودکار (یا از `/ops/backups/` با دکمه **`اجرای تست بازیابی ایزوله`**) بازیابی را روی کلاستر مستقل `scratch` انجام می‌دهد و شناسه پشتیبان تأییدشده را ثبت می‌کند.
  16. در جدول گیت‌های امنیتی انتشار مطمئن شوید **هر ۷ گیت پیش‌نیاز پیش از تأیید مالک** (`sha_binding`، `active_source_match`، `no_incident`، `migration_safety`، `ci_green`، `backup_evidence` و `repo_identity`) **سبز (`تأییدشده`)** هستند و تنها گیت ۸ (`owner_approval`) در انتظار تأیید مستقل مالک است. **توجه:** مرحله‌بندی بسته (`Stage`) جایگزین گیت مستقل `owner_approval` نیست؛ و اگر عنوان ثابت فعلی رابط کاربری هنوز عدد `۷ گیت` / `۶ گیت پیش‌نیاز` را نشان می‌دهد، مرجع واقعی موتور `evaluate_release_gates` همین **۸ گیت** (۷ پیش‌نیاز + ۱ تأیید مالک) است.

### گام ۱۷ تا ۲۰ — بازخوانی مجدد `main`/Production، تأیید مستقل مالک از طریق SSH و صدور کد یکبارمصرف
17. **پیش از کلیک روی دکمه تأیید مالک:** دوباره SHA فعلی `main` در GitHub (`gh api "repos/$githubRepo/commits/main" --jq '.sha'`) و SHA فعال Production (`/srv/rastisi/state/active.json`) را بخوانید. اگر سرور تغییر کرده باشد، گیت ۲ عملیات را مسدود می‌کند؛ و اگر `main` پس از ساخت کاندید جلوتر رفته باشد، مالک باید آگاهانه تصمیم بگیرد که آیا انتشار همین `$targetSha` منتخب مطلوب است یا هم‌ترازی کامل با آخرین `HEAD` شاخه `main` (نیازمند ساخت Release Candidate جدید) مدنظر است. سپس در صفحه جزئیات کاندید، تب **`تأیید از طریق سرور (SSH)`** را انتخاب کرده و روی **`شروع تأیید از طریق سرور (SSH) و فعال‌سازی انتشار`** کلیک کنید.
18. پنل یک دستور دقیق با شناسه درخواست یکتا (`request_id`) نمایش می‌دهد (دکمه **`کپی دستور`**). آن دستور را روی سرور Production اجرا کنید:

- **محل اجرا:** سرور Production (SSH) | **کاربر:** `root` (از طریق `sudo`) | **نوع:** تغییردهنده (صدور کد یکبارمصرف کوتاه‌عمر روی سوکت `rastisi-owner-signer`؛ هنوز انتشار فعال نمی‌شود)
- **پیش‌نیاز:** فعال بودن `rastisi-owner-signer.service` و وجود درخواست باز از گام ۱۷.
- **پارامترهای قابل تغییر:** `<REQUEST_ID>` (دقیقاً همان شناسه نمایش‌داده‌شده توسط پنل).
- **خروجی مورد انتظار:** نمایش کامل مشخصات درخواست (`operation`, `target_sha`, `source_sha`, `release_id`, `artifact_sha256`, `ci_run_id`, `backup_set_id`) و پس از تأیید تعاملی، چاپ یک **کد عددی ۸ رقمی یکبارمصرف** با مهلت انقضای کوتاه.
- **معیار موفقیت:** انطباق کامل مشخصات چاپ‌شده با کاندید موردنظر مالک و دریافت کد ۸ رقمی.
- **رفتار در شکست:** اگر حتی یک فیلد (مثلاً `target_sha` یا `backup_set_id`) با انتظار مالک مغایرت داشت، تأیید نکنید و با `sudo /usr/local/bin/rastisi-ops reject -- '<REQUEST_ID>'` درخواست را رد نمایید.

```bash
sudo /usr/local/bin/rastisi-ops issue-code -- '<REQUEST_ID>'
```

19. **پیش از زدن تأیید در ترمینال SSH**، مالک موظف است `target_sha`، `source_sha`، `ci_run_id` و `backup_set_id` نمایش‌داده‌شده توسط `rastisi-ops` را با کاندید پنل تطبیق دهد.
20. کد ۸ رقمی را در فیلد **`کد عددی تأیید یک‌بارمصرف (۸ رقم)`** در پنل وارد کرده و روی **`تأیید کد و ادامه انتشار`** کلیک کنید.

### گام ۲۱ تا ۲۵ — انتظار برای فعال‌سازی، کنترل Smoke Test و تأیید سلامت نهایی
21. Worker (`rastisi-ops-worker.service`) مجوز امضاشده یکبارمصرف را زیر قفل بررسی و انتشار را اجرا می‌کند؛ پیشرفت کار در همان صفحه و در `/ops/jobs/` قابل مشاهده است.
22. پس از اتمام عملیات، نتیجه **Smoke Test** (هم صفحات عمومی روی `smoke_host` و هم مسیر استودیو روی `studio_smoke_host`) را در لاگ job بررسی کنید که کاملاً موفق باشد.
23. تا ۲۵. روی سرور Production کنترل‌های فقط‌خواندنی زیر را اجرا کنید:

- **محل اجرا:** سرور Production (SSH) | **کاربر:** `root` (فقط خواندن وضعیت) | **نوع:** فقط‌خواندنی (بدون اثر جانبی)
- **پیش‌نیاز:** اتمام job فعال‌سازی در پنل.
- **پارامترهای قابل تغییر:** ندارد (مقایسه خروجی `sha` با `$targetSha`).
- **خروجی مورد انتظار:** `active.json` و لینک `/srv/rastisi/current` هر دو به پوشه نسخه جدید اشاره کنند، `sha` دقیقاً برابر `$targetSha` باشد، `busy: false`، `in_progress: null`، `incident: null`، و هر سه سرویس `active` باشند.
- **معیار موفقیت:** تطابق کامل SHA، `incident: null`، و `active` بودن هر سه سرویس اصلی.
- **رفتار در شکست:** در صورت مشاهده `incident` یا خطای سرویس، هیچ دستور ریستارت کورکورانه یا حذف فایل اجرا نکنید؛ مطابق بخش I عمل نمایید.

```bash
# گام ۲۳ و ۲۴: بررسی وضعیت موتور انتشار، نسخه Tooling، active.json و Symlink current
cat /usr/local/lib/rastisi/TOOLING_VERSION
sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py status
readlink -f /srv/rastisi/current
python3 - << 'PY'
import json
d = json.load(open("/srv/rastisi/state/active.json"))
print(json.dumps({"current": d.get("current"), "previous": d.get("previous"), "sha": d.get("sha"), "activated_at": d.get("activated_at")}, indent=2))
PY
# (معادل با jq در صورت نصب بودن: jq '{current: .current, previous: .previous, sha: .sha, activated_at: .activated_at}' /srv/rastisi/state/active.json)

# گام ۲۵: بررسی سلامت دقیق سه سرویس اصلی راستی‌سی (بدون دست‌زدن به سرویس‌های نامرتبط)
systemctl is-active rastisi-rc-20261111.service rastisi-ops-worker.service rastisi-owner-signer.service
```
- **مقایسه دوگانه پس از انتشار:** SHA فعال در `active.json` را به‌صورت جداگانه با **(۱) `$targetSha` کاندید منتشرشده** (باید دقیقاً برابر باشد) و **(۲) آخرین `HEAD` واقعی شاخه `main`** مقایسه کنید. اگر در طول انتشار، کامیت جدیدی روی `main` ادغام شده باشد، سرور دقیقاً روی کامیت منتخب `$targetSha` فعال است و هم‌ترازی با کامیت جدید `main` در انتشار بعدی (یا با کاندید تازه) انجام می‌شود.
- **ثبت گزارش پس از انتشار بدون Commit مستقیم روی `main`:** برای ثبت گزارش در [PROJECT_STATUS.md](../PROJECT_STATUS.md)، هرگز مستقیماً روی شاخه محافظت‌شده `main` کامیت نکنید؛ یک شاخه مستقل مستندات (مثلاً `docs/release-log-YYYYMMDD`) بسازید، PR باز کنید و پس از سبز شدن CI ادغام نمایید. توجه داشته باشید که ادغام این PR مستنداتی (با وجود تغییر SHA شاخه `main`) **به‌خودی‌خود نیازمند Restart یا انتشار فوری برنامه روی Production نیست**.

---

## بخش F — انتشار تجمیعی چند تغییر (`A → B → C → D`)

فرض کنید سرور Production روی کامیت **`A`** فعال است و به مرور سه تغییر مستقل (**PRهای `B`، `C` و `D`**) در شاخه `main` ادغام شده‌اند.

### چگونه با یک Release Candidate همه تغییرات یکجا منتشر می‌شوند؟
1. **نیازی به انتشار جداگانه `B` و `C` نیست.** فقط **یک** Release Candidate با `from_sha = A` و `sha = D` اجرا کنید:
   ```powershell
   gh workflow run release-candidate.yml --repo "$githubRepo" --ref main -f sha="$shaD" -f from_sha="$shaA"
   ```
2. **بررسی تجمیعی Migrationها:** اسکریپت `migration_guard.py` تمام Migrationهای افزوده‌شده یا تغییریافته در کل بازه `A..D` را به‌صورت یکپارچه بررسی می‌کند. اگر مجموع تغییرات `NONE` یا `ADDITIVE` باشد، انتشار تجمیعی آنلاین مجاز است؛ اگر حتی یکی از Migrationهای میانی `REVIEW` یا `DESTRUCTIVE` باشد، کل بازه `A..D` از انتشار آنلاین مسدود می‌شود.
3. **بسته کامل نسخه مقصد (نه انتقال صرفاً Diff):** فایل `release-<shaD>` یک نسخه کامل و تغییرناپذیر (immutable) از کل کد برنامه در کامیت `D` است، نه صرفاً فایل‌های تغییرکرده بین `A` و `D`. این کار از باقی‌ماندن فایل‌های قدیمی یا ناسازگاری نسخه جلوگیری می‌کند.
4. **استفاده از کش wheelhouse و `venv`:** هنگام Stage، بسته `wheelhouse` هش‌قفل‌شده همراه Artifact دریافت شده و وابستگی‌ها به‌صورت آفلاین (`--require-hashes --no-deps`) در `venv` نسخه جدید نصب می‌شوند؛ اگر وابستگی‌های نسخه جدید دقیقاً با `requirements.lock` نسخه قبلی یکسان باشند، سازوکار کش/بازاستفاده سرور زمان نصب را کاهش می‌دهد.
5. **چرا دیتابیس و فایل‌های کاربران همراه بسته کد جابه‌جا نمی‌شوند؟** پایگاه‌داده PostgreSQL، پوشه `media` کاربران، تنظیمات `/etc/rastisi/` و فایل‌های پشتیبان همگی خارج از `/srv/rastisi/releases/<release_id>/` قرار دارند؛ بنابراین تغییر Symlink `current` به بسته جدید `D` هیچ فایل کاربری یا رکورد دیتابیسی را پاک یا جابه‌جا نمی‌کند.
6. **اگر `from_sha` و `sha` برابر باشند (تلاش برای انتشار مجدد همان SHA فعال):**
   - اگر نسخه فعال سالم باشد (فایل‌های کلیدی و Manifest معتبر)، `rastisi_release.py` بدون ریستارت سرویس و بدون خطا عملیات را به عنوان `no_op_same_sha` رد می‌کند.
   - اگر فایل‌های نسخه فعال آسیب دیده یا ناقص باشند، عملیات به‌صورت fail-closed متوقف می‌شود تا ترمیم با بررسی و مجوز مالک انجام شود.
7. **اگر بین زمان ساخت کاندید (`A → D`) و لحظه فعال‌سازی، نسخه فعال سرور تغییر کند (مثلاً به `B` برود) یا `main` به `E` جلوتر برود:**
   - تغییر نسخه فعال سرور (`active_sha != A`): گیت `active_source_match` بلافاصله عملیات را مسدود می‌کند و باید کاندید جدید با `from_sha` فعلی سرور ساخته شود.
   - جلوتر رفتن `main` به `E` (بدون تغییر سرور): کاندید `A → D` همچنان دقیقاً همان `D` را منتشر می‌کند (به شرط انطباق `source_sha == A`)، و اگر بخواهید `E` نیز شامل شود، باید یک کاندید تازه `A → E` بسازید.
8. **شفافیت محدودیت‌ها:** انتشار تجمیعی هیچ ادعایی درباره **انتشار بدون قطعی (Zero-Downtime)**، **مدت‌زمان ثابت انتشار** یا **انتقال صرفاً Diff** ندارد؛ به دلیل ریستارت یک نمونه Gunicorn، یک وقفه کوتاه لحظه‌ای هنگام تعویض نسخه ممکن است رخ دهد.

---

## بخش G — حفاظت از اطلاعات و Migration

### تفکیک لایه‌های داده و کد در سرور Production
| لایه | محل نگهداری واقعی | رفتار در انتشار عادی | رفتار در Rollback کد |
| --- | --- | --- | --- |
| **کد برنامه** | `/srv/rastisi/releases/<release_id>/app` (اشاره از `/srv/rastisi/current`) | نسخه جدید کنار قبلی ساخته و Symlink تعویض می‌شود | Symlink به نسخه سالم قبلی برمی‌گردد |
| **فایل‌های Static** | مسیر جمع‌آوری Static پیکربندی‌شده در محیط Production | با `publish-static` برای نسخه جدید تولید می‌شود | با نسخه قبلی هم‌تراز می‌شود |
| **Media کاربران** | مسیر ذخیره‌سازی خارج از پوشه `releases/` | **دست‌نخورده** باقی می‌ماند | **دست‌نخورده** باقی می‌ماند |
| **دیتابیس و داده‌های مالی** | PostgreSQL زنده (خارج از `releases/`) | فقط Migrationهای مجاز (`NONE`/`ADDITIVE`) اجرا می‌شوند | **هیچ reverse-migrate یا بازگردانی دیتابیس انجام نمی‌شود** |
| **تنظیمات و Secrets** | `/etc/rastisi/deploy.conf`، `/etc/rastisi/ops-center.env` و فایل ENV برنامه | **دست‌نخورده** (خارج از Git و Artifact) | **دست‌نخورده** |
| **فایل‌های Backup** | مخزن رمزنگاری‌شده Restic و متادیتای وضعیت آن | پیش از انتشار تازه و راستی‌آزمایی می‌شوند | برای بازیابی فاجعه حفظ می‌شوند |

### سطوح واقعی Migration Guard (`deploy/release/migration_guard.py`)
- **`NONE`:** هیچ فایل Migration جدید، ویرایش‌شده یا حذف‌شده‌ای بین `from_sha` و `sha` وجود ندارد. انتشار آنلاین و بازگشت خودکار کد مجاز است.
- **`ADDITIVE`:** فقط عملیات افزایشی سازگار با نسخه قبلی (N-1)، مانند ساخت جدول جدید، افزودن ستون `null=True` یا دارای `db_default`، و ساخت ایندکس جدید. انتشار آنلاین و بازگشت خودکار کد مجاز است.
- **`REVIEW`:** مهاجرت داده (`RunPython` با `reverse_code`)، افزودن ستون `NOT NULL` بدون `db_default`، تغییر فیلد (`AlterField`) یا قیدهایی که سازگاری N-1 آن‌ها به صورت ایستا اثبات‌پذیر نیست. **برای انتشار آنلاین مسدود است** و نیازمند پنجره نگهداری و مسیر آفلاین (`offline-activate` در [OFFLINE_REVIEW_RELEASE.md](OFFLINE_REVIEW_RELEASE.md)) است.
- **`DESTRUCTIVE`:** حذف یا تغییر نام جدول/ستون، ویرایش یا حذف فایل Migration منتشرشده، `RunPython`/`RunSQL` بدون مسیر برگشت یا حاوی `DROP`/`TRUNCATE`/`DELETE`/`UPDATE`. **برای انتشار آنلاین مطلقاً ممنوع است و مسیر آفلاین `REVIEW` (`offline-activate`) نیز مجوز عمومی برای اجرای `DESTRUCTIVE` محسوب نمی‌شود** (تغییرات مخرب نیازمند طراحی بازطراحی‌شده چندمرحله‌ای expand/contract یا طرح نگهداری ویژه مستقل با تأیید مالک هستند).

### دو نکته حیاتی درباره Migration و Rollback
1. **تفاوت Rollback خودکار موتور، Rollback دستی کنترل‌شده و Restore دیتابیس:**
   - **Rollback خودکار موتور:** اگر هنگام فعال‌سازی آنلاین (`NONE` یا `ADDITIVE` با `rollback_safe=True`) مرحله تعویض یا Smoke Test شکست بخورد، `rastisi_release.py` به‌طور خودکار کد را به نسخه قبلی برمی‌گرداند و سلامت آن را می‌سنجد.
   - **Rollback دستی کنترل‌شده (با مجوز مالک):** پس از یک انتشار موفق که بعداً ایراد عملیاتی در آن مشاهده شود، مالک از صفحه `/ops/releases/history/` بازگشت کد به نسخه سالم قبلی را اجرا می‌کند.
   - **تفاوت با Restore دیتابیس:** هر دو نوع Rollback فقط کد برنامه را به نسخه سالم قبلی برمی‌گردانند و تمام سفارش‌ها، پرداخت‌ها و داده‌های جدید ثبت‌شده را حفظ می‌کنند. بازیابی دیتابیس (Restore) یک عملیات اضطراری نگهداری جداگانه روی دیتابیس `scratch` است ([BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md)) و هرگز روی دیتابیس زنده به‌صورت مستقیم اجرا نمی‌شود.
2. **معنای `migrations_applied: []` و روش ایمن بررسی Migration:** اگر در گزارش یک انتشار جدید مقدار `migrations_applied: []` ثبت شده باشد، صرفاً به این معنی است که در **این** اجرا Migration جدیدی باقی نمانده بود تا اعمال شود؛ این مقدار **به هیچ وجه به معنی نبود Migrationهای اعمال‌شده در انتشارهای قبلی یا ناتمام قبلی نیست**. برای بررسی وضعیت واقعی Migrationها **هرگز `manage.py` را بدون بارگذاری محیط واقعی برنامه اجرا نکنید**؛ از `rastisi_app_task.py migrate-plan --release "$RELEASE_ID"` یا اجرای `showmigrations --plan` با کاربر `rastisi` و بارگذاری فایل محیطی واقعی (`env_file` از `/etc/rastisi/deploy.conf`) مطابق بخش L استفاده کنید.

### راهنمای گام‌به‌گام Rollback دستی کنترل‌شده از پنل (`/ops/releases/history/`)
- **محل اجرا:** پنل مرکز عملیات (`https://platformadmins.rastisi.ir/ops/releases/history/`) + سرور Production (SSH با `root` برای کد یک‌بارمصرف) | **نوع:** تغییردهنده کنترل‌شده روی کد Production (بدون تغییر دیتابیس)
- **پیش‌نیاز و شواهد موردنیاز:** نبود `INCIDENT` یا `in_progress` (`rastisi_release.py status`)، وجود هدف سازگار با `rollback_safe_to_previous: true` (یا نسخه قبلی تأییدشده سازگار با اسکیمای فعلی دیتابیس)، و فعال بودن `rastisi-owner-signer.service`.
1. وارد آدرس `https://platformadmins.rastisi.ir/ops/releases/history/` (از طریق دکمه **`تاریخچه و بازگشت کنترل‌شده`**) شوید.
2. در بخش **«نسخه‌های مجاز برای بازگشت کنترل‌شده»**، کارت نسخه هدف (`target.release_id` و `target.sha`) را با `previous` در `/srv/rastisi/state/active.json` تطبیق دهید و مطمئن شوید نسخه هدف با Migrationهای اعمال‌شده روی دیتابیس (N-1) سازگار است.
3. در فیلد **`علت بازگشت (ثبت در تاریخچه ممیزی)`** دلیل دقیق بازگشت را بنویسید.
4. تب **`تأیید از طریق سرور (SSH)`** را انتخاب کرده و روی **`شروع تأیید بازگشت از طریق سرور (SSH)`** کلیک کنید (یا در صورت فعال بودن WebAuthn، از تب **`تأیید با Windows Hello یا کلید امنیتی`** و دکمه **`احراز هویت مالک (Windows Hello / FIDO2) و اجرای بازگشت`** استفاده کنید).
5. دستور `sudo /usr/local/bin/rastisi-ops issue-code -- '<REQUEST_ID>'` نمایش‌داده‌شده در پنل را با دسترسی `root` روی سرور اجرا کنید، نوع عملیات (`rollback`) و `release_id` هدف را بررسی و کد ۸ رقمی را در پنل وارد کرده و **`تأیید کد و ادامه انتشار`** را بزنید.
6. پس از پایان عملیات در `/ops/jobs/`، سلامت نسخه بازگردانی‌شده را روی سرور با کنترل‌های فقط‌خواندنی `rastisi_release.py status`، `readlink -f /srv/rastisi/current`، `studio-host-check` و `smoke --expect-release "$RELEASE_ID"` (بخش L) تأیید کنید.

---

## بخش H — تمامی گیت‌های امنیتی (۸ گیت واقعی در موتور)

در تابع `evaluate_release_gates` (`apps/ops_center/services/engine_adapter.py`) دقیقاً **۸ گیت امنیتی** در دو دسته ارزیابی می‌شوند: **۷ گیت پیش‌نیاز پیش از تأیید مالک (`pre_approval_ok`)** و **۱ گیت مستقل تأیید مالک (`owner_approval`)** که در لحظه فعال‌سازی نیز دوباره زیر قفل دیتابیس (`apps/ops_center/runner.py`) بازراستی‌آزمایی می‌شوند.

> **توضیح مهم درباره برچسب ثابت رابط کاربری و تفکیک کنترل‌ها:**
> - در قالب‌های فعلی رابط کاربری (`release_detail.html` و `releases.html`) برخی عناوین ثابت متنی هنوز عبارت تاریخی «۷ گیت» / «۶ گیت پیش‌نیاز» را نمایش می‌دهند؛ اما تعداد واقعی گیت‌های ارزیابی‌شده در کد موتور **۸ گیت (۷ پیش‌نیاز + گیت هشتم مستقل `owner_approval`)** است.
> - **مرحله‌بندی بسته (`Stage`) جایگزین گیت مستقل `owner_approval` نیست.**
> - کنترل هویت مخزن دو لایه مجزا دارد: در جدول زیر **گیت ۷ (`repo_identity`)** تطابق رکورد کاندید با `OpsAutomationConfig.ci_repo_id` و نبود `is_superseded_by_repo_change` را می‌سنجد؛ و علاوه بر آن، موتور همگام‌سازی/فعال‌سازی (`ci_integration.py` و `runner.py`) لنگر اعتماد `root`-owned سرور (`RASTISI_TRUSTED_GITHUB_REPO_ID` از `/etc/rastisi/ops-center.env`) را به‌صورت **fail-closed** در Production کنترل می‌کند.

| # | دسته | کلید فنی گیت | عنوان واقعی در موتور | هدف و ورودی | معیار تأیید | دلیل توقف | روش رسمی رفع مشکل | اقدامات ممنوع |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **۱** | پیش‌نیاز | `sha_binding` | انطباق دقیق source SHA، target SHA و اثرانگشت artifact | جلوگیری از دست‌کاری بسته یا کاندید؛ ورودی: `source_sha`, `target_sha`, `artifact_sha256` | هر دو SHA ۴۰ هگز متمایز و `artifact_sha256` ۶۴ هگز معتبر باشد | نبود/ناهمخوانی SHA یا هش Artifact یا یکی‌بودن مبدأ و مقصد | ساخت مجدد Release Candidate و همگام‌سازی در پنل | ویرایش دستی SHA یا هش در دیتابیس |
| **۲** | پیش‌نیاز | `active_source_match` | تطابق دقیق با نسخه فعال فعلی سرور | اطمینان از اینکه برنامه Migration روی نسخه فعلی سرور سنجیده شده است | `candidate.source_sha == active.json["sha"]` | تغییر نسخه سرور پس از ساخت کاندید یا نبود `active.json` | ساخت Release Candidate جدید با `from_sha` فعلی سرور | دورزدن بررسی مبدأ یا انتشار کاندید کهنه |
| **۳** | پیش‌نیاز | `no_incident` | نبود وضعیت بحران (`INCIDENT`) یا عملیات ناتمام | جلوگیری از انتشار روی سرور آسیب‌دیده؛ ورودی: `state/INCIDENT`، `in_progress.json`، `IN_PROGRESS.json`، `BACKUP_FAILED` و `RESTORE_DRILL_FAILED` | نبود هیچ نشانگر بحران، خطای پشتیبان یا عملیات ناتمام | شکست Migration، پشتیبان یا Rollback قبلی | بررسی ریشه‌ای، تست کامل نسخه فعال و اجرای `rastisi_release.py resolve --note "..."` | **حذف دستی فایل `state/INCIDENT` یا `in_progress.json`** |
| **۴** | پیش‌نیاز | `migration_safety` | ایمنی مهاجرت‌های پایگاه‌داده (Migration Guard) | مسدودکردن تغییرات ناسازگار با N-1 | سطح `NONE` یا `ADDITIVE` | وجود عملیات `REVIEW` یا `DESTRUCTIVE` | اصلاح Migration به شکل افزایشی یا طرح نگهداری آفلاین (توجه: `offline-activate` مجوز عمومی برای `DESTRUCTIVE` نیست) | استفاده از پرچم اجبار یا اجرای دستی SQL روی سرور زنده |
| **۵** | پیش‌نیاز | `ci_green` | تأیید کامل تست‌های خودکار CI (منبع معتبر) | تضمین گذراندن کل تست‌ها روی همان بسته از شاخه `main` (در Production غیرقابل‌غیرفعال‌سازی) | `ci_status == VERIFIED`، عبور ۱۰۰٪ jobها و منبع معتبر (`github_api` یا `ci_evidence_file`) | شکست هر job، انقضا، یا منبع نامعتبر/دستی | رفع خطا در PR، ادغام در `main` و ساخت کاندید جدید | تأیید دستی بدون CI سبز یا حذف تست |
| **۶** | پیش‌نیاز | `backup_evidence` | شواهد پشتیبان و تست بازیابی ایزوله (Package B) | تضمین وجود بکاپ تازه و قابل بازیابی پیش از تغییر Production (در Production غیرقابل‌غیرفعال‌سازی و سقف سخت `<= 90` دقیقه) | بکاپ تازه + راستی‌آزمایی + `restore-drill` موفق روی `scratch` منطبق با `source_sha`/`target_sha`/`artifact_sha256` | قدیمی‌بودن بکاپ (>۹۰ دقیقه)، شکست verify یا شکست restore-drill | اجرای `فقط آماده‌سازی پشتیبان تازه` و بررسی لاگ در `/ops/backups/` | غیرفعال‌کردن الزام بکاپ یا نادیده‌گرفتن `BACKUP_FAILED` |
| **۷** | پیش‌نیاز | `repo_identity` | انطباق هویت پایدار مخزن GitHub | جلوگیری از انتشار کاندید متعلق به مخزن قبلی یا ناهماهنگ با تنظیمات فعال | `is_superseded_by_repo_change == False` و تطابق `candidate.ci_repo_id == config.ci_repo_id` (به‌علاوه کنترل fail-closed `RASTISI_TRUSTED_GITHUB_REPO_ID` در موتور) | کاندید متعلق به مخزن قبلی یا عدم انطباق شناسه مخزن | تطبیق تنظیمات مخزن طبق بخش C و ساخت کاندید تازه از مخزن فعال | تغییر دستی `ci_repo_id` در دیتابیس یا حذف `RASTISI_TRUSTED_GITHUB_REPO_ID` |
| **۸** | مستقل مالک | `owner_approval` | تأیید صریح مالک و سند تغییرناپذیر اتصال شواهد | تضمین مجوز صریح و غیرقابل‌بازپخش مالک متصل به همان کاندید و پشتیبان | وجود `ReleaseApprovalRecord` فعال، مصرف‌نشده و سالم متصل به `backup_set_id` و `backup_manifest_sha256` روی کاندید غیرنهایی | نبود تأیید مالک، مصرف‌شدن قبلی، یا تغییر شواهد پشتیبان پس از تأیید | اجرای کامل گام ۱۷ تا ۲۰ (صدور کد SSH یا WebAuthn مالک) | استفاده از Stage به‌جای تأیید مالک یا تلاش برای بازپخش مجوز مصرف‌شده |

### پیوند مجوز مستقل مالک (Owner Authorization Binding)
هنگام تأیید SSH (یا WebAuthn)، سرویس `rastisi-owner-signer.service` یک **مجوز یکبارمصرف امضاشده با Ed25519 SSHSIG** صادر می‌کند که به‌طور رمزنگاری به تمامی این فیلدها متصل است: `request_id`، نوع عملیات (`activate` یا `rollback`)، `target_sha`، `source_sha`، `release_id`، `artifact_sha256`، `ci_run_id`، `backup_set_id`، نام میزبان و مهلت انقضای ۱۵ دقیقه‌ای. این مجوز همراه با `ReleaseApprovalRecord` تغییرناپذیر زیر قفل اجرا مصرف می‌شود و قابل بازپخش (Replay) یا استفاده برای نسخه دیگر نیست.

---

## بخش I — جدول جامع خطاها و بازیابی

> **اقدامات مطلقاً ممنوع در تمام سناریوها:** دورزدن هر یک از ۸ گیت، استفاده از `release.yml` به‌عنوان مسیر آزاد برای دورزدن مرکز عملیات یا `INCIDENT`، پاک‌کردن دستی `state/deploy.lock`، حذف دستی `state/INCIDENT` یا `in_progress.json`، فعال‌سازی اجباری بدون مجوز، و ریستارت عمومی تمام سرویس‌های سرور.

| سناریو | نشانه خطا | علت احتمالی | دستورات فقط‌خواندنی تشخیص | اقدام مجاز | معیار رفع | شرط توقف |
| --- | --- | --- | --- | --- | --- | --- |
| **۱. شکست CI** | وضعیت `failure` در `ci.yml` یا `release-candidate.yml` | باگ کد، شکست تست، خطای ممیزی وابستگی یا سیاست | (PowerShell) `gh run view <RUN_ID> --log-failed` | رفع ایراد در شاخه جدید/PR و اجرای مجدد CI | سبز شدن تمام jobهای الزامی | تکرار شکست نامشخص یا آسیب‌پذیری اثبات‌نشده |
| **۲. عدم دسترسی GitHub** | خطای اتصال/۴۰۱/۴۰۳ در `/ops/releases/` یا `/ops/automation/` | قطع شبکه خروجی، محدودیت نرخ API یا توکن منقضی | (SSH/root) `journalctl -u rastisi-ops-worker.service -n 50 --no-pager` | بررسی اینترنت سرور و جایگزینی توکن فقط‌خواندنی در `/etc/rastisi/ops-center.env` | موفقیت `کشف خودکار کاندیدهای آماده` | خطای مجوز غیرمنتظره یا مشکوک بودن توکن |
| **۳. عدم تطابق SHA** | قرمزی گیت `active_source_match` یا `sha_binding` | تغییر نسخه سرور پس از ساخت کاندید یا ورودی اشتباه `from_sha` | (SSH) `jq .sha /srv/rastisi/state/active.json` | ساخت Release Candidate تازه با `from_sha` دقیق سرور | سبز شدن گیت ۱ و ۲ | عدم انطباق `current` با `active.json` |
| **۴. Artifact نامعتبر** | خطای SHA-256 mismatch یا نبود `candidate.json` در Stage | خرابی دانلود، انقضای Artifact یا کاندید ناقص | (PowerShell) `gh api repos/<repo>/actions/runs/<id>/artifacts` | ساخت Release Candidate تازه و اجرای مجدد Stage | تطابق ۱۰۰٪ SHA-256 در Stage | مشاهده دست‌کاری یا عدم تطابق مداوم هش |
| **۵. شکست Stage** | توقف job مرحله‌بندی پیش از صدور مجوز | کمبود دیسک، ناسازگاری wheel/Python یا قطع دانلود | (پنل) `/ops/jobs/<id>/` و (SSH) `df -h /srv/rastisi` | رفع کمبود فضا/شبکه و کلیک مجدد `مرحله‌بندی بسته (Stage)` | ثبت `release_id` و سلامت `venv` | ناسازگاری ABI/Python سرور با CI |
| **۶. پشتیبان قدیمی** | قرمزی گیت `backup_evidence` (فراتر از `backup_freshness_minutes`) | گذشتن زمان از آخرین بکاپ موفق | (پنل) `/ops/backups/` و (SSH/rastisi) `sudo -u rastisi /usr/bin/python3 /usr/local/lib/rastisi-backup/rastisi_backup.py status` | کلیک `فقط آماده‌سازی پشتیبان تازه` در جزئیات کاندید | ثبت بکاپ تازه + `restore-drill` موفق | شکست پشتیبان تازه |
| **۷. Backup ناموفق** | وجود `BACKUP_FAILED` یا خطای job پشتیبان | کمبود فضا، خطای Restic یا قفل هم‌زمان (کد خروج ۷۵) | (SSH/root) `journalctl -u rastisi-backup.service -n 80 --no-pager` | رفع علت (فضا/شبکه/پایان کار هم‌زمان) و اجرای مجدد بکاپ | پاک‌شدن وضعیت خطا با بکاپ موفق و `verify` | خرابی مخزن Restic یا خطای دیتابیس |
| **۸. آزمایش بازیابی ناموفق** | شکست `restore-drill` در گیت ۶ | خرابی کلاستر `scratch` (`16/scratch`)، مجوز نقش drill یا خرابی dump | (SSH/root) `pg_lsclusters` و لاگ job در `/ops/jobs/` | بررسی سلامت کلاستر `scratch` و اجرای مجدد `اجرای تست بازیابی ایزوله` | موفقیت کامل `restore-drill` و حذف DB موقت scratch | هرگز `scratch` را به DB زنده وصل نکنید؛ در خرابی dump متوقف شوید |
| **۹. `deploy.lock` فعال** | خطای `busy: true` یا کد خروج `75` | اجرای هم‌زمان بکاپ، cron یا عملیات انتشار دیگر | (SSH) `sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py status` و بررسی `/ops/jobs/` | صبر برای پایان عملیات فعال؛ سپس اجرای مجدد | `busy: false` و پایان کار قبلی | باقی‌ماندن قفل بدون هیچ پردازه فعال (نیاز به بررسی `ps` توسط `root`، هرگز حذف دستی قفل نشود) |
| **۱۰. Timeout عملیات** | خروج با کد `124` در Worker | بکاپ حجیم، شبکه کند یا قفل DB | (پنل) `/ops/jobs/<id>/` و `journalctl -u rastisi-ops-worker.service -n 80` | بررسی پایان پردازه و وضعیت `status`، سپس اجرای مجدد عملیات ناموفق | اتمام تمیز job بدون خطا | Timeout در میانه `migrate` (به ردیف ۱۶ مراجعه کنید) |
| **۱۱. کمبود فضای دیسک** | خطای disk gate (`disk_fail_percent`) یا `No space left` | انباشت نسخه‌های قدیمی در `/srv/rastisi/releases/` یا لاگ‌ها | (SSH) `df -h /srv/rastisi /var /tmp` و `sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py list` | **[تغییردهنده — مجاز فقط وقتی `busy=false` و `incident=null`]:** پاک‌سازی نسخه‌های غیرفعال قدیمی با `sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py prune` (اثر جانبی: حذف پوشه‌های قدیمی غیرفعال؛ نسخه `current` و `previous` حفظ می‌شوند) | فضای آزاد بالاتر از آستانه هشدار | پر بودن دیسک دیتابیس PostgreSQL |
| **۱۲. کمبود منابع سرور (RAM/CPU)** | کُندی شدید یا OOM kill هنگام Stage/Migrate | فشار هم‌زمان روی سرور اشتراکی | (SSH) `free -h` و `dmesg -T \| tail -n 30` | به تعویق انداختن انتشار به ساعت کم‌ترافیک و بررسی لاگ OOM | پایداری حافظه و اتمام تمیز Stage | تکرار OOM روی سرویس زنده |
| **۱۳. خرابی Worker** | هشدار توقف Heartbeat (>۱۲۰ ثانیه) در `/ops/` و ماندن jobها در صف | توقف یا خطای `rastisi-ops-worker.service` | (SSH/root) `systemctl status rastisi-ops-worker.service --no-pager` و `journalctl -u rastisi-ops-worker.service -n 60` | رفع خطا و در صورت لزوم `sudo systemctl restart rastisi-ops-worker.service` | وضعیت `active (running)` و Heartbeat تازه در `/ops/` | خطای تکراری کرش Worker (ابتدا ریشه‌یابی شود) |
| **۱۴. خرابی Owner Signer** | پیام «کانال تأیید SSH در سرویس امضای مستقل آماده نیست» | توقف `rastisi-owner-signer.service` یا مشکل سوکت | (SSH/root) `systemctl status rastisi-owner-signer.service --no-pager` و `sudo /usr/local/bin/rastisi-ops status` | رفع خطای سرویس و `sudo systemctl restart rastisi-owner-signer.service` | خروجی سالم `rastisi-ops status` | تغییر غیرمجاز کلید امضا یا فایل اعتماد |
| **۱۵. انقضای کد یکبارمصرف** | خطای انقضا هنگام کلیک `تأیید کد و ادامه انتشار` | گذشتن مهلت کوتاه کد ۸ رقمی یا مجوز ۱۵ دقیقه‌ای | مشاهده پیام خطا در پنل | کلیک **`تولید درخواست جدید`** در پنل و اجرای مجدد `rastisi-ops issue-code <NEW_ID>` | پذیرش کد جدید و شروع فعال‌سازی | رد شدن کد تازه (بررسی ساعت سرور با `timedatectl`) |
| **۱۶. شکست Migration** | توقف فعال‌سازی و ثبت خودکار `state/INCIDENT` و `in_progress.json` | خطای SQL، `lock_timeout` یا ناسازگاری اسکیما | (SSH) اجرای `rastisi_app_task.py migrate-plan --release "$RELEASE_ID"` یا دستور `showmigrations --plan` با بارگذاری `env_file` واقعی (بخش L) و لاگ job | **توقف کامل انتشار/رولبک.** بررسی اسکیما، نبود پردازه `migrate` زنده، تطابق `current` و تصمیم مالک (fix-forward یا بازیابی از بکاپ در پنجره نگهداری) | هم‌ترازی کامل کد و دیتابیس، عبور کامل Smoke و سپس `resolve --note` | هرگونه ابهام در وضعیت تراکنش دیتابیس |
| **۱۷. شکست Smoke Test** | خطای `rastisi_smoke.py` یا افزونه `30-studio-v4.py` | خطای ۵۰۰/۴۰۴ برنامه یا تنظیم نادرست `studio_smoke_host` | بررسی خروجی Smoke در `/ops/jobs/<id>/` و `sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py check-config` | بررسی علت خطا؛ در صورت بازگشت خودکار موفق، اصلاح کد/تنظیمات و ساخت کاندید تازه | موفقیت اجرای فقط‌خواندنی `smoke` و `studio-host-check` | شکست هم‌زمان Rollback (تبدیل به `INCIDENT`) |
| **۱۸. Rollback موفق** | بازگشت خودکار یا دستی به نسخه قبلی و سبز شدن Smoke روی آن | خطا در نسخه جدید (مثلاً شکست Smoke) | (SSH) `rastisi_release.py status` و `readlink -f /srv/rastisi/current` | اطمینان از سلامت سایت روی نسخه قبلی، تحلیل علت شکست نسخه جدید و اصلاح در PR جدید | `incident: null` و `active` بودن سرویس روی نسخه قبلی | گزارش خطای ۵۰۰ کاربران پس از Rollback |
| **۱۹. Rollback ناموفق** | شکست بررسی سلامت یا Smoke روی نسخه قبلی و ثبت `state/INCIDENT` | خرابی پیکربندی، تغییر ناسازگار یا اشکال سرویس | `journalctl -u rastisi-rc-20261111.service -n 80 --no-pager` و `cat /srv/rastisi/state/INCIDENT` | بررسی دستی سرویس وب، پورت `127.0.0.1:18082`، `deploy.conf` و دیتابیس؛ رفع ریشه‌ای با تصمیم مالک | بازگشت سرویس به سلامت کامل و ثبت `resolve --note` | تکرار خطای سرویس روی نسخه قبلی |
| **۲۰. وضعیت `INCIDENT`** | مسدودشدن کامل همه انتشارها و بازگشت‌ها (گیت `no_incident` قرمز) | شکست Migration، قطع میانه فعال‌سازی یا شکست Rollback | `cat /srv/rastisi/state/INCIDENT` و `tail -n 20 /srv/rastisi/state/history.jsonl` | ۱) بررسی سازگاری دیتابیس (`migrate-plan` / `showmigrations` با محیط واقعی) و سلامت نسخه فعال؛ ۲) تأیید نبود عملیات ناتمام و پردازه زنده؛ ۳) اجرای کامل `check-config`، `studio-host-check` و `smoke --expect-release "$RELEASE_ID"` (بخش L)؛ ۴) **[تغییردهنده]** پس از موفقیت کامل همه موارد، اجرای `sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py resolve --note "توضیح ممیزی..."` | ثبت رویداد `incident-resolved` در `history.jsonl` و `incident: null` | حذف دستی فایل `INCIDENT` یا اجرای `resolve` پیش از اثبات سلامت دیتابیس و عبور کامل Smoke **ممنوع** است |
| **۲۱. اختلاف `active.json` با `current`** | خطای ناسازگاری در `status` یا `preflight` | قطع غیرعادی هنگام تعویض Symlink یا دخالت دستی | `readlink -f /srv/rastisi/current` و `python3 -c "import json; print(json.load(open(\'/srv/rastisi/state/active.json\')).get(\'current\'))"` (یا `jq -r .current /srv/rastisi/state/active.json`) | بررسی اینکه Gunicorn واقعی کدام مسیر را اجرا می‌کند (`/proc/<pid>/cwd`) و هم‌ترازی کنترل‌شده با تصمیم مالک پیش از `resolve` | تطابق ۱۰۰٪ `current`، `active.json["current"]` و پردازه Gunicorn | عدم اطمینان از نسخه در حال اجرا |
| **۲۲. فایل ناقص یا خراب در نسخه فعال** | توقف fail-closed هنگام بررسی `release-manifest.json` یا انتشار همان SHA | حذف یا تغییر غیرمجاز فایل داخل پوشه نسخه فعال | `sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py status` | ساخت و Stage یک نسخه سالم تازه (یا Rollback به نسخه سالم قبلی در صورت امکان) با تأیید مالک | عبور کامل از بررسی یکپارچگی Manifest | دست‌کاری مشکوک امنیتی روی سرور (نیاز به بررسی امنیتی پیش از ادامه) |
| **۲۳. تلاش مجدد برای انتشار همان SHA** | پیام `no_op_same_sha` (بدون ریستارت) | انتخاب کاندیدی که `target_sha == active.json.sha` است | `jq .sha /srv/rastisi/state/active.json` | هیچ اقدامی لازم نیست (نسخه از قبل فعال است). اگر هدف ارتقای Tooling است، از بخش K اقدام کنید | تأیید تطابق SHA فعال با هدف | مشاهده خطای نقص فایل (به ردیف ۲۲ بروید) |

---

## بخش J — مطالعه موردی واقعی: ارتقای v13 به v14 و بازیابی حادثه Studio Smoke

این سابقه واقعی آموزشی (رخ‌داده در دسامبر ۲۰۲۶) نشان می‌دهد چرا کنترل‌های fail-closed، جداسازی میزبان و مسیر رسمی `INCIDENT` از آسیب به Production جلوگیری می‌کنند:

1. **شروع حادثه:** پس از ادغام PR #69 و نصب Tooling v13، انتشار واقعی کاندید روی Production در مرحله **Smoke Test** شکست خورد.
2. **علت فنی ۴۰۴ استودیو:** افزونه `deploy/release/smoke.d/30-studio-v4.py` مسیر `/admin-portal/storefront-builder/r4/v4/` را با میزبان عمومی پلتفرم (`Host: rastisi.ir`) بررسی می‌کرد. در معماری چندمستاجره راستی‌سی، مسیر استودیو فقط روی ساب‌دامنه پنل مدیریت یک فروشگاه معتبر فعال است و روی میزبان عمومی به‌درستی پاسخ **HTTP 404** می‌دهد، در حالی که روی میزبان واقعی فروشگاه (`Host: store-<code >.rastisi.ir`) پاسخ صحیح **HTTP 302** با مقصد هدایت `https://rastisi.ir/login/?admin_return=...` برمی‌گرداند.
3. **چرا Rollback هم به `INCIDENT` رسید:** موتور انتشار به‌درستی کد را به نسخه قبلی (`8bebd7c4ed8b`) برگرداند، اما هنگام تأیید سلامت پس از بازگشت، دوباره همان افزونه `30-studio-v4.py` با میزبان عمومی ۴۰۴ گرفت؛ در نتیجه موتور انتشار به‌صورت fail-closed وضعیت `state/INCIDENT` را ثبت کرد تا از تکرار کورکورانه جلوگیری شود. در این میان Migration افزایشی `ops_center.0005_repo_identity_and_candidate_binding` قبلاً به‌سلامت اعمال شده و با نسخه قبلی (N-1) کاملاً سازگار بود.
4. **راه‌حل ریشه‌ای در PR #70 (Tooling v14 — `14-studio-smoke-host-isolation`):**
   - جداسازی کامل `smoke_host` (میزبان عمومی، `rastisi.ir`) از `studio_smoke_host` (ساب‌دامنه ادمین یک فروشگاه واقعی، فعال و غیرسیستمی در `/etc/rastisi/deploy.conf` تحت مالکیت `root`).
   - افزودن فرمان `rastisi_app_task.py studio-host-check` برای اعتبارسنجی واقعی وجود، فعال‌بودن و غیرسیستمی‌بودن مستاجر فروشگاه در دیتابیس **در مرحله `preflight` (پیش از Migration و پیش از تعویض نسخه)**.
   - اعتبارسنجی دقیق پاسخ HTTP 302 و مقصد هدایت امن ورود (رد کردن هدایت به دامنه نامرتبط یا حلقه هدایت).
5. **مسیر رسمی بازیابی و انتشار موفق:**
   - نصب تراکنشی Tooling v14 از طریق `install_ops_tooling.py` (با Manifest ساخته‌شده خارج از سرور و بررسی `dry-run` پیش از `--apply`).
   - تنظیم `studio_smoke_host` در `/etc/rastisi/deploy.conf` تحت مالکیت `root`.
   - بررسی فقط‌خواندنی `showmigrations`، `check-config`، `studio-host-check` و `smoke` روی نسخه فعال.
   - رفع رسمی بحران با `rastisi_release.py resolve --note "..."` (بدون حذف دستی `INCIDENT`).
   - ساخت Release Candidate تجمیعی `51018140834` (شامل هر دو PR #69 و PR #70، با CI `22/22 successful`) و فعال‌سازی موفق در `2026-12-22 10:00:23 UTC` (`20261222T095550Z-c4073b731950`، بکاپ `20261222T095613Z-0fb8a734a59b`).
6. **تمایز مهم فنی:** تأیید مسیر احراز هویت با **HTTP 302** به صفحه ورود صرفاً سلامت مسیریابی مستاجر، در دسترس بودن نقطه ورود استودیو و جلوگیری از ۴۰۴/۵۰۰ را اثبات می‌کند و جایگزین آزمون عملکردی/بصری رابط کاربری استودیو پس از ورود کاربر واقعی نیست.

---

## بخش K — نصب و ارتقای مستقل Tooling انتشار

> **تذکر مهم:** مراحل این بخش **پیش‌نیاز انتشارهای روزمره برنامه نیستند**. ارتقای Tooling فقط زمانی انجام می‌شود که فایل‌های داخل `deploy/release/`، `deploy/backup/` یا `deploy/bootstrap/` تغییر کرده و نسخه `deploy/release/TOOLING_VERSION` در `main` بالا رفته باشد.

### ۱. بررسی نسخه نصب‌شده فعلی روی سرور
- **محل اجرا:** سرور Production (SSH) | **کاربر:** هر کاربر مجاز خواندن | **نوع:** فقط‌خواندنی

```bash
cat /usr/local/lib/rastisi/TOOLING_VERSION
sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py status
```

### ۲. دریافت سورس از SHA بازبینی‌شده، ساخت Archive محدود به `deploy` و محاسبه دو هش مستقل (خارج از Production)
- **محل اجرا:** سیستم امین (WSL/Linux روی لپ‌تاپ یا سیستم مستقل — **هرگز روی خود سرور Production**) | **کاربر:** کاربر عادی | **نوع:** تغییردهنده صرفاً روی پوشه موقت یکتا (بدون حذف فایل‌های قبلی و بدون `rm -rf`)
- **پیش‌نیاز:** کلون به‌روز مخزن و تأیید دقیق `$reviewedSha` روی `main`. مطابق کد `expected_inventory()` در `deploy/bootstrap/install_ops_tooling.py`، تمام فایل‌های موردنیاز Installer منحصراً زیر پوشه `deploy/` (`deploy/release/`، `deploy/backup/` و `deploy/bootstrap/`) قرار دارند؛ بنابراین ساخت Archive محدود به `deploy` کاملاً کافی و امن است.
- **پارامترهای قابل تغییر:** `$reviewedSha` (SHA دقیق ۴۰ کاراکتری بازبینی‌شده روی `main`)، `$verTag` (برچسب نسخه هدف مانند `v15`).
- **خروجی مورد انتظار:** پوشه یکتا ساخته‌شده با `mktemp -d` شامل `rastisi-tooling-$verTag-deploy.tar.gz` و `tooling-$verTag.sha256` و چاپ **دو هش مستقل ۶۴ کاراکتری**: `ARCHIVE_SHA` (برای اثبات اصالت خود فایل `install_ops_tooling.py` پیش از استخراج و اجرا) و `MANIFEST_SHA`.
- **معیار موفقیت:** تولید بدون خطا و ثبت هر دو هش `ARCHIVE_SHA` و `MANIFEST_SHA` از سیستم امین.

```bash
# اجرا در WSL (Ubuntu) یا سیستم Linux امین (مسیرهای WSL مانند /mnt/c/... از مسیر ویندوز C:\... جدا هستند)
reviewedSha="<40-char-reviewed-main-sha>"
verTag="<target-version-tag>"
workDir="$(mktemp -d "/tmp/rastisi-tooling-build-${verTag}.XXXXXX")"
mkdir -p "$workDir/src"

git fetch origin main
git cat-file -e "${reviewedSha}^{commit}"

# ساخت Archive محدود به deploy/ (کافی مطابق expected_inventory در install_ops_tooling.py)
git archive --format=tar.gz -o "$workDir/rastisi-tooling-${verTag}-deploy.tar.gz" "$reviewedSha" deploy
tar -xzf "$workDir/rastisi-tooling-${verTag}-deploy.tar.gz" -C "$workDir/src"

# ساخت Manifest مستقل و محاسبه هر دو هش (Archive + Manifest)
python3 "$workDir/src/deploy/bootstrap/install_ops_tooling.py" \
  --source "$workDir/src" \
  --make-manifest "$workDir/tooling-${verTag}.sha256"

echo "=== INDEPENDENT HASHES (KEEP BOTH FOR SERVER VERIFICATION) ==="
sha256sum "$workDir/rastisi-tooling-${verTag}-deploy.tar.gz"
sha256sum "$workDir/tooling-${verTag}.sha256"
echo "Workdir: $workDir"
```

### ۳. انتقال فایل‌ها به سرور Production با `scp` (تفکیک مسیر Windows / WSL / SSH)
- **محل اجرا:** لپ‌تاپ مدیر (WSL یا Windows PowerShell) | **کاربر:** کاربر دارای کلید SSH | **نوع:** تغییردهنده (کپی دو فایل به پوشه موقت کاربری روی سرور؛ بدون تغییر سیستم)
- **پارامترهای قابل تغییر:** `<ssh_user>@<prod_host>`، مسیر مبدأ (`$workDir` در WSL یا مسیر ویندوزی معادل `\\wsl$\Ubuntu\tmp\...`)، و پوشه مقصد یکتا روی سرور.

```bash
# الف) اگر انتقال از داخل همان محیط WSL انجام می‌شود:
REMOTE_UPLOAD_DIR="/tmp/rastisi-upload-$(date -u +%Y%m%dT%H%M%SZ)"
ssh <ssh_user>@<prod_host> "mkdir -p '$REMOTE_UPLOAD_DIR' && chmod 700 '$REMOTE_UPLOAD_DIR'"
scp "$workDir/rastisi-tooling-${verTag}-deploy.tar.gz" "$workDir/tooling-${verTag}.sha256" \
  "<ssh_user>@<prod_host>:$REMOTE_UPLOAD_DIR/"
```
```powershell
# ب) اگر فایل‌ها روی مسیر ویندوز (مثلاً C:\temp\tooling-stage) کپی شده‌اند و از Windows PowerShell ارسال می‌کنید:
$winStage = "C:\temp\tooling-stage"
$remoteDir = "/tmp/rastisi-upload-" + (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
ssh <ssh_user>@<prod_host> "mkdir -p '$remoteDir' && chmod 700 '$remoteDir'"
scp "$winStage\rastisi-tooling-<ver>-deploy.tar.gz" "$winStage\tooling-<ver>.sha256" "<ssh_user>@<prod_host>:$remoteDir/"
```

### ۴. ایجاد پوشه امن یکتا، راستی‌آزمایی هر دو هش پیش از اجرا، Dry-Run و نصب تراکنشی
- **محل اجرا:** سرور Production (SSH) | **کاربر:** `root` (از طریق `sudo`) | **نوع:** بررسی هش و `dry-run` فقط‌خواندنی (ایجاد پوشه موقت یکتا بدون `rm -rf`)؛ مرحله `--apply` **تغییردهنده تراکنشی** (فقط پس از تأیید صریح مالک روی خروجی `dry-run`)
- **پیش‌نیاز:** انتقال فایل‌ها در گام ۳، در دست داشتن هر دو هش مستقل `ARCHIVE_SHA` و `MANIFEST_SHA` از گام ۲، و اطمینان از `busy: false` در `rastisi_release.py status`.
- **اهمیت حیاتی هش Archive:** چون خود اسکریپت `install_ops_tooling.py` از داخل همین Archive استخراج و با `root` اجرا می‌شود، مقایسه `ARCHIVE_SHA` **پیش از `tar` و پیش از اجرای Python** الزامی است.
- **معیار موفقیت:** تطابق ۱۰۰٪ هر دو هش، عبور بدون خطای `dry-run`، ثبت `committed` در `--status`، نمایش نسخه هدف در `/usr/local/lib/rastisi/TOOLING_VERSION`، عبور `check-config` و `active` بودن هر سه سرویس.

```bash
VER_TAG="<target-version-tag>"
REMOTE_UPLOAD_DIR="<exact-remote-upload-dir-from-step-3>"
ARCHIVE_SHA="<64-char-archive-sha256-from-independent-machine>"
MANIFEST_SHA="<64-char-manifest-sha256-from-independent-machine>"

# ۱. راستی‌آزمایی هر دو هش پیش از استخراج و پیش از اجرای Python (فقط‌خواندنی)
echo "${ARCHIVE_SHA}  ${REMOTE_UPLOAD_DIR}/rastisi-tooling-${VER_TAG}-deploy.tar.gz" | sha256sum -c -
echo "${MANIFEST_SHA}  ${REMOTE_UPLOAD_DIR}/tooling-${VER_TAG}.sha256" | sha256sum -c -

# ۲. ایجاد پوشه امن و یکتا تحت مالکیت root (بدون rm -rf روی مسیر ثابت)
STAGE_DIR="$(sudo mktemp -d "/root/rastisi-tooling-${VER_TAG}.XXXXXX")"
sudo chmod 700 "$STAGE_DIR"
sudo tar -xzf "${REMOTE_UPLOAD_DIR}/rastisi-tooling-${VER_TAG}-deploy.tar.gz" -C "$STAGE_DIR"
sudo cp -p "${REMOTE_UPLOAD_DIR}/tooling-${VER_TAG}.sha256" "${STAGE_DIR}/tooling.sha256"
sudo chown -R root:root "$STAGE_DIR"
echo "Root stage dir: $STAGE_DIR"

# ۳. اجرای Dry-Run (فقط‌خواندنی — بدون تغییر در /usr/local/lib/rastisi)
sudo python3 "${STAGE_DIR}/deploy/bootstrap/install_ops_tooling.py" \
  --source "$STAGE_DIR" \
  --manifest "${STAGE_DIR}/tooling.sha256" \
  --expect-manifest-sha256 "$MANIFEST_SHA"
```

> **ایست اجباری پیش از نصب (`--apply`):** اگر تطابق `ARCHIVE_SHA`، تطابق `MANIFEST_SHA` یا خروجی `dry-run` در بلوک بالا شکست خورد، **ادامه عملیات مطلقاً ممنوع است**. تنها پس از مشاهده عبور کامل هر دو هش و تأیید صریح مالک روی برنامه تغییرات `dry-run`، بلوک جداگانه زیر را در همان نشست SSH اجرا کنید:

```bash
# ۴. اجرای تراکنشی --apply (تغییردهنده — فقط پس از تأیید صریح مالک روی بلوک بالا)
sudo python3 "${STAGE_DIR}/deploy/bootstrap/install_ops_tooling.py" \
  --source "$STAGE_DIR" \
  --manifest "${STAGE_DIR}/tooling.sha256" \
  --expect-manifest-sha256 "$MANIFEST_SHA" \
  --apply

# ۵. تأیید وضعیت committed، نسخه نصب‌شده، پیکربندی و سرویس‌ها (فقط‌خواندنی)
sudo python3 "${STAGE_DIR}/deploy/bootstrap/install_ops_tooling.py" --status
cat /usr/local/lib/rastisi/TOOLING_VERSION
sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py check-config
systemctl is-active rastisi-rc-20261111.service rastisi-ops-worker.service rastisi-owner-signer.service
```

### ۵. روش بازگردانی تراکنشی Tooling و مرز دقیق آن
- **محل اجرا:** سرور Production (SSH) | **کاربر:** `root` | **نوع:** تغییردهنده تراکنشی (مجاز فقط در صورت شکست نصب، کرش میانی یا نیاز به لغو تراکنش ثبت‌شده با تأیید مالک)
- **مرز دقیق بازگردانی تراکنشی Tooling:** فرمان `--rollback` منحصراً گام‌های ثبت‌شده در Journal همان تراکنش نصب (فایل‌های نصب‌شده در `/usr/local/lib/rastisi/`، اسکریپت‌های بکاپ، واحدهای systemd و پوشش CLI ایجاد/ویرایش‌شده در همان تراکنش) را به وضعیت پیش از نصب برمی‌گرداند؛ **هیچ تغییری در کد برنامه `/srv/rastisi/releases/`، دیتابیس PostgreSQL یا فایل‌های `active.json` ایجاد نمی‌کند**. توجه کنید که مطابق CLI واقعی `install_ops_tooling.py`، اجرای `--rollback` نیازمند همان `--source`، `--manifest` و `--expect-manifest-sha256` است.

```bash
# ابتدا شناسه پوشه تراکنش را از خروجی --status بخوانید (مثلاً آخرین دایرکتوری زیر /var/lib/rastisi-bootstrap/):
sudo python3 "${STAGE_DIR}/deploy/bootstrap/install_ops_tooling.py" --status

# سپس بازگردانی دقیق همان تراکنش (تغییردهنده تراکنشی):
TXN_DIR="/var/lib/rastisi-bootstrap/<TRANSACTION_DIR_FROM_STATUS>"
sudo python3 "${STAGE_DIR}/deploy/bootstrap/install_ops_tooling.py" \
  --rollback "$TXN_DIR" \
  --source "$STAGE_DIR" \
  --manifest "${STAGE_DIR}/tooling.sha256" \
  --expect-manifest-sha256 "$MANIFEST_SHA"
```

---

## بخش L — پیکربندی واقعی سرور و کنترل سلامت

### مسیرهای واقعی Production
| مسیر | مالکیت | نقش |
| --- | --- | --- |
| `/srv/rastisi/` | `rastisi-deploy` | ریشه کل چرخه انتشار کد برنامه |
| `/srv/rastisi/current` | `rastisi-deploy` (Symlink) | پیوند نمادین به پوشه نسخه فعال جاری در `/srv/rastisi/releases/<release_id>` |
| `/srv/rastisi/releases/` | `rastisi-deploy` | پوشه‌های تغییرناپذیر هر نسخه (شامل `app/`، `venv/` و `release-manifest.json`) |
| `/srv/rastisi/state/active.json` | `rastisi-deploy` | رکورد رسمی نسخه فعال (`current`, `previous`, `sha`, `activated_at`, `rollback_safe_to_previous`, `manifest_sha256`) — فاقد فیلد `release_id` یا `previous_release_id` |
| `/srv/rastisi/state/history.jsonl` | `rastisi-deploy` | دفترچه ممیزی پیوسته تمام رویدادهای انتشار، بازگشت و `incident-resolved` |
| `/srv/rastisi/state/INCIDENT` | `rastisi-deploy` | نشانگر وضعیت بحران (در شرایط عادی **نباید وجود داشته باشد**؛ هرگز دستی حذف نشود) |
| `/etc/rastisi/deploy.conf` | `root` | پیکربندی اصلی انتشار (`smoke_host`, `studio_smoke_host`, پورت، قفل و مسیرها) |
| `/etc/rastisi/ops-center.env` | `root` (مجوز محدود) | متغیرهای محیطی مرکز عملیات (`RASTISI_TRUSTED_GITHUB_REPO_ID` و توکن خواندنی GitHub) |
| `/usr/local/lib/rastisi/` | `root` | اسکریپت‌های نصب‌شده Tooling انتشار و فایل `TOOLING_VERSION` |

### تفکیک سرویس‌های راستی‌سی از سرویس‌های نامرتبط
- **سرویس‌های رسمی راستی‌سی (محدوده مجاز پایش):**
  1. `rastisi-rc-20261111.service` — سرویس اصلی وب (Gunicorn)
  2. `rastisi-ops-worker.service` — Worker اجرای صف عملیات مرکز عملیات
  3. `rastisi-owner-signer.service` — سرویس مستقل امضای مجوزهای مالک
- **سرویس‌های نامرتبط (خارج از محدوده — مطلقاً دست‌نخورده):** `rasti.service` و هر سرویس، دیتابیس یا فایل متعلق به **RASTISERVICE**. **هیچ دستور عمومی برای توقف یا Restart تمام سرویس‌های سرور مجاز نیست.**

### بسته فرمان‌های فقط‌خواندنی کنترل سلامت کامل سرور (شامل Studio Smoke، Smoke کامل و بررسی Migration)
- **محل اجرا:** سرور Production (SSH) | **کاربر:** `root` (خواندن تنظیمات و فراخوانی کنترل‌های فقط‌خواندنی با `rastisi-deploy` / `rastisi`) | **نوع:** فقط‌خواندنی (بدون اثر جانبی)
- **پیش‌نیاز:** خوانایی `/srv/rastisi/state/active.json` و `/etc/rastisi/deploy.conf` (نیازی به نصب `jq` نیست؛ استخراج با Python استاندارد انجام می‌شود و هیچ رمز/Secret چاپ نمی‌شود).
- **معیار موفقیت:** نمایش نسخه Tooling در `/usr/local/lib/rastisi/TOOLING_VERSION`، تطابق `current` با `active.json["current"]`، `busy: false`، `incident: null`، وضعیت `active` برای هر سه سرویس اصلی، و خروجی `"ok": true` برای `check-config`، `studio-host-check`، `smoke --expect-release` و `migrate-plan`.

```bash
echo "=== Tooling Version ==="
cat /usr/local/lib/rastisi/TOOLING_VERSION

echo "=== Release Engine Status ==="
sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py status

echo "=== Active Symlink & Record (active.json: current, previous, sha) ==="
readlink -f /srv/rastisi/current
python3 - << 'PY'
import json
d = json.load(open("/srv/rastisi/state/active.json"))
print(json.dumps({"current": d.get("current"), "previous": d.get("previous"), "sha": d.get("sha")}, indent=2))
PY

echo "=== Core Services ==="
systemctl is-active rastisi-rc-20261111.service rastisi-ops-worker.service rastisi-owner-signer.service

echo "=== Safe Variable Extraction (from active.json & /etc/rastisi/deploy.conf) ==="
eval "$(python3 - << 'PY'
import json, shlex
active = json.load(open("/srv/rastisi/state/active.json"))
cfg = {}
with open("/etc/rastisi/deploy.conf") as fh:
    for line in fh:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
port = cfg.get("port", "18082")
vals = {
    "RELEASE_ID": active.get("current", ""),
    "SMOKE_BASE_URL": cfg.get("smoke_base_url") or f"http://127.0.0.1:{port}",
    "SMOKE_HOST": cfg.get("smoke_host", ""),
    "STUDIO_SMOKE_HOST": cfg.get("studio_smoke_host", ""),
    "APP_ENV_FILE": cfg.get("env_file", ""),
}
for k, v in vals.items():
    print(f"{k}={shlex.quote(v)}")
PY
)"

echo "=== Config, Studio Host Check & Full Smoke (Read-Only) ==="
sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py check-config

sudo -u rastisi-deploy sudo -n -u rastisi /usr/bin/python3 \
  /usr/local/lib/rastisi/rastisi_app_task.py studio-host-check \
  --release "$RELEASE_ID" \
  --base-url "$SMOKE_BASE_URL" \
  --host "$SMOKE_HOST" \
  --studio-host "$STUDIO_SMOKE_HOST"

sudo -u rastisi-deploy sudo -n -u rastisi /usr/bin/python3 \
  /usr/local/lib/rastisi/rastisi_app_task.py smoke \
  --release "$RELEASE_ID" \
  --base-url "$SMOKE_BASE_URL" \
  --host "$SMOKE_HOST" \
  --expect-release "$RELEASE_ID"

echo "=== Safe Migration Status Check (Read-Only, using real app environment) ==="
# روش استاندارد اول (توصیه‌شده — بدون دسترسی مستقیم به فایل env):
sudo -u rastisi-deploy sudo -n -u rastisi /usr/bin/python3 \
  /usr/local/lib/rastisi/rastisi_app_task.py migrate-plan --release "$RELEASE_ID"

# روش جایگزین در صورت نیاز به فهرست کامل showmigrations (با بارگذاری دقیق env_file واقعی و کاربر rastisi):
sudo -u rastisi bash -lc 'set -a && source "$1" && set +a && /srv/rastisi/current/venv/bin/python /srv/rastisi/current/app/manage.py showmigrations --plan' _ "$APP_ENV_FILE"
```

---

## بخش M — الزامات امنیتی و محدودیت‌های شناخته‌شده

این موارد باید به‌طور دوره‌ای پایش شوند (و بدون مجوز صریح مالک در کد یا تنظیمات تغییر داده نشوند):

1. **محدودیت ابطال خودکار تأیید مالک روی همان `HEAD` و حذف `issue_comment`:** به دلیل مسدود بودن رویداد `issue_comment` توسط سیاست GitHub مخزن، این تریگر از `.github/workflows/ci-policy-source.yml` حذف شده و برای پرهیز از افزودن مسیر اعتماد جدید، هیچ `workflow_dispatch` نیز اضافه نشده است. در نتیجه ویرایش یا حذف کامنت تأیید مالک، وضعیت `success` قبلی همان SHA را به‌طور خودکار باطل نمی‌کند؛ مالک باید بلافاصله پیش از Merge با روش رسمی `gh run rerun <RUN_ID> --failed` (یا `--job <JOB_ID>`) ارزیابی را تکرار کند.
2. **استثنای موقت ممیزی وابستگی Pillow (`CVE-2026-137940`):** در `tools/ci/audit_exceptions.json` یک استثنای موقت صرفاً برای `pillow==13.0.0` و `CVE-2026-137940` با `reviewed_at: 2026-12-22`، **تاریخ انقضای `2027-01-09`** و `auto_renew: false` ثبت شده است (زیرا `PIL.ImageMath` در کد و وابستگی‌ها استفاده نمی‌شود و تمام اعتبارسنجی‌های آپلود، فرمت `TIFF` را رد می‌کنند). به محض انتشار نسخه رسمی **`Pillow 13.1.0`** (برنامه‌ریزی‌شده برای `2027-01-02`)، **ارتقای قفل وابستگی و حذف این استثنا الزامی است**؛ پس از `2027-01-09` CI به‌صورت خودکار fail می‌شود.
3. **تنظیم `SECURE_HSTS_SECONDS`:** در `shop_core/settings.py` مقدار پیش‌فرض `DJANGO_SECURE_HSTS_SECONDS` برابر `0` است (در حالی که `tools/ci/prod_config_check.py` آن را با `3600` آزمون می‌کند). پیش از فعال‌سازی HSTS طولانی‌مدت در Production، اطمینان از پوشش کامل TLS روی تمام دامنه‌ها و ساب‌دامنه‌های مستاجران الزامی است.
4. **محدودیت تضمین عدم قطعی (Availability):** سامانه از یک نمونه Gunicorn (`rastisi-rc-20261111.service`) استفاده می‌کند؛ هنگام ریستارت برای تعویض نسخه، امکان وقفه کوتاه لحظه‌ای وجود دارد و معماری Blue/Green پیاده‌سازی نشده است.
5. **محدودیت Smoke Test غیرمخرب:** Smoke Test (`rastisi_smoke.py` و `30-studio-v4.py`) صرفاً بررسی‌های فقط‌خواندنی (شامل سلامت صفحات عمومی و پاسخ HTTP 302 مسیر احراز هویت استودیو روی `studio_smoke_host`) را اجرا می‌کند و جایگزین آزمون عملکردی کاربر واردشده (مثلاً پرداخت واقعی یا ویرایش تعاملی استودیو) نیست.

---

## بخش N — چک‌لیست‌های آماده استفاده

### ۱. چک‌لیست توسعه‌دهنده / ایجنت
- [ ] دریافت آخرین `origin/main` و ساخت شاخه مستقل (هرگز روی `main` یا سرور مستقیم کار نشده)
- [ ] رعایت محدوده دقیق و دست‌نزدن به RASTISERVICE / `rasti.service`
- [ ] اجرای تست‌های هدفمند محلی و `git diff --check` بدون خطا
- [ ] نبود هیچ رمز، توکن، کلید خصوصی یا داده مشتری در تغییرات
- [ ] ایجاد Draft PR با شرح دقیق تغییرات و شواهد تست

### ۲. چک‌لیست قبل از Merge
- [ ] بررسی و بازبینی مستقل کد و تست‌ها و برآورده شدن تمام شرایط Ruleset و Review
- [ ] سبز شدن تمامی jobهای الزامی `ci.yml` روی آخرین SHA (`$prHeadSha`)
- [ ] در صورت تغییر فایل‌های سیاست CI/انتشار: ثبت تأیید دقیق `HEAD`، یافتن Job دقیق `CI Policy Source Review` و بازاجرای آن (`gh run rerun --job`) **بلافاصله پیش از Merge**
- [ ] خروج از Draft (`gh pr ready`) و ادغام کنترل‌شده با `--match-head-commit "$prHeadSha"`
- [ ] بررسی سطح Migration (اطمینان از `NONE` یا `ADDITIVE` برای انتشار آنلاین)

### ۳. چک‌لیست ساخت Release Candidate
- [ ] خواندن `$sourceSha` واقعی از `/srv/rastisi/state/active.json` روی سرور (`current`, `previous`, `sha`)
- [ ] خواندن `$targetSha` واقعی از `main` در GitHub و تأیید وضعیت `ahead`
- [ ] تأیید موفقیت CI معتبر **روی شاخه `main`** برای همان `$targetSha`
- [ ] اجرای `release-candidate.yml` و انتخاب قطعی همان Run (`workflow_dispatch` + `main` + `$targetSha` — بدون اتکا به `--limit 1`)
- [ ] تطبیق Repository، Workflow، Run ID، شاخه `main`، `$targetSha`، `from_sha` داخل `candidate.json`، هر دو Artifact و `conclusion == "success"`

### ۴. چک‌لیست قبل از انتشار Production
- [ ] `busy: false`، `in_progress: null` و `incident: null` در خروجی `rastisi_release.py status`
- [ ] کشف کاندید در `/ops/releases/` و تطابق Source SHA، Target SHA، Artifact SHA-256 و CI Run ID
- [ ] تکمیل موفق `مرحله‌بندی بسته (Stage)` و ثبت `release_id`
- [ ] سبز بودن تمام **۷ گیت پیش‌نیاز** (از جمله پشتیبان تازه، `restore-drill` موفق روی `scratch` و `repo_identity`) و آماده بودن گیت ۸ (`owner_approval`)

### ۵. چک‌لیست تأیید مالک
- [ ] بازخوانی مجدد SHA فعلی `main` و SHA فعال Production درست پیش از آغاز تأیید مالک
- [ ] آغاز درخواست از تب `تأیید از طریق سرور (SSH)` در صفحه جزئیات کاندید
- [ ] اجرای `sudo /usr/local/bin/rastisi-ops issue-code -- '<REQUEST_ID>'` روی سرور با `root`
- [ ] تطبیق دقیق `target_sha`، `source_sha`، `release_id`، `ci_run_id` و `backup_set_id` پیش از صدور کد
- [ ] وارد کردن کد ۸ رقمی در پنل و کلیک `تأیید کد و ادامه انتشار`

### ۶. چک‌لیست پس از انتشار
- [ ] موفقیت کامل Smoke Test (میزبان عمومی + میزبان استودیو) در لاگ عملیات
- [ ] مقایسه جداگانه `active.json["sha"]` با `$targetSha` و آخرین `HEAD` شاخه `main`، و تطابق `readlink -f /srv/rastisi/current` با `active.json["current"]`
- [ ] وضعیت `active` برای هر سه سرویس `rastisi-rc-20261111.service`، `rastisi-ops-worker.service` و `rastisi-owner-signer.service`
- [ ] وضعیت `busy: false`، `in_progress: null`، `incident: null` و `rollback_safe_to_previous: true`
- [ ] ثبت سابقه انتشار در `docs/PROJECT_STATUS.md` **از طریق شاخه و PR جداگانه** (هرگز مستقیم روی `main` کامیت نشود؛ ادغام مستندات نیازمند انتشار فوری برنامه نیست)

### ۷. چک‌لیست بازیابی بحران (`INCIDENT`)
- [ ] توقف کامل هرگونه انتشار یا بازگشت جدید و **خودداری مطلق از حذف دستی `INCIDENT` یا `deploy.lock`** (و عدم استفاده از `release.yml` برای دورزدن آن)
- [ ] بررسی `cat /srv/rastisi/state/INCIDENT`، `history.jsonl`، لاگ سرویس وب و نبود عملیات/پردازه ناتمام
- [ ] بررسی تطابق `current` با `active.json["current"]` و سازگاری دیتابیس (`migrate-plan` یا `showmigrations --plan` با بارگذاری `env_file` واقعی و کاربر `rastisi`)
- [ ] اجرای کامل فقط‌خواندنی `check-config`، `studio-host-check` (با تمام پارامترها و کاربر `rastisi`) و `smoke --expect-release "$RELEASE_ID"`
- [ ] پس از اثبات کامل سلامت، اجرای `sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py resolve --note "..."`

### ۸. چک‌لیست تغییر Repository
- [ ] اطمینان از نبود عملیات `Stage`/`Activate`/`Rollback` در صف یا در حال اجرا
- [ ] تأیید شناسه عددی و اشتراک تاریخچه `active_sha...main` در مخزن مقصد (در صورت نبود، توقف)
- [ ] پشتیبان‌گیری زمان‌دار از `/etc/rastisi/ops-center.env` (مجوز `0600`) پیش از ویرایش
- [ ] تنظیم توکن صرفاً خواندنی `RASTISI_GITHUB_TOKEN` (`Contents: Read`, `Actions: Read` — الزامی برای هر دو مخزن عمومی و خصوصی) و در تغییر شناسه، به‌روزرسانی `RASTISI_TRUSTED_GITHUB_REPO_ID` توسط `root` و ریستارت **فقط** سرویس وب و Worker
- [ ] ثبت مخزن جدید در `/ops/automation/` (`ci_repo_slug` + `فقط ذخیره تنظیمات` و در تغییر شناسه با تأیید صریح مالک) و ساخت کاندید تازه از مخزن جدید

### ۹. چک‌لیست ارتقای Tooling
- [ ] تأیید اینکه واقعاً `deploy/` تغییر کرده و نسخه `TOOLING_VERSION` ارتقا یافته است
- [ ] ساخت Archive محدود به `deploy/` و Manifest مستقل در پوشه یکتا (`mktemp -d`) خارج از سرور Production و یادداشت کردن **هر دو هش** (`ARCHIVE_SHA` و `MANIFEST_SHA`)
- [ ] انتقال فایل‌ها با `scp`، راستی‌آزمایی **هر دو هش** پیش از استخراج و پیش از اجرای Python، و استخراج در پوشه یکتای `root`-owned (`sudo mktemp -d` + `chmod 700` بدون `rm -rf`)
- [ ] اجرای کامل `dry-run`، دریافت تأیید صریح مالک و سپس اجرای `--apply`
- [ ] تأیید وضعیت `committed` در `--status`، تطابق `/usr/local/lib/rastisi/TOOLING_VERSION`، عبور `check-config` و `active` بودن هر سه سرویس اصلی بدون دست‌زدن به `rasti.service`


---

## پیوست: انتشار یکپارچه از داخل پنل وب (`ReleaseBuildRequest`)

برای انتشارهای روزمره پس از مرج PR به `main`، دیگر نیازی به اجرای دستی `gh workflow run` یا وارد کردن دستی SHA نیست. بخش **ساخت و آماده‌سازی بسته نسخه جدید** در `/platform-admin/ops/releases/` از مدل پایدار `ReleaseBuildRequest` و فایل ایزوله اجراکننده `/etc/rastisi/ops-dispatch.env` (جدا از محیط وب) برای ارسال یکتا به `.github/workflows/release-candidate.yml` و راستی‌آزمایی مستقل شواهد استفاده می‌کند. جزئیات کامل گام‌به‌گام و جدول بازیابی در [UPDATE_RUNBOOK_FA.md](UPDATE_RUNBOOK_FA.md) و تنظیم توکن در [OPS_CENTER_BOOTSTRAP.md](OPS_CENTER_BOOTSTRAP.md) آمده است.
---

## پیوست ۲: حالت بسته انتشار قابل‌حمل و امضاشده (`portable_bundle`)

برای استقلال کامل سرور از GitHub و پشتیبانی از مخزن خصوصی و تغییر نام مخزن (برمبنای شناسه عددی `1458492043`)، حالت `RASTISI_RELEASE_SOURCE_PROFILE=portable_bundle` اضافه شده است. بسته `portable-bundle-<sha>.zip` پس از عبور کامل `plan -> build -> ci` در Job نهایی `finalize-portable-receipt` با کلید نامتقارن Ed25519 امضا شده و از طریق لپ‌تاپ مالک (`tools/portable_release/`) یا بارگذاری مستقیم وب به سرور منتقل می‌شود. تمام ۷ گیت امنیتی و تأیید مستقل SSH مالک (Schema v2 مقید به `receipt_sha256` و `repository_id`) بدون تغییر حفظ شده‌اند. جزئیات کامل در [PORTABLE_RELEASE_BUNDLE_FA.md](PORTABLE_RELEASE_BUNDLE_FA.md) و [PORTABLE_RELEASE_BUNDLE_ADR.md](PORTABLE_RELEASE_BUNDLE_ADR.md).
