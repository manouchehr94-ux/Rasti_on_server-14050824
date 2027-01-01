# وضعیت جاری RastiSi — گزارش انتقال

## 2027-01-01 — V21 exact content REVIEW historical carry-forward (candidate)

- Base `eb2d5d69ccb351dc8866f8e34d4edd4ece07f07c`, tree `4f8cc491da937957f9f022aa355535e8e02742a9`; V20 owner-approved PR #86 merged; main CI 53134993860 and offline package CI 53135416170 succeeded. Owner-provided server evidence confirmed V20 tooling installed and V20 application candidate staged, but active application remains the prior source. No maintenance fence or migration initiated by this change.
- New tooling `21-unified-release-review-carry-forward` is a narrowly pinned non-financial REVIEW scope, separate from the existing DESTRUCTIVE cart/store scope. Requires exact source, ordered four-migration plan, identical complete reviewed V20 production application file map with the one V21 version-test assertion updated (the build includes that test module), and dependency lock, manifest identity and integrity verification, unchanged historical payment snapshots, independent recovery witness and explicit owner approval. No payment state, application runtime, migration, online guard or CI policy change. Targeted unit verification and official FULL CI/new exact-head review remain mandatory. New candidate artifact/host inventory/backup and restore evidence must be built and independently reviewed before activation. No approval or production change from this PR.

## 2026-12-31 — PR #84 / Q9: official CI follow-up (candidate)

- PR #84 head `9b8db39d77500b5db59a94704f5438a7bba11f9d`, main `ddd030bc05768da246ddaa1ca3e67663817a719c`. Official run 52991475324 passed native Windows, static core, PostgreSQL migration/security/finance, fast, content, commerce and release rehearsal; storefront three shards, dashboard and browser regression failed.
- Correct old section-scoped slide fixture/lookup assertions to exercise the canonical live content-set and actual adopt endpoint; preserve shared originals, ordering, destination transition validation and duplicate asset identity. Update strict capability/CSS/navigation and content-hash asset expectations to reflect the shipped Q9 contracts. No CI thresholds, policy rules, migration guards or test registries weakened.
- Remove unnecessary layout lookups from static image guides (logo/favicon); add query-free guide regression. The existing dashboard query ceiling is unchanged. Add banner resize preservation test. Local 27 focused non-DB tests and direct CSS assertion passed; targeted DB tests and official CI on the revised head remain required. Local Chromium unavailable; use official browser gate.
- Migration classification remains REVIEW / forward-only; retain offline release, backup/recovery, exact-head owner policy confirmation and approval as merge/release prerequisites. No merge/deploy performed. Popup campaigns are a separate feature, not part of this PR.

## 2026-12-29 — اصلاح مشاهده زنده مرکز عملیات (پیشنهاد، هنوز منتشر نشده)

- شاخه `fix/ops-release-live-progress` بر مبنای `69620fde6ec682d74ec0220517e13a5423a0b0ab`: درصد ثابت صف/claim حذف و مشاهده مرحله واقعی با داده محدود و claim-bound در `steps_json` ثبت می‌شود. هیچ migration یا مجوز جدیدی اضافه نشده است.
- پیشنهاد tooling `18-ops-live-progress-observation` فقط رخدادهای ثابت مشاهده‌ای برای backup/stage/activation/rollback اضافه می‌کند؛ منطق گیت، شواهد نتیجه، قرارداد follow و مجوز مالک مستقل تغییر نکرده است. نصب tooling مستقل و بازبینی حساس الزامی است.
- این تغییر پیش‌نویس برای بازبینی است؛ موفقیت CI، تست محیط ایزوله، بررسی مستقل و پذیرش مالک هنوز شرط پیش از merge و انتشار است. هیچ اقدامی روی Production انجام نشده است.
- بازبینی مستقل پس از CI سبز اولیه (۲۱ job روی `02ef3a398753675ddf4605aeaf67247005ddfe48`) دو ایراد یافت: ثبت هم‌زمان در دیتابیس می‌توانست مهلت موتور را بی‌اثر کند و خطای خروجی marker می‌توانست مسیر recovery را قطع کند. اصلاح: ثبت ناهم‌زمان با snapshot محدود، مهلت کوتاه قفل/statement در PostgreSQL، تطبیق claim و snapshot، و حفاظت خطای marker. گزارش دوباره بازبینی مستقل روی diff اصلاحی مانع جدیدی نیافت. ۷ تست مشاهده زنده، ۱۳ تست ایمنی release و ۲۰ تست ایمنی backup محلی موفق؛ CI روی SHA اصلاحی و رفتار واقعی PostgreSQL/Production هنوز باید احراز شود. هیچ تأیید مالک یا مجوز انتشار از این نتایج استنباط نمی‌شود.

- پیگیری CI روی `eeca323c73cb8ecdf82a68527e7a592fbe7ff5e2` (run 52545183749): ۲۲۹۸ تست Fast SQLite، ۲ شکست واقعی در `ProductionDefectClosureRegressionTests` (قفل جدول SQLite shared-cache در ثبت وضعیت، و تغییر ناخواسته blocked به failed). لاگ artifact 18154409044 بررسی شد؛ هیچ گیت یا assertion امنیتی حذف نشده است. فقط SQLite حافظه‌ای از اتصال همان اجراکننده برای ثبت مرحله استفاده می‌کند (بدون I/O دیسک یا شبکه، قفل shared-cache بلافاصله خطا می‌دهد)؛ PostgreSQL و SQLite فایل‌محور همچنان از writer غیرهم‌زمان استفاده می‌کنند. آزمون مسدود ماندن فعال‌سازی بدون approval و ثبت هشدار واقعی اضافه شد؛ تست asynchronous نیز منتظر commit واقعی قبل از خواندن می‌ماند. ۸/۸ تست مشاهده زنده در هر یک از SQLite حافظه‌ای و فایل‌محور موفق (بدون اجرای migration در تست هدفمند محلی). دو تست مالک که در CI شکست خورده‌اند نیازمند اجرای مجدد CI روی SHA اصلاحی‌اند؛ AF_UNIX در محیط محلی مجاز نبود. هیچ merge یا deploy انجام نشده است.

## 2026-12-29 — راهنمای جامع انتشار V17 و ثبت شواهد عملیاتی

- PR #76 در `c6c1fd4b458463348762a4bf23071c08e35823a6` ادغام شد. طبق خروجی‌های ارائه‌شده توسط مالک، نصب مستقل tooling `17-offline-release-preflight-reliability` با manifest `39927c7e31beb9de6157b2cb1bfb94ec2aa04e6c5898029b7cb56f739358b8bc` موفق بود و lock و نسخه فعال در نصب تغییر نکردند. کاندید آنلاین [52472383304](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52472383304) با سطح NONE و 22/22 job موفق، stage `20261229T075722Z-c6c1fd4b4584`، backup/restore `20261229T075500Z-a30a775b5c06` و فعال‌سازی موفق در پنل گزارش شدند. این snapshot تاریخی است، نه استعلام زنده.
- راهنمای جاری [UPDATE_RUNBOOK_FA.md](deployment/UPDATE_RUNBOOK_FA.md) مسیرهای به‌روزرسانی آنلاین/آفلاین، ابزار، تغییر repo، recovery، جدول خطاها، حادثه و محدودیت‌های V17، معیار ۱۰ ثانیه و چک‌لیست پذیرش را یکجا مستند می‌کند. آزمون خارجی قبلی دقیقاً زیر ۱۰ ثانیه را اثبات نکرد؛ تمرین کامل destructive در محیط ایزوله پیش از پنجره بعدی لازم است. مسئله UI progress و request ID شروع‌شونده با dash نیازمند کار جداگانه است.
- این تغییر صرفاً مستندات است. شاخه و PR مستقل به منظور بازبینی و CI؛ هیچ تغییر Production یا اجرای آزمون زنده به وسیله این PR مجاز/انجام‌شده نیست. وضعیت GitHub و CI را از خود PR بخوانید.

## 2026-12-28 — Offline release: carry forward historical subscription attempts

- Proposed tooling 16 adds an explicit, independently reviewed and hash-bound carry-forward policy for old Zibal attempts on fully paid invoices. Provider outcomes remain unknown; no payment is deleted, expired, fabricated or changed and no new provider call is made by release tooling.
- PostgreSQL observer fingerprints the attempt, invoice and successful siblings; new/changed attempts, unreviewed recovery, open invoices, other payment activity and non-cart/store migration scopes still refuse. A durable recovery handoff is written before the resume permit. Existing fencing, final backup/restore, exact artifact CI and owner approval remain mandatory.
- This is a conservative first scope, not a general exemption for busy commerce databases. Independent review, PostgreSQL integration and required GitHub CI, exact-HEAD policy approval and merge are required before installing/deploying. No production change authorized by this entry.

## 2026-12-28 — Offline cloud candidate: live API run-name compatibility

- PR #73 merged at `4c64df690a5fdb7ff0e7a40e1c491f6607b524c8`; GitHub cloud run `52250610875` succeeded (21 jobs). First host fetch refused because GitHub returned the exact SHA-bearing run-name in both `name` and `display_title`, whereas the helper expected a static `name`.
- `hotfix/offline-cloud-run-name` changes the standalone fetch helper to accept only the two exact valid name forms, retaining the exact path, display title, SHA, repository, branch, successful CI, artifact, digest and source/main checks. The new regression reproduced the refusal before the fix; all 21 focused offline candidate tests passed after it.
- No application, migration, installed tooling or production state change. Draft PR, independent review, required CI, owner approval and merge are required. A fresh exact merged-main cloud build and real host fetch remain pending; old artifact cannot be deployed as a newer main SHA.

## PR #51 — آزمون اتصال و تداوم سرویس روی پایهٔ `046b254`

تأیید ناحیه و برنامهٔ DNS توسط مالک، اجرای محدود کارشناس و تطبیق نتیجهٔ مبهم از پنل اضافه شد. هیچ اتصال زنده‌ای ثبت نشده است.
در تمرین محلی PostgreSQL با N-1، یک درخواست از ۲۳۲ درخواست هنگام مهاجرت درجا به مهلت ۱۰ ثانیه رسید. آزمایش خواندن از دو نسخهٔ جدا در ۱۷۶ درخواست خطا نداشت، ولی همگام‌سازی نوشتن سفارش‌ها را اثبات نمی‌کند.
طبقه‌بندی DESTRUCTIVE و توقف انتشار برقرار است. حد ۵۰ میلی‌ثانیه تغییر نکرده و شکست قبلی ۵۶٫۴۳۴ میلی‌ثانیه همچنان ثبت است. پذیرش Windows، بررسی مستقل و تأیید مالک باقی است.

## PR #51 — اصلاح محلی تاریخچهٔ مالکیت دامنه، در انتظار ارزیابی انتشار

گزینهٔ A با یکتایی سراسری hostname و دوره‌ها و رویدادهای مستقل پیاده‌سازی شد. وضعیت اعمال 0029 در همهٔ محیط‌ها احراز نشده است. مهاجرت قبلی تغییر نکرد. مسیر اصلاحی 0030 تا 0035 به پنجرهٔ نگهداری نیاز دارد. بازگشت برنامه با حفظ دیتابیس جدید و توقف تغییرات دامنه انجام می‌شود. بازگشت خودکار شِمای دارای تاریخچه مجاز نیست. جزئیات در `docs/domains/OWNERSHIP_HISTORY.md` آمده است. این تغییر محلی به معنی انتشار یا تأیید آمادگی تولید نیست.
بازبینی G04 تا G07 روی پایهٔ `52a634ae67c147b19e0a2a3a2e1a99655e2e74db` شامل آزمون منفی تأیید مالک برای جایگزینی DNS، الزام شواهد اتصال واقعی، کنترل نسل پایش و منع قطع دامنه اصلی بدون جایگزین است. شش آزمون هدفمند پس از اصلاح گذشت. پذیرش Windows، CI روی SHA نهایی، تمرین Clone و مجوز انتشار همچنان در انتظارند. اجرای زندهٔ خودکار ارائه‌دهندگان غیرفعال است.


## 2026-12-23 — Mission 01: زیرساخت پیش‌نمایش و مقایسه هم‌زمان پنل مدیریت فروشگاه (`ui/store-admin-redesign`) — نسخه ۳ (G01–G04)

- **شاخه و SHA مبنا:** `ui/store-admin-redesign` روی مبنای دقیق `ad8188fb75f544b2848ff8319be905d59cce3629` (تحویل به‌صورت فایل Patch جایگزین `mission01-store-admin-preview-v3.patch`؛ بدون تغییر در کد برنامه، ابزارهای قبلی، `main`، Production، `RASTISERVICE`، موتور Studio V4 یا شاخه `kiro/custom-domain-management-center`).
- **اصلاحات هدفمند V3 (G01–G04) بر بستر F01–F08:**
  - **G01:** اصلاح Reset برای آرشیو کامل داده و Media در `backups/reset-archives/reset-<timestamp>-<id>/` بدون حذف هیچ بکاپ قبلی + بررسی بازگشتی Junction/ReparsePoint روی تمام فرزندان پیش از عملیات + الزام Marker اختصاصی `.rastisi-store-admin-venv` پیش از `-ForceRecreateVenv`.
  - **G02:** پشتیبانی از تفاوت PID launcher venv ویندوز با PID واقعی سرور Python (`Test-IsDescendantProcess` + ذخیره `launcher_pid` و هویت کامل سرور واقعی در `pid.json`) + تطبیق واقعی `Role`، `ExpectedScriptPath` و `StateDir` با `pid.json` + بازگشت امن (`Stop`) نمونه `main` و گزارش صریح وضعیت آن در صورت شکست راه‌اندازی `development`.
  - **G03:** ثابت نگه داشتن SHA زمان آغاز فرآیند در `X-RastiSi-Preview-SHA` + محاسبه `worktree_fingerprint` محتوای فایل‌های Dirty برای کشف تغییر فایل حتی در Worktree از قبل Dirty + گزارش صریح `STALE` / `RESTART_REQUIRED` + حذف کامل فراخوانی Git در درخواست‌های Static/Media.
  - **G04:** اعتبارسنجی صریح نام شاخه‌های `main` و `ui/store-admin-redesign` + استنتاج پویا `WorkspaceRoot` از `$PSScriptRoot` (حذف پیش‌فرض ثابت `C:\Users\hp`) + اعتبارسنجی loopback بودن نتیجه واقعی DNS در socket guard (بلاک پاسخ غیر-loopback حتی برای `localhost`) + توقف زودهنگام `store_admin_audit.py` با گزارش `NOT_COMPARABLE` پیش از ایجاد نشست یا باز کردن مرورگر هنگام Drift اولیه داده.
- **شواهد بررسی‌شده در محیط لینوکس (Gemini Web Sandbox):** ۱۹/۱۹ تست واحد و یکپارچه (`test_store_admin_preview.py`) موفق، AST هر ۴ فایل پایتون معتبر، `Invoke-StoreAdminPreview.ps1` تماماً ASCII، و `git apply --check` روی Worktree پاک `ad8188fb75f544b2848ff8319be905d59cce3629` موفق.
- **موارد `NOT_RUN` / باز:** اجرای واقعی `Invoke-StoreAdminPreview.ps1` روی Windows PowerShell (5.1 و 7+، Python 3.12.10) روی لپ‌تاپ مالک (شامل بررسی زنده launcher/child PID در venv ویندوز، Junction ویندوز و CIM)، اجرای زنده اسکرین‌شات Playwright در مرورگر محلی ویندوز (در سندباکس توسط سیاست Chromium `ERR_BLOCKED_BY_ADMINISTRATOR` مسدود است)، CI گیت‌هاب، بازبینی مستقل ChatGPT و پذیرش مالک.
## 2026-12-22 — تکمیل مرحله دوم سیستم انتشار (PR #69 و PR #70)، انتشار موفق Production و تکمیل مستندات عملیاتی

- **وضعیت تأییدشده `main` و Production:** مخزن `manouchehr94-ux/Rasti_on_server-14050824` (شناسه پایدار `1458492043`) با SHA دقیق `c4073b7319507833c7a6c32f46ffce2d13d6f235`، نسخه فعال ابزار انتشار `14-studio-smoke-host-isolation`، شناسه نسخه فعال `20261222T095550Z-c4073b731950` (نسخه قبلی: `20261221T090517Z-8bebd7c4ed8b`).
- **شواهد انتشار واقعی (`2026-12-22 10:00:23 UTC`):** Release Candidate شماره `51018140834` با نتیجه CI برابر `22/22 successful` و پشتیبان تأییدشده `20261222T095613Z-0fb8a734a59b`. وضعیت نهایی موتور انتشار: `busy: false`، `in_progress: null`، `incident: null`، `rollback_safe_to_previous: true`، و هر سه سرویس اصلی (`rastisi-rc-20261111.service`، `rastisi-ops-worker.service`، `rastisi-owner-signer.service`) `active`.
- **تکمیل مستندات خودبسنده (Documentation Only):** [OPS_CENTER_BOOTSTRAP.md](deployment/OPS_CENTER_BOOTSTRAP.md) به نقطه ورود رسمی تبدیل شد، [RELEASE_GUIDE_FA.md](deployment/RELEASE_GUIDE_FA.md) با تمام بخش‌های A تا N (شامل ۲۵ گام انتشار روزمره، ۸ حالت تغییر مخزن، ۸ گیت امنیتی (۷ گیت پیش‌نیاز + گیت مستقل `owner_approval`)، ۲۳ سناریوی خطا و بازیابی، مطالعه موردی v13→v14، ارتقای Tooling و ۹ چک‌لیست) تکمیل شد، و تضادهای تاریخی در `README.md`، `AGENTS.md`، `RELEASE_PIPELINE.md`، `BACKUP_AND_RECOVERY.md` و `RELEASE_WORKFLOW.md` برطرف گردید.
- **موارد نگهداری باز (بدون تغییر کد در این مرحله):** پیگیری ارتقای `Pillow>=13.1.0` و حذف استثنای موقت `CVE-2026-137940` از `tools/ci/audit_exceptions.json` پیش از انقضای `2027-01-09`؛ و رعایت الزام بازارزیابی `CI Policy Source Review` با `gh run rerun` بلافاصله پیش از Merge در PRهای حساس.

## 2026-12-17 — PR #40 Owner QA Repair Batch (B01-01, A05-02, A05-01, A01-01..04, A03-01, A05-03) + R01–R09 Consolidation

- **Owner QA Repairs (9/9) + R01–R06:** Isolated Platform Master Studio and Template Factory strictly to `platformadmins.rastisi.localhost` backed by the sealed internal platform store; removed Master UI/endpoints from merchant hosts; preserved pre-upgrade `PLATFORM` template media compatibility with strict tenant isolation; normalized dirty-state parity between Hub and Studio summary; fixed Persian Vazirmatn typography, collection public storefront URLs, product discount strikethrough rules, collections new button HTML, and 10-tab store navigation.
- **R07 (Historical Master Deletion Safety):** Added `migrate_platform_master_templates_off_store` (atomic media cloning, ID remapping across draft/undo/redo/releases, fail-closed on missing media or platform store collision), `pre_delete` `ProtectedError` guard on `Store` for any direct `store.delete()` with `PLATFORM` templates or on the internal platform store, and pre-purge ownership transition + audit logging in `purge_due_stores`.
- **R08 (Browser Regression Compatibility):** Updated existing Master/Gallery/Visual-baseline browser tests in `test_engine_parity_browser.py` for the independent Platform Admin host (`platformadmins.rastisi.localhost`), added `product_slot` mutation support in `_set_product_binding`, enabled portable product-slot gallery preview & zero-product Platform Admin V4 JSON import, and verified 12/12 live Chromium Master/Gallery/Visual tests + 15/15 `test_pr40_owner_qa_repair_batch` + 17/17 `test_deletion_service` + 5/5 `test_master_registered_templates` with clean `git diff --check` and unchanged V4 reference HTML (`df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`).
- **R09 (Windows Preview Preservation):** Preserved existing isolated `runserver` workflow, `preview.sqlite3`, fixed test accounts, venv, and media with mandatory `--state` guidance. Owner functional and visual acceptance remains mandatory before merge or deployment.

## 2026-12-14 — PR #40 Mission 6 product discounts and collections

- Product CSV, legacy XLSX, and the dashboard’s default workbook accept `discount_percent`, `discount_starts_at`, and `discount_ends_at` on the existing preview and execution path. Blank cells preserve the stored values. Zero percent clears the discount and both timestamps. Enter `clear` in one date column to clear that bound alone. Dates use Gregorian ISO 8601. Include an explicit offset when possible. Dates without an offset use the configured Django time zone, Asia/Tehran by default. In the default workbook, the price column is the base price for simple products and the final price for variants. Existing workbooks remain readable.
- Collection creation in Customer Studio uses the existing collection records and ordered memberships. Product search and creation require collection management permission, and a cross-store product selection rejects the entire create. The section settings save, history, and publication still use the existing R4 mutation path. Dashboard creation leads to product selection, with pricing and SEO in the advanced details.
- The existing Windows launcher can opt into `-Offline -MasterStudio -SeedDemoCatalog` to add labeled watch fixtures and the spring collection to the existing isolated A01 database. It preserves fixture IDs and existing discounts on repeat runs, and leaves Studio drafts and published designs intact. The V4 reference is unchanged. Owner visual acceptance remains open. See [Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) for the candidate and GitHub checks.

## 2026-12-13 — PR #40 legacy commercial sections in R4

| Existing capability | R4 integration |
| --- | --- |
| Newest products, best sellers, discounted products and product collections | The Structure Library and Showcase use the canonical registry, ordered resource picker and store-scoped renderer. |
| Brand carousel and blog posts | Registered sections continue through the shared section-add and rendering paths with the active store context. |
| Amazing Offers | The registry, catalog and availability rules supply real offers and stored expiry timestamps. The renderer applies the shared card subtitle, image frame and price placement settings. The mobile selector supports four offers. |
| Legacy section settings | The Customer and registered Master settings payloads use the existing schema classifier for Content, Design and Advanced. Rich text and semantic color controls use the same validated settings mutation. |

Cloud Chromium exercised Amazing Offers through save, reload, history, preview, isolated publication and restore. It also exercised ordered product selection, conditional section settings and FAQ repeater editing. The V4 reference is unchanged. Owner visual acceptance remains open.

## 2026-12-06 — PR #40 Stage 2 Finalization + Universal 69-Template Engine

- **Remote Baseline Verified:** `484d8f1` (`CI #227` 10/10 green) and `89319b3` (`CI #229` 10/10 green) on `codex/r4-composition-foundation` ([Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40)).
- **Workstream A (Stage 2):** All 777 rows of `V4_FUNCTIONAL_SOURCE_INVENTORY.csv` reconciled (712 `PASS`, 15 `PARTIAL`, 24 `UNVERIFIED` visual CSS, 23 `EXCLUDED`, 3 `MISSING` for `DEF-02`). Live Chromium 159 verified 6/6 visual + E2E Stage 2 tests (`test_v4_shared_master_comparison_fixture`, `test_stage2_all_29_elements_inspector_validation_responsive_and_publish`, `test_stage2_heritage_full_15_step_lifecycle`, and 3 defect/E2E tests).
- **Workstream B (Universal Engine + 69 Templates):** `test_universal_69_templates_factory.py` verified all **69 registered storefront presets**, **40 section types**, and **9 row presets** end-to-end through installation, Customer Studio, R4 Inspector, mutation, Draft Preview, Publish, Public Storefront rendering, and Restore (58/58 focused Django tests passed + 299/299 template factory contract tests passed).
- **Protected Boundaries:** `DEF-01` (read-only Store Data), `DEF-02` (`#globalStoreSelect` disabled), `DEF-10` (atomic same-parent grouping), and `DEF-11` (Delete confirmation) preserved. Authoritative V4 HTML SHA-256 unchanged (`df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`). **Owner visual acceptance: NOT GRANTED.**




## 2026-12-05 — PR #40 testimonial media regression

CI #204's testimonial fixture combined local and foreign images in a successful mutation. Separate tests now cover successful local media through publication and atomic rejection of mixed ownership through the existing mutation API.

## 2026-12-05 — PR #40 portable commercial media

Registered Master sections now use the existing Media Library for backgrounds, image fields and repeater images. Gallery previews resolve release media through its authoring store. Installation copies the selected files into the receiving store and rewrites references in the same rollback boundary as the existing composition import. Customer and Master media edits refresh the canvas while preserving workspace state. Tenant ownership checks apply to repeater images as well as standalone images. The [Draft PR](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) records the current candidate and CI.

## 2026-12-05 — PR #40 commercial Inspector

The V4 Inspector now reads and edits the existing R4 resource sources for product sections, category grids, collection tiles and brand carousels. Product sections support ordered manual selection and the registered automatic rules, including a designated category, brand or collection. The existing scoped picker and settings mutation validate the selections. Saving a source refreshes the canvas while retaining the workspace.

Section image fields use the existing Media Library upload endpoint. Registered Master settings use the shared Inspector field projection for portable repeaters and backgrounds. The visual ledger remains open for measured comparisons and owner acceptance. The [draft PR](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) records the current candidate and CI.

## 2026-12-05 — PR #40 platform dashboard handoff

The fast-tier failures on `cc36c1f1e7dc767c6bdbadc8e84415b29f2ae951` came from registering a local POST action as a platform page. The dashboard now handles the existing button's CSRF-protected POST and retains the local preview and membership checks. The [draft PR](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) records the current candidate and CI.

## 2026-12-05 — PR #40 dual template libraries

- The platform library publishes versioned gallery entries. Customer Studio can save a tenant-scoped draft as a private template, preview and edit it, duplicate it, and reapply it through R4 history. Existing master records keep their platform scope.
- Gallery cards render a page from the published snapshot. Confirmed gallery installations replace the R4 composition and retain the prior draft in edit history. Store products and media are resolved through the existing tenant-scoped services.
- The [draft PR](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) records the current commit and CI. The existing Windows launcher uses `-MasterStudio` for platform access. Visual acceptance and the owner's Windows run remain open.

## 2026-12-05 — PR #40 Master Studio on the local Django preview

On `cb67fe0b392c471af86492b617ba1b002730cbac`, the standard preview fixture authenticates a store owner without Django superuser status. Chromium loaded the adapter successfully, the Master endpoint returned 404 and the UI presented disabled actions without an access explanation. The existing browser acceptance fixture explicitly granted superuser status. Registered foundation cards also used disabled placeholders even for authorized users.

Master capability checks now share the existing server policy. Store owners see the access explanation and can preview registry cards without authoring. An authorized administrator with an active store membership can open a registered foundation as a new independent Draft. The existing-template dialog waits for its catalogue, and the development adapter URL identifies its exact file contents. Test evidence uses `shop_core.settings`, the preview's SQLite configuration, its normal localhost tenant, Django `runserver 127.0.0.1:8000 --noreload` and Chromium. It verifies the store-owner experience and normal Django login for an authorized local administrator, including creation, Draft navigation, metadata, preview, duplication, JSON/HTML download, import, existing-template creation, publication, version preview, archive and restore. Gallery and Customer preview were exercised under both roles. The store owner also installed a Gallery design to the draft and made and undid a Customer Studio edit. Windows owner confirmation remains open. Prototype Factory Reset and Isolation Lab remain unavailable.

## 2026-12-05 — PR #40 continuation: V4 import and commercial settings

- Starting GitHub head: `2e427919f33a380e9c04f29d4cf009fd0838425e`. The V4 reference SHA-256 is `df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`.
- Master V4 import maps prototype product slots to explicitly selected, listable products in the authoring store. Nested component snapshots preserve their source component links, independent node UUIDs, properties and responsive overrides. Embedded PNG, JPEG and WebP are validated through the tenant Media Library. The import dialog rasterizes supported prototype drawings to PNG before upload. Rejection rolls back the template, asset records and newly written files. Media reachability includes R4 layouts, history and Master releases.
- The Customer commercial Inspector uses the existing section schemas and mutation endpoint. Conditional settings react to changes in the open form, and media-only sections link to the existing media manager.
- Focused evidence: 41 Django tests and the updated Chromium import scenario passed, including prototype artwork conversion. Six earlier Chromium tests passed for import, product purchase, downloads and three-store Gallery isolation.
- Gallery previews use the selected customer catalogue products. Installation creates customer-owned copies of release images, rewrites product bindings to validated customer IDs, and leaves the exact Master release intact. Django verifies source-product rejection, separate physical media, rollback and published customer design. Chromium verifies preview and personalization from the Gallery.
- Customer Studio commercial settings now support existing media choices and schema-driven repeaters. Chromium adds and reorders FAQs, verifies persistence and the canvas, then exercises Undo and Redo.
- Registered Master canvases now expose portable commercial row settings through their existing R4 section schemas. Undo and Redo preserve the independent Master draft. Ready-template installation applies those values to its registered rows in one transaction. Non-Ready foundations use the canonical global-region fallback renderer. Seven focused Django and Chromium tests passed, including Master canvas editing and installation.
- The full seven-page V4 prototype export (303 converted nodes including R4 cells) now imports through the visible Master file picker. R4 capacity supports up to 384 nodes and depth 12 while retaining the existing document byte ceiling and schema validation. The imported `/products` design now mounts inside the canonical catalog listing view. The catalog controller, filter/HTMX results and reserved-route validation stay in their existing paths. Chromium downloaded, imported, installed and published the original seven-page template and visited all seven pages.
- Quick-clear controls create or empty the shared header and footer with confirmation, preserve root and track identities, and respect locked descendants. Chromium and Django exercise both controls and their history.
- Recreated 44 desktop/mobile thumbnails for the 22 stale Vision header renderers with the canonical demo catalog. All 13 Vision Gallery and registered Master checks passed, including the three failing Vision checks from #187. All 69 registered foundations rendered in the Master canvas.
- V4 now exposes registry-defined design controls and typography overrides in Master and Customer commercial inspectors. The Customer inspector also uses R4's existing background settings and tenant media.
- CI #192 was superseded by the native listing checkpoint. Its policy gate recorded four cancelled jobs and the completed jobs passed.
- Gallery isolation was exercised in three browser sessions scoped to different store hosts. One copy was published and another was edited and reloaded. The first store, the published copy and the Master release retained their original design.
- Open: remaining compound commercial settings and disconnected reference controls, complete coverage of all 15 browser scenarios and final CI. Baseline CI #187 ran 10,289 Tenant and Storefront tests and reported three Vision Gallery failures related to stale header thumbnails and an undeclared equivalent renderer. No acceptance or release decision is recorded here.


آخرین بازبینی این گزارش: 2026-11-29. این گزارش وضعیت آخرین شواهد ثبت‌شده را نشان می‌دهد. پیش از اقدام وضعیت GitHub و Production را مجدداً در صورت نیاز بررسی کنید. جزئیات خصوصی فروشگاه‌ها، بکاپ‌ها و سرور عمداً در این سند عمومی درج نشده‌اند.

## آخرین نسخه تأییدشده
- PR [#29](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/29): responsive merchant product list and variant headers.
- HEAD پذیرفته‌شده: `55a1aa7a80db50631b685dc29f5ba6084d4d1866`.
- آخرین نسخه‌ای که فعال‌شدن آن در GitHub تأیید شده: `6c5c4b52e7d036ad14210e5c2c0f3da52a030169`.
- [CI](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46137849879): 8/8 موفق.
- [Release #10](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46141839065): موفق، Activate and Verify و Confirm approved release is still active موفق؛ مالک پذیرش بصری لپ‌تاپ را تأیید کرد. موفقیت Workflow شاهد فعال‌سازی است. شواهد خام بازیابی و پذیرش بصری روی Production جداگانه بررسی نشده‌اند.
- UI جدول، نام/SKU/دسته‌بندی، مدیریت تنوع، منوی بیشتر، موبایل و RTL اصلاح شد. آزمون Chromium اختیاری است؛ اجرای محلی گزارش‌شده با CI یکسان فرض نشود.
- نسخهٔ ابزار در مخزن `4-resumable-staging` است. در اجرای فوق، بررسی تطابق tooling میزبان موفق بود.

## هات‌فیکس تصاویر کالا — ۲۰۲۶-۱۲-۰۷

- [Issue #44](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/issues/44)، [Draft PR #45](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/45) و [شاخهٔ مستقل هات‌فیکس](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/tree/hotfix/product-media-upload-feedback). مبنای تأییدشدهٔ `main` برابر `893854b7ae17938c63e8ec7030cc03157431e206` است. SHA پیاده‌سازی آزموده‌شده `b0ef94110ced7c32df10abbd1898e42420379579` است.
- آخرین فعال‌سازی موفق ثبت‌شده در GitHub برای Production برابر `df0d550979b200f5d83e05917a4b7c68593835e9` است. [اجرای بعدی روی SHA مبنا](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/47072358676) ناموفق بود. وضعیت زنده از میزبان خوانده نشده است.
- ویرایش کالا و پنجرهٔ مدیریت تصاویر از پیشرفت واقعی انتقال، انتظار پاسخ و نتیجهٔ معتبر همان درخواست استفاده می‌کنند. تلاش دوباره، ثبت‌های قبلی همان فایل‌های انتخابی را با شناسهٔ آپلود تطبیق می‌دهد. هشدار اندازهٔ نمایش جدا از خطای اعتبارسنجی است و راهنمای ترتیب در ریشهٔ جایگزینی گالری قرار دارد.
- مهاجرت `catalog.0047_productimage_upload_token` یک ستون UUID اختیاری و ایندکس آن را اضافه می‌کند و بازنویسی داده ندارد. شناسه‌های تلاش دوباره تا زمانی در مرورگر حفظ می‌شوند که همان انتخاب باز باشد.
- هر سه نقص در هر دو سطح روی مبنای اصلی بازتولید شدند (۲ آزمون Chromium). هر دو آزمون مرورگری هات‌فیکس نیز در Chromium ابری موفق بودند و تصاویر مراحل انتقال، انتظار، موفقیت، رد بخشی و قطع ارتباط ثبت شدند. هر ۱۳۸ آزمون هدفمند Django و ۴۴ آزمون قرارداد راهنمای تصویر روی پیاده‌سازی نهایی موفق بودند. [نتایج CI الزامی](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions?query=branch%3Ahotfix%2Fproduct-media-upload-feedback) در اجرای مربوط به پیش‌نویس ثبت می‌شوند. مجموعهٔ Chromium با متغیر `RASTISI_PRODUCT_MEDIA_BROWSER=1` جداگانه اجرا می‌شود. پذیرش مالک و انتشار هنوز انجام نشده‌اند.

## کارهای تکمیل‌شده
- ورود XLSX نسخه 3.3: PR #24، اصلاحات PR #28 و Issue #27 بسته‌شده. پنج شیت RTL، دسته برگ، لیست‌های وابسته، SKU یکتا، کد گروه مشترک، قیمت تومان، تراکنش و re-import بدون تغییر. موجودی خالی برای ایجاد و update رفتار متفاوت دارد؛ قرارداد موجود حفظ شود.
- حذف رکوردهای قدیمی به‌عنوان یک اقدام مدیریتی تکمیل‌شده در گزارش انتقال ثبت شده است. وضع پوشهٔ باقی‌ماندهٔ رسانه به بررسی جداگانه نیاز دارد.
- صنف سفارشی شمع، هدیه و محصولات دست‌ساز طبق اعلام مالک ایجاد و مشاهده شد؛ تعداد دقیق رکوردها و بقای آن بعد از انتشار مستقلاً بررسی نشده‌اند. هنگام seed و deploy حفظ شود.

## وضعیت CI
- مرحلهٔ اول Documentation-only Fast CI با [PR #31](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/31) روی `main` در SHA `573a387e2a5b15808df3ccd1ab89f3c067c125d4` ادغام شد. [CI خودکار main](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234474811) هر ۱۰ Job، از جمله CI Policy Gate و Release Rehearsal، را با موفقیت گذراند.
- [آزمون واقعی مسیر مستندات](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234511546) در **۳۲ ثانیه** با Gate موفق و ۸ Job در وضعیت `SKIPPED` پایان یافت. [لینک خراب](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234538123) و [راز مصنوعی](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234606422) طبق انتظار Gate را ناموفق کردند. [تغییر ترکیبی Markdown و Python](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234677685) مسیر کامل را با Gate موفق طی کرد.
- کنترل مستقل `AGENTS.md` [پیش از تأیید مالک ناموفق بود](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234511493/job/141257469194) و [پس از تأیید همان HEAD موفق شد](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46234511493/job/141258384940). PRهای آزمایشی #32 و #33 بدون ادغام بسته شدند.
- این شواهد مربوط به CI مخزن‌اند. انتشار Production انجام نشد. الزام‌آور کردن بررسی‌ها در GitHub و مرحلهٔ دوم UI در انتظار تصمیم و تأیید جداگانه‌اند.

## Universal Storefront Engine Enhancement — توسعه

- [Draft PR #36](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/36)، شاخهٔ `codex/universal-storefront-enhancement`، مبنا `a0d6425abe72a3b67ea80f45a22b4f77dbcdc45e`.
- [اجرای CI روی شاخهٔ توسعه](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions?query=branch%3Acodex%2Funiversal-storefront-enhancement).
- محلی: آزمون دسترس‌پذیری فیلتر با DOM رندرشده در ۶ حالت، فیلتر واقعی ناموجود، زیرعنوان و رفت‌وبرگشت با Excel قدیمی، قالب 3.3 بدون تغییر، عنوان تزئینی بخش، هدر سه‌کپسولی اختیاری، پیش‌نمایش مشتری و فرم تماس CMS انتخابی با صندوق فروشگاه.
- شواهد: ۸۴ تست Excel/دسترس‌پذیری، ۱۳۵ تست Schema/طراحی، ۱۹۴ تست پوسته و ۴۷ تست محتوایی موفق. چهار تست Chromium، از جمله هندسهٔ صفحهٔ اصلی، هدر و پس‌زمینهٔ تصویری، موفق شدند. Preview مشتری در پنج عرض با Published مقایسه شد؛ بوم ویرایش جداگانه آزمون شد.
- خلاصهٔ سبد خرید به فروشگاه جاری محدود است. پنل کشویی اختیاری و عنوان تزئینی مشترک برای FAQ و نظرات از مسیر موجود Design Studio و انتشار استفاده می‌کنند. ۹۸ تست هدفمند موفق شدند.
- پنل کشویی در Chromium با مسیرهای واقعی Draft و Public، در پنج عرض هم‌اندازه بود. باز و بسته شدن با صفحه‌کلید، بازگشت فوکوس و عدم دریافت دادهٔ سبد در Draft بررسی شد.
- صندوق تماس از مجوز فعلی مدیریت محتوا استفاده می‌کند. حذف تک‌پیام با POST و CSRF و پاک‌سازی نگهداشت فقط برای فروشگاه مشخص پیاده شد. فرمان `cleanup_contact_messages` به فروشگاه و مدت نگهداشت صریح نیاز دارد و پیش‌فرض آن فقط شمارش است. ۴۲ تست محتوا موفق شدند.
- ترکیب‌بندی مستقل دسته و کالکشن زیر همان نسخه و با همان مدل‌های Container، Cell و Section ذخیره می‌شود. دستهٔ بدون چیدمان مستقل ابتدا از والد فعال و سپس از صفحهٔ پایه ارث می‌برد. کالکشن از صفحهٔ پایه ارث می‌برد. Reset انتخابی، چیدمان مستقل را از Draft حذف می‌کند و تاریخچه آن را بازمی‌گرداند.
- پیش‌نمایش اختصاصی تسویه‌حساب، پرداخت، حساب، سفارش، ورود، علاقه‌مندی و CMS از قالب‌های واقعی و دادهٔ نمونه استفاده می‌کند. کنترل‌های بیشتر ظاهر تجاری و مقایسهٔ حالت‌های پر و خالی هنوز باز هستند.
- ابزار محلی دو فروشگاه پوشاک و دیجیتال را با Recipeهای متفاوت می‌سازد. Chromium در عرض ۳۹۰ و ۱۴۴۰ پیکسل، چیدمان مقصد، جداسازی محتوا و ظاهر انتخابی Checkout را برای هر دو تأیید کرد.
- Recipe للفی نسخهٔ ۲، عرض کامل ردیف هیرو، ستون‌های تبلت با چیدمان عمودی فقط در تلفن، ارتفاع اسلایدر و اندازه‌های اصلاح‌شدهٔ کپسول‌های هدر را از تنظیمات مشترک موتور مصرف می‌کند. نسخهٔ ۱ برای فروشگاه‌هایی با نسخهٔ ثبت‌شده همچنان قابل resolve است. حالت‌های فشرده و بازِ سطوح تجاری در Design Studio ذخیره و در پیش‌نمایش مصرف می‌شوند.
- Migration شماره 0023 در محیط توسعه برای هویت نسخه‌ای صفحات مقصد است. بازگرداندن constraint قدیمی پس از ساخت صفحات مستقل امکان‌پذیر نیست تا دادهٔ آن صفحات با روشی مصوب خارج شود. اجرای عملیاتی یا بازگشت داده در محدودهٔ این Draft PR آزمایش نشده است.
- اسلایدر تصویری نظرات از Media Library و Inspector موجود استفاده می‌کند. ۱۹ تست هدفمند Schema، Inspector، Draft و Published موفق شدند.
- ظاهر فرم تماس از تنظیم نسخه‌ای Design Studio خوانده می‌شود. نمای پیش‌نویس همان صفحهٔ CMS فروشگاه را با فرم غیرفعال نشان می‌دهد.
- اعلان موجودی برای محصول ساده و تنوع با رضایت صریح مشتری، صف اعلان تراکنشی موجود و شمارش مشتریان یکتای دارای درخواست فعال پیاده شد. فروشنده می‌تواند فرم را در تنظیمات بخش جزئیات محصول فعال کند. برای آزمون محلی پس از ساخت درخواست و بازگشت موجودی، فرمان `queue_stock_alerts` رکورد را به Outbox می‌فرستد. پردازش تحویل از فرمان موجود `process_notification_outbox` انجام می‌شود. اجرای عملیاتی هیچ فرمانی در این مرحله تأیید نشده است.
- این نسخه هنوز پذیرش نهایی نیست. Recipe و فروشگاه‌های آزمایشی و دیگر قابلیت‌های مصوب باز هستند. هیچ Merge، تغییر Production یا انتشار عملیاتی انجام نشده است.

## ادغام کتابخانهٔ آیکون Premium Soft Gradient V3

- شاخهٔ `codex/rastisi-premium-icons-v3` از main با SHA `a0d6425abe72a3b67ea80f45a22b4f77dbcdc45e` جدا شد. [گزارش ممیزی، نگاشت‌ها و پیش‌نمایش](qa/PREMIUM_ICON_V3.md) شواهد همین تغییر را ثبت می‌کند.
- ۳۳۵ SVG و تمام checksumهای بسته تأیید شدند. رجیستری مرکزی شناسه‌های اصلی، نام‌های سازگار و مقادیر ایموجی شناخته‌شده را هنگام رندر نگاشت می‌کند. دو مقدار نامشخص دادهٔ صنفی به بررسی جداگانه نیاز دارند.
- تغییر فاقد migration است. شمارهٔ Draft PR، SHA قابل بازبینی و نتیجهٔ CI در GitHub ثبت می‌شود. در این مرحلهٔ تاریخی، بازبینی مستقل و پذیرش مالک در انتظار بود.

- پیگیری بازبینی مستقل [PR #37](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/37) در [ممیزی تکمیلی V3](qa/PREMIUM_ICON_V3_FOLLOWUP.md) ثبت شد. گزارش تطابق بایت‌ها و راه‌انداز ویندوز در همان گزارش آمده‌اند.

- بازیابی CI در Draft #37 شامل اصلاح جداسازی SVG در انتخاب صنف و قرارداد تصاویر فروشگاه، به‌روزرسانی انتظارهای آیکون و ثبت مجدد پیش‌نمایش‌های واقعی Vision است. نتایج قطعی CI برای HEAD نهایی در همان Draft ثبت می‌شوند.

- وضعیت فعلی آیکون‌ها: PR #37 روی main با SHA `df0d550979b200f5d83e05917a4b7c68593835e9` ادغام شد. [Release #11](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46502799474) موفق بود و پذیرش Production را مالک گزارش کرد.
- همگام‌سازی PR #36 از SHA `a801f4a81354db171c0f4b91d9c958947b99fa7a` با main بالا، ۵۳ مسیر متعارض داشت: ۵۰ تصویر هدر، Manifest، قالب جزئیات کالکشن و این سند. Breadcrumb مشترک اکنون از آیکون مرکزی استفاده می‌کند. همهٔ ۴۴ مدل هدر و فوتر در دو اندازه با Chromium بازتولید شدند. ۱۸۹ آزمون هدفمند محلی موفق شدند. اختلاف مسیر، Blob و SHA-256 برای ۳۳۵ SVG صفر بود. بازتولید اصلی از ZIP در این محیط انجام نشد.

## موتور طراحی عمومی R4 — نقشهٔ پنج‌مرحله‌ای

- **S1-01** خط مبنا روی `df0d5509` و شاخهٔ مستقل PR #36 روی `f5708465` ثبت شد. **S1-03** و **S1-04** با تصویب مالک به قرارداد JSONField نسخه‌دار، شناسهٔ پایدار، مسیر Mutation موجود و رسید محدود به Draft رسیدند. Policy صفحات تراکنشی حفظ می‌شود.
- **S1-02** در محیط ایزوله شامل ۱۹۶ آزمون هدفمند SQLite، ۵۰ آزمون تکمیلی، ۸۴ آزمون مالی و Mutation روی PostgreSQL 16 و برابری Draft Preview مشتری در پنج عرض بود. برابری هندسی Canvas ویرایش روی خط مبنا هنوز اختلاف دارد و باید در سنجش قبل از انتشار لحاظ شود.
- تست مالی CI #133 روی main و commit ترکیبی PR #36 در ۱ دسامبر یکسان شکست خورد. اصلاح قطعی و بدون تغییر منطق مالی در [Draft PR #39](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/39) است. **S1-05** تأیید معماری مالک را دارد و به تکمیل گیت‌های فنی باقی‌مانده وابسته است.
- **S2-01 تا S2-06** در [Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) پیش می‌روند. پیش‌فرض Pilot خاموش است. برای بازتولید A01 در محیط آزمون با دادهٔ مصنوعی، `SFB_BROWSER_TESTS=1` و مسیر `SFB_BROWSER_PATH` را تنظیم و `python manage.py test apps.storefront_builder.tests.test_engine_parity_browser.EngineGeometryParityBrowserTests.test_composition_announcement_acceptance_in_existing_editor --noinput` را اجرا کنید. CI نهایی، بازبینی مستقل و پذیرش مالک در R4 واقعی گیت‌های جداگانه‌اند.

- پیگیری پذیرش A01 در #40: روی SHA `0577aa71` و عرض مؤثر ۱۴۰۰ یا کمتر، قانون جمع‌کردن متن منو کل دکمهٔ «ترکیب عناصر» را پنهان می‌کرد. آزمون ۱۴۴۰ این شرط را نپوشانده بود. دکمه اکنون مانند سایر کنترل‌های منو آیکون و نام دسترس‌پذیر مستقل دارد. پوشش مرورگر شامل عرض‌های ۱۰۲۴ تا ۱۴۴۰ و جریان A01 در پنجرهٔ ۱۳۶۶×۶۵۰ است. راه‌انداز افزایشی در `tools/rasti_preview` است و SQLite محلی را میان جلسه‌ها حفظ می‌کند.
- بازخورد مالک روی `4124c90b` (CI #143): راه‌انداز افزایشی و بازشدن ترکیب تأیید شد. گردش کار بصری Stage 2 هنوز در انتظار پذیرش مالک است. اصلاح #40 کتابخانهٔ عناصر، انتخاب مستقیم، چیدمان تصویری و ویرایش زمینه‌ای را به بوم و ابزارهای مشترک R4 متصل می‌کند.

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

## پیش‌نویس موتور ویترین و قالب للفی

- [Draft PR #36](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/36) در SHA `f5708465b2683127e9855d71259e77d0f48c0165` مبنای کار محلی ۲۰۲۶-۱۲-۰۱ بود. در [CI این SHA](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46580782916) خطای آزمون دوره آزمایشی به مقایسه ۳۰ روز با یک ماه تقویمی وابسته بود. شکست روی همین مبنا در SQLite نیز بازتولید شد. در اصلاح محلی، تاریخ شروع آزمون ثابت شده است و مجموعه ۶۰۷ آزمون موفق بود.
- در آزمایش محلی Recipe نسخه ۴، عرض هر دو پنل هیرو در پنج عرض و موقعیت و ارتفاع هر دو پنل در ۳۹۰ پیکسل با V4 برابر بود. در ۱۰۲۴ پیکسل، ارتفاع هیرو ۱۳ پیکسل اختلاف دارد. ظاهر هدر و پذیرش همه صفحات همچنان باز است. هندسهٔ بررسی‌شده در هفت مسیر Draft و Published در پنج عرض برابر بود. خرید، بازپخش callback پرداخت آزمایشی و تحویل یک اعلان موجودی با انتقال آزمایشی بررسی شدند. بررسی مرورگری چیدمان مستقل و جداسازی داده برای دو فروشگاه پوشاک و دیجیتال نیز موفق بود.
- آزمون مقایسه Chromium برای ۶۳ قالب قدیمی در پنج عرض انجام شد. تفاوت‌های چند مورد هنگام تکرار روی همان نسخه نیز مشاهده شدند. تأیید جامع ظاهر و پذیرش ویندوز ثبت نشده‌اند. نسخه آزمایشی محلی به انتشار عملیاتی نرفته است.

## مستندات همکاری
- [PR #30](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/30) مرجع همکاری، توسعه و انتشار را با تنظیمات GitHub و راهنماهای فنی تطبیق می‌دهد. این به‌روزرسانی مستندات انتشار برنامه ندارد. وضعیت ادغام و CI از خود PR خوانده شود.

## مرکز مدیریت دامنه اختصاصی (Kiro) — مرحله ۳ (ادغام با `main`)

- **شاخه و PR:** `kiro/custom-domain-management-center`، [Draft PR #51](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/51) (همچنان Draft؛ ادغام در `main` و انتشار Production انجام نشده است).
- **ادغام مرحله ۳ با `main`:** کمیت ادغام `e8c54cc3641e78b8062086704ff1835e3336787f` هر دو والد `8527d8435086af23b6a33a15a22c3d5d124e4835` (۵۵ کمیت یکتای شاخه دامنه) و `ad8188fb75f544b2848ff8319be905d59cce3629` (۲۰۹ کمیت جدید `main` از جد مشترک `c4b00cc3a56e98c08ca6ccc2dae686a4a4fa54e4`) را با حفظ تاریخچه ترکیب کرده است. تنها تعارض متنی در `tools/ci/tiers.json` با حفظ هم‌زمان تست‌های هم‌زمانی PostgreSQL دامنه، تست‌های PostgreSQL مرکز عملیات و حداقل `min_tests: 615` حل شد. تمامی قابلیت‌های جدید `main` (استودیو V4.3.1 و R4، جداسازی میزبان مالک پلتفرم از فروشندگان، مرکز عملیات، Tooling v14 و کنترل‌های انتشار) حفظ شده‌اند.
- **قابلیت‌های پیاده‌سازی‌شده و بازبینی‌شده در این شاخه:** پذیرش پویا و یک قرارداد واحد اهلیت دامنه، فعال‌سازی فقط با OTP مالک، عامل لبه با مرز اعتماد و fencing نسل (`recover_domain_infrastructure`)، آزادسازی رزرو تأییدنشده و چالش اثبات مالکیت (Findings 1–8)، جداسازی سبد خرید بین‌مستاجری (`cart.0010`)، ویزارد فارسی RTL، مرکز عملیات دامنه، «اتصال با کمک راستی‌سی» بدون ذخیره رمز/توکن، آداپتور Cloudflare (ثبت‌نشده تا آزمون در ناحیه آزمایشی واقعی)، پایش سلامت با ظرفیت محدود، حالت صریح `RASTISI_DNS_VERIFICATION_MODE` (`real` در تولید و `simulated` فقط با `DEBUG` و SQLite)، و سخت‌سازی پیش‌نمایش ویندوز (ایزوله‌سازی `RASTISI_FAKE_INFRA_STATE` به ازای هر `PreviewRoot`، کنترل تنظیمات حل‌شده پیش از `migrate`، و نصب واقعی قالب صنف معتبر از مسیر `provisioning_service.provision_trial_store`).
- **مهاجرت‌ها و قرارداد انتشار (`migration_guard.py`):** گراف مهاجرت بدون تعارض است (۱۰ مهاجرت جدید: `cart.0010` و `stores.0021` تا `0029`؛ هیچ مهاجرت منتشرشده‌ای بازنویسی نشده است). طبقه‌بندی رسمی از مبنای Production (`c4073b7319507833c7a6c32f46ffce2d13d6f235`) و از `main` (`ad8188fb`): سطح `REVIEW`، `requires_allow_migrations: true`، `requires_destructive_ack: false`، و `rollback_safe: false` (نیازمند پنجره نگهداری کنترل‌شده طبق [OFFLINE_REVIEW_RELEASE.md](deployment/OFFLINE_REVIEW_RELEASE.md)، نه انتشار آنلاین `ADDITIVE`).
- **نتایج تأییدشده محلی (محیط ایزوله لینوکس، Python 3.11 / Django 5.2.20):** `manage.py check` (۰ خطا)، `makemigrations --check --dry-run` (بدون تغییر)، آزمون‌های دامنه و پیش‌نمایش روی SQLite (قبول‌شده)، آزمون‌های رگرسیون `main` شامل مرکز عملیات، V4.3.1 و جداسازی میزبان (قبول‌شده؛ تست‌های وابسته به PostgreSQL در SQLite skip شدند)، ۲۱/۲۱ آزمون یکپارچه‌سازی Nginx واقعی (`RASTISI_RUN_EDGE_INTEGRATION=1` با ۰ خطا)، ۱۳۸/۱۳۸ آزمون واحد `tools/ci/test_*.py`، `secret_scan.py` (۰ یافته در ۳۱۲۰ فایل) و `documentation_checks.py` (۰ خطا).
- **آزمایش‌نشده / موانع باز پیش از پذیرش و ادغام:** (۱) Push عادی به GitHub و اجرای کامل GitHub Actions CI روی HEAD نهایی (شامل `CI` با PostgreSQL 16 + Redis، تست ارتقای مهاجرت، تمرین انتشار، `Domain Django tests`، `Domain edge integration` با Pebble/Certbot/systemd، و `Domain wizard browser tests`)؛ (۲) تأیید دقیق HEAD توسط مالک در `CI Policy Source Review` به‌دلیل تغییر `tools/ci/tiers.json`؛ (۳) اجرای واقعی راه‌انداز PowerShell روی ویندوز (تاکنون فقط بررسی نحوی/متنی انجام شده است)؛ (۴) آزمون دستی مقیاس ۵٬۰۰۰ دامنه (اجرا نشده)؛ (۵) آزمون زنده Cloudflare و اجرای [STAGING_RUNBOOK.md](domains/STAGING_RUNBOOK.md) روی سرور staging واقعی. هیچ عملیات Production یا تغییری در `RASTISERVICE` انجام نشده است.
- **مراجع فنی:** [CUSTOM_DOMAIN_IMPLEMENTATION_PLAN.md](domains/CUSTOM_DOMAIN_IMPLEMENTATION_PLAN.md)، [ACCEPTANCE_MATRIX.md](domains/ACCEPTANCE_MATRIX.md)، [RECOVERY_CONTRACT.md](domains/RECOVERY_CONTRACT.md)، [SECURITY_MATRIX.md](domains/SECURITY_MATRIX.md)، [WINDOWS_PREVIEW.md](domains/WINDOWS_PREVIEW.md)، [deploy/domains/README.md](../deploy/domains/README.md).

## نگهداری
در پایان هر کار مهم، تاریخ، PR، SHA، نتیجه CI، وضعیت Production، پذیرش مالک و مسائل باز را به‌روز کنید. ادعاهای بررسی‌نشده را مشخص کنید. PRهای باز قدیمی را خودکار Merge نکنید؛ اتوماسیون انتشار پایان‌یافته نباید انتشار دوباره ایجاد کند. برای روش ثابت، [AGENTS.md](../AGENTS.md)، [توسعه](DEVELOPMENT_WORKFLOW.md) و [انتشار](RELEASE_WORKFLOW.md) مرجع هستند.

## مرکز انتشار یک‌کلیکه — بستهٔ B (بکاپ‌های معتبر و بازیابی خودکار) — ۲۰۲۶-۱۲-۰۹

- مبنای تأییدشدهٔ `main`: `97080999e5924f80e7bc0f1d8a15a7b959c9202b`؛ Issue [#49](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/issues/49).
- همگام‌سازی [Draft PR #47](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/47) روی شاخهٔ `gemini/reconcile-product-media-hotfix-migration` با ادغام بدون force-push در SHA محلی `eaf17cf8c8c69d29aac060c1c7591c2b812bdaec` انجام شد و هر سه مسیر ارتقای PostgreSQL (`df0d5509`، `96b59960` و `97080999`) به‌همراه نصب تازه و بررسی N-1/N موفق شدند.
- پیاده‌سازی بستهٔ B روی شاخهٔ مستقل `gemini/package-b-verified-backup-sets`:
  - اتصال دقیق به شناسهٔ کامل ۶۴کاراکتری اسنپ‌شات‌های Restic برای `db`، `media` و `config` اجباری و ثبت مانیفست نسخه‌دار با کنترل دست‌کاری (`manifest_sha256`).
  - بازیابی ایزولهٔ دیتابیس، کل فهرست رسانه، ارجاعات دیتابیس به رسانه، پیکربندی رمزنگاری‌شده و قیدهای پساهات‌فیکس (`catalog_productimage.upload_token`) پیش از انتشار `release_evidence.json`؛ رابط اعتبارسنجی مشترک بستهٔ D در `deploy/release/backup_evidence.py`.
  - نگهداری مبتنی بر مانیفست (۳ مجموعهٔ معتبر اخیر + مجموعه‌های پین‌شده + حفظ کامل اسنپ‌شات‌های قدیمی/طبقه‌بندی‌نشده و ناقص)، پیش‌فرض غیرمخرب (`plan-only`)، برنامهٔ حذف پایدار با ادامهٔ امن پس از خطای prune و قفل‌های رسمی بدون تغییر inode.
  - واحدهای نمونهٔ systemd با زمان‌بندی اولیهٔ ۶ساعته، تلاش مجدد ایمن روی خطای busy (کد ۷۵)، لاگ محدود و پایش مستقل (`monitor`) با تفکیک تازگی زمان‌بندی (۴۸۰ دقیقه) از پنجرهٔ انتشار (۹۰ دقیقه).
- محدودیت‌های باقی‌مانده: بستهٔ B پیش از push به GitHub، اجرای CI الزامی GitHub، بکاپ و بازیابی واقعی پساهات‌فیکس روی میزبان مجاز و اثبات مرحله‌ای timer/rotation/alert پذیرفته‌شده تلقی نمی‌شود. هیچ نصب، فعال‌سازی، ادغام یا انتشار Production انجام نشده است.
- اصلاحات ۷گانهٔ بازبینی مستقل ([Issue #49 comment 7541399906](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/issues/49#issuecomment-7541399906)): اجرای خودکار `run --with-restore-drill` در سرویس و پیش‌فرض fail-closed برای بازیابی، ابطال پایدار مانیفست و شواهد در شکست بازیابی/کرش (`IN_PROGRESS.json`/`RESTORE_DRILL_FAILED`) بدون بازگشت به مسیر قدیمی، بازاعتبارسنجی زندهٔ پین‌ها و مالکیت اسنپ‌شات پیش از هر گام مخرب retention و جلوگیری از بازنویسی برنامهٔ ناتمام در `plan-only`، پوشش کامل هر ۲۵ فیلد `FileField`/`ImageField` عمومی و خصوصی و منطق واقعی `ProductImage.upload_token` (UUID ایندکس‌شدهٔ nullable و غیریکتا)، تطبیق با چیدمان واقعی v5 (`/etc/rastisi/backup-v5.conf`، `/var/lib/rastisi-backup-v5`، `/srv/rastisi/shared`) و نصب‌کنندهٔ غیرمخرب `install_backup_v5.sh`، تفکیک شفاف رابط آیندهٔ بستهٔ D، و ذخیرهٔ خصوصی فهرست فایل‌های رسانه (`0600` در پوشهٔ `0700`) با پایش درصد/ظرفیت دیسک و وضعیت تحویل هشدار.
- رفع شکست CI #263 روی [Draft PR #50](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/50) ([تحلیل شکست](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/50#issuecomment-7543700856)) و تکمیل الزامات بازبینی مستقل ([comment 7541805540](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/issues/49#issuecomment-7541805540)): تطبیق قرارداد خواندن پیکربندی (`backup-v5.conf` و سازگاری `backup.conf` قدیمی با توقف امن `config_ambiguous` در حضور هم‌زمان)، دسته‌بندی خطاهای امن بدون افشای راز، حفظ مسیرهای واقعی میزبان (`/var/lib/rastisi-backup-v5/repository` و `/var/lib/rastisi-backup-v5/private/password`)، سیاست بررسی ۱۰۰٪ Restic و آستانه‌های ۲۵٪ هشدار / ۱۵٪ توقف دیسک، نصب اتمیک و `--rollback` در `install_backup_v5.sh`، به‌روزرسانی `installed_layout_test.py` برای چیدمان واقعی v5 و بازیابی کامل آزمون‌های رگرسیون در `test_package_b_integration.py` و `test_backup_evidence.py` (آزمون‌های محلی در محیط سندباکس با PostgreSQL 15.20 و Restic 0.14.0 اجرا شدند؛ اجرای کانتینر Docker و PostgreSQL 16 / Restic 0.16 در CI گیت‌هاب انجام می‌شود).
- اصلاحات پیش از CI برای [Draft PR #50](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/50) ([بازبینی مستقل 7544585799](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/50#issuecomment-7544585799)): حفظ کامل چرخهٔ legacy (`run`/`verify`/`restore-drill`/`status`) به‌همراه آزمون صریح وضعیت ناموفق روی مخزن خالی (`exit 1` و `scheduled_fresh=false` بدون تضعیف قرارداد آمادگی)، راه‌اندازی کلاستر جداگانهٔ PostgreSQL 16 scratch (پورت ۵۴۳۳ با نقش کم‌دسترسی `rastisi_drill_scratch`) در `installed_layout_test.py` و آزمون ایزولاسیون کلاستر جداگانه در `test_package_b_integration.py`، و بررسی صریح کد خروج (`$LASTEXITCODE`) در اسکریپت PowerShell. تأکید: `install_backup_v5.sh` تنها اسکریپت `rastisi_backup.py` را به‌صورت اتمیک جایگزین/بازگشت می‌دهد و ارتقای تراکنشی کامل ابزار release+backup نیست؛ نصب روی میزبان همچنان مسدود است.

## مرکز عملیات — آمادهسازی نصب روی Production (تحویل از Gemini به Kiro) — ۲۰۲۶-۱۲-۱۱

- مبنای تحویل: HEAD دراف [PR #50](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/50) برابر `0a254169bd7b79f59c444199f40ef3c78751896c` و `main` برابر `97080999e5924f80e7bc0f1d8a15a7b959c9202b` بود (هر دو دوباره از GitHub خوانده شدند). SHA نهایی همین شاخه در خود PR دیده میشود؛ تأیید مالک باید روی همان HEAD نهایی باشد و هر push بعدی آن را باطل میکند. هیچ تغییری روی سرور، `main` یا PR #51 انجام نشده است.
- **مرجع اجرایی:** [OPS_CENTER_BOOTSTRAP.md](deployment/OPS_CENTER_BOOTSTRAP.md) (ترتیب دقیق دستورها، Rollback هر مرحله، پذیرش، تأییدهای لازم و موانع باز).
- یافتههای مهم این بازبینی، همه با کد یا لاگ واقعی تأیید شدند:
  - مجموعه تست `apps.ops_center` در **هیچ** tier از CI اجرا نمیشد (۲۱۳۲ تست tier سریع، صفر تست مرکز عملیات). اکنون به tier سریع اضافه شده است. سبز بودن ۱۰ Job قبلی این بخش را پوشش نمیداد.
  - ماژول `backup_evidence` از `<app>/deploy/release` بارگذاری میشد در حالی که artifact انتشار هرگز `deploy/` ندارد؛ در Production همهٔ گیتهای شواهد شکست میخوردند. اکنون از ابزار نصبشدهٔ root-owned خوانده میشود.
  - مهاجرتهای `ops_center` بهخاطر یک `AlterField` سطح REVIEW بودند و `release.yml` آن را رد میکرد؛ پس از ادغام در `0001` سطح **ADDITIVE** و قابل بازگشت است.
  - انتشار از Production به `main` (یا به همین PR) سطح DESTRUCTIVE/REVIEW دارد و آنلاین انجام نمیشود. نصب اولیه باید «Commit فعلی Production + فقط مرکز عملیات» باشد؛ `build_ops_candidate.py` همین را میسازد و خودش راستیآزمایی میکند (۴۴ فایل artifact تفاوت دارد، هیچ فایل فروشگاه/کاتالوگ/مالی/سفارش تغییر نمیکند).
  - `runner.py`: محدودیت ۳۰۰ ثانیه برای همهٔ دستورها، نبودِ مسیر قابلنوشتن برای heartbeat و تفاوت نام کلیدها اصلاح شد؛ قطع تایماوت کل گروه پردازش را میکشد.
  - راهانداز Release از طریق همان Gate موجود (`rastisi_gate.py`) و یک قانون sudo تکفرمان (`rastisi_gate_local.py`؛ sudoers فقط همین فهرست آرگومان را تطبیق میدهد و خود پل هم آرگومان را رد میکند) انجام میشود؛ `--skip-backup-check-ack` همچنان در دسترس نیست. اجرای Activate با شناسهٔ ثابت است و پس از راهاندازی دوبارهٔ worker به همان اجرا متصل میشود (بدون فعالسازی دوباره، با اجرای واقعی Gate آزموده شد).
  - شواهد CI: خواندن مستقیم از GitHub با توکن فقط‌خواندنی روی سرور (بدون Secret امضا در Workflow)، Workflow جدید `release-candidate.yml` بدون deploy/environment/secret، بررسی digest دو مرحلهای artifact، و الزام HMAC برای فایل شواهد. تنها Jobِ rehearsal مجاز به `skipped` است (همانطور که `release.yml` عمل میکند) — **نیازمند تأیید صریح مالک (D1)**.
  - drill بازیابی بدون سرور scratch مستقل، بهصورت پیشفرض روی خوشهٔ زندهٔ PostgreSQL با نقش برنامه اجرا میشد. اکنون با `require_independent_scratch=yes` بدون scratch مستقل شروع نمیشود.
- ابزارهای جدید (`deploy/bootstrap/`): `preflight.py` (فقط‌خواندنی و بدون چاپ Secret)، `upgrade_backup_conf.py` (فقط افزودن کلیدهای غایب؛ مقدار موجود هرگز تغییر نمیکند؛ idempotent؛ بازگشت دقیق)، `install_ops_tooling.py` (تراکنش ژورنالدار؛ تعویض اتمیک `renameat2` بهعنوان آخرین گام؛ هیچ timer فعال و هیچ سرویسی restart نمیشود)، `provision_scratch_pg.sh` (پیشفرض dry-run)، `switch_release_backup_mode.py` (سوئیچ گیت بکاپ پس از پذیرش، با شواهد زنده و SHA تایپشدهٔ مالک)، `build_ops_candidate.py`.
- شواهد آزمون (اجراشده در همین محیط، بدون Django): ۱۰۷ آزمون `deploy/bootstrap`، آزمون پل Gate (۱۰)، آزمون استقلال scratch (۸)، و کل مجموعهٔ `deploy/release/tests` بدون شکست جدید؛ ۶ مورد باقیمانده روی HEAD اصلی PR نیز دقیقاً همین شکست را دارند (نبود `gunicorn`/`cryptography` یا اجرا بهعنوان root در سندباکس). برای ابزارهای نصب، شکست تزریقشده قبل و بعد از هر ۸ گام و crash بدون cleanup آزموده شد و ۴ جهش عمدی در منطق Undo همگی توسط آزمونها گرفته شدند. موارد Django (runner، شواهد GitHub، گارد حالت) فقط با CI قابل اجرا هستند و نتیجهٔ آن در خود PR ثبت میشود.
- **ادعا نشده:** پذیرش عملیاتی، نصب، فعالسازی worker، اجرای واقعی Backup/Restore با ابزار جدید روی میزبان، یا انتشار واقعی با مرکز عملیات. هیچ Merge، تغییر Production، فعالسازی timer یا retention انجام نشده است.
- موانع باز (جزئیات در بخش ۱۲ مرجع): انتشار `main` (۵۹ Commit، REVIEW) از مسیر آنلاین ممکن نیست؛ CI خود Candidate هنوز اجرا نشده؛ Web و worker یک کاربر سیستمعامل هستند؛ Approval بدون کلید امضا و بدون انقضا است.

## مرکز عملیات — تثبیت تأیید مستقل مالک و شتاب‌دهی امن CI/CD — ۲۰۲۶-۱۲-۱۶

- شاخهٔ [Draft PR #60](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/60): `gemini/ci-cd-safe-acceleration`؛ مبنای `main` برابر `e49def72c71129da5eff5c78876c5f3a3186d8f9` و HEAD پیش از اصلاح نهایی برابر `92dd931f16046de318870009403b0f9bef812831` است.
- در [CI #382](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/49829601634)، تست‌های امنیت/تأیید مالک، مالی، سریع، مرورگر، مهاجرت و rehearsal موفق بودند؛ خطاهای shardهای storefront به ماژول‌های legacy بدون تست و خطای shard محتوا به برخورد داده در setup مربوط بودند. پچ اصلاحی Gemini با ۹ فایل و tree دقیق `1a7a8d962e3ed76144cbbb3046405b1f64ef0135` مستقل راستی‌آزمایی شد؛ نتیجهٔ کامل CI نسخهٔ جدید هنوز باید ثبت شود.
- اصلاح محافظه‌کارانهٔ تکمیلی: همهٔ تغییرات CSS (شامل افزودن، حذف و ترکیب با متن) به FULL می‌روند، زیرا تحلیل ایزولهٔ stylesheet اثبات‌کنندهٔ cascade، ارث‌بری و دیده‌شدن واقعی متن نیست. مسیر TEXT_ONLY برای عنوان‌های صریحاً بازبینی‌شدهٔ تاریخچهٔ انتشار حفظ شده است. [معماری و ضوابط](deployment/CI_CD_SAFE_ACCELERATION.md).
- آزمون مستقل محلی روی Python 3.12: ۱۱۳ آزمون ابزارهای CI موفق؛ یک تست runner ساختاریافته و setup مجموعهٔ سازگاری Ops Center به علت نبود Django در محیط اجرا نشدند. آزمون رگرسیون جدید CSS، طبقه‌بندی subprocess، متن واقعی تاریخچه، تطابق رسیدها و کامپایل فایل‌های Python تغییرکرده موفق بودند. آزمون کامل Django/PostgreSQL/Redis و پوشش شش shard باید روی HEAD نهایی در GitHub Actions تأیید شوند؛ این گزارش جایگزین آن نیست.
- هیچ تغییری در Tooling v11، کنترل‌های تأیید مالک، پشتیبان‌گیری، تنظیمات branch protection یا Production انجام نشده است. PR باید Draft بماند؛ ادغام و نصب فقط پس از CI کامل موفق، بازبینی مستقل مالک روی HEAD جدید و اجازهٔ صریح مالک.

### تطبیق بصری A01 با نمونهٔ V4

در Draft PR #40، پوستهٔ روشن، نوار ابزار باریک، پنل گروه‌بندی‌شدهٔ عناصر، کنترل‌های انتخاب و گفت‌وگوهای چیدمان و ویرایش از مرجع V4 پیروی می‌کنند. پرچم Pilot همچنان مرز این تغییر رابط است. قالب و محتوای زندهٔ فروشگاه، وضعیت ذخیره و ابزارهای انتشار، پیش‌نمایش، تاریخچه و بازیابی از R4 می‌آیند. پذیرش بصری مالک پیش‌نیاز پذیرش دستی جریان A01 است.

### بازبینی ارائهٔ Stage 2 بر مبنای V4

در [Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40)،
فهرست دستگاه‌ها، بزرگ‌نمایی بوم، نشان ابعاد انتخاب، کارت‌های دسته‌بندی‌شده و گروه‌های بازشوندهٔ Inspector از ساختار V4 استفاده می‌کنند. انتخاب‌گر رنگ و اسلایدر و مقدار دقیق به همان فیلدهای معتبر ترکیب متصل‌اند. تنظیمات، تاریخچه، پیش‌نمایش، انتشار و بازیابی همچنان از مسیر موجود R4 عبور می‌کنند. این تغییر migration ندارد. پذیرش بصری مالک در انتظار بازبینی است.

| دستهٔ V4 | نوع | نگاشت در این مرحله |
| --- | --- | --- |
| ساختار | `container` | عنصر تولیدی ترکیب |
| ساختار | `section` | افزودن بخش موجود R4 |
| ساختار | `group` | گروه چیدمان موجود R4 |
| ساختار | `frame`، `divider`، `spacer`، `shape` | کنترل درج مستقل در ترکیب Stage 2 ارائه نمی‌شود |
| متن و رسانه | `text`، `icon` | عناصر تولیدی ترکیب |
| متن و رسانه | `heading` | عنوان در تنظیمات بخش‌های موجود |
| متن و رسانه | `image` | تصویر و انتخاب رسانه در R4 قدیمی. نوع تصویر در قرارداد ترکیب وجود دارد و درج مستقیم از این کتابخانه ارائه نمی‌شود |
| متن و رسانه | `logo` | تنظیم لوگوی سربرگ موجود |
| لینک و ناوبری | `link`، `button` | عناصر تولیدی ترکیب |
| لینک و ناوبری | `social_link` | لینک اجتماعی در تنظیمات بخش‌های قدیمی |
| لینک و ناوبری | `menu`، `menu_item`، `search`، `account`، `cart` | اجزای ناوبری یا خدمات موجود فروشگاه، بیرون از کتابخانهٔ ترکیب |
| عناصر محصول | `product_image`، `product_title`، `product_price`، `product_old_price`، `product_discount`، `product_stock`، `product_variants`، `add_to_cart`، `wishlist` | اتم‌های مستقل برای بررسی در Stage 3 |

### اندازه و ظاهر عناصر مستقل در Stage 2

- مبنای بازبینی [Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) نسخهٔ `d9e911fa` و [CI #154](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46885936010) است. هر ده کار CI #154 موفق شدند.
- اندازهٔ مستقل روی عرض و ارتفاع با حالت‌های اندازهٔ محتوا، ثابت و پر کردن فضا در سند ترکیب ذخیره می‌شود. دستگیره‌ها یک بار در پایان کشیدن ذخیره می‌کنند. محدودیت‌ها و ظاهر در سرور اعتبارسنجی می‌شوند و بوم، پیش‌نمایش و فروشگاه از رندر مشترک استفاده می‌کنند.
- چرخاندن ستون‌ها به ردیف در یک دستگاه به‌صورت پیش‌فرض ارتفاع محتوامحور دارد. نسبت‌های عمودیِ انتخاب‌شده قابل ذخیره‌اند. فضای خالی لازم برای انتخاب خانه فقط در ویرایشگر اضافه می‌شود.
- آزمون مرورگری A01 در CI این PR از مرورگر موجود در مرحله QA استفاده می‌کند و تصاویر جریان انتشار و بازیابی دادهٔ آزمایشی را ثبت می‌کند. بازبینی تطبیقی نمونهٔ V4 و پذیرش دستی مالک همچنان لازم است. این تغییر مهاجرت داده ندارد.

### قرارداد تطابق بصری V4 در Studio

پذیرش بصری Stage 2 در [Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) باز است. [ماتریس اولیهٔ اختلاف‌ها](ui/STUDIO_V4_MISMATCH_LEDGER.md) و ثبت خط مبنای Chromium برای مقایسه اضافه شدند. داده و حالت مشترک برای مقایسهٔ پذیرش هنوز لازم است. پذیرش بصری مالک صادر نشده است.

### Stage 2 پس از CI #163

PR #40 در وضعیت Draft است. [گزارش تشخیص محدودیت زمانی Tenant](ui/STAGE2_CI163_DIAGNOSIS.md) زمان‌های ثبت‌شده، محدودهٔ تست‌ها و علت نبود لاگ در اجرای لغوشده را مستند می‌کند. ثبت زندهٔ لاگ و زمان‌بندی کارگرها برای اجرای بعدی اضافه شد. [دفتر اختلاف‌های V4](ui/STUDIO_V4_MISMATCH_LEDGER.md) همچنان ۱۹ گروه باز دارد. پذیرش بصری مالک صادر نشده است.

### Stage 2 batch پس از اصلاح مشاهده‌پذیری CI

در Draft PR #40، ساختار نوار محیط، نوار ابزار، ریل، لایه‌ها و کتابخانه از V4 گرفته شد و شبکهٔ بوم و تغییر اندازهٔ هم‌زمان دو محور از مسیرهای موجود R4 استفاده می‌کنند. عملیات کارخانهٔ قالب مطابق نقشهٔ مراحل در این نسخه فعال نشده است. در آزمون‌های پایین‌دستی نتایج تغییرناپذیر WebP بازاستفاده می‌شوند و آزمون‌های واقعی تغییر فرمت و کاشت مجدد پوشش خود را حفظ کرده‌اند. [شواهد و اختلاف‌های باز](ui/STUDIO_V4_MISMATCH_LEDGER.md).

### پیش‌نمایش مستقیم رابط V4 برای Stage 2

در شاخهٔ Draft PR #40، مسیر محلی `/admin-portal/storefront-builder/r4/v4-visual-preview/` برای بازبینی ظاهر از فایل مرجع V4 اضافه شد. فایل مرجع و مسیر فعلی R4 حفظ شده‌اند. دسترسی فقط در محیط توسعه و با مجوز مدیریت چیدمان همان فروشگاه ممکن است. داده‌ها و تعامل‌های این پیش‌نمایش آزمایشی‌اند و به عملیات ذخیره، انتشار یا مدیریت قالب R4 متصل نیستند. جزئیات در [دفتر اختلاف‌های V4](ui/STUDIO_V4_MISMATCH_LEDGER.md) ثبت شده‌اند. پذیرش بصری مالک صادر نشده است.

### کتابخانهٔ بخش‌های آماده در رابط Stage 2

پنل Section Library برای R4 از فهرست مجاز همان صفحه و مسیر موجود درج استفاده می‌کند. [نقشهٔ قابلیت‌ها](ui/STAGE2_R4_SECTION_CAPABILITIES.md) همهٔ ۴۰ نوع بخش ثبت‌شده، ۹ الگوی ردیف، نمونه‌های آماده و ۶۹ پیش‌تنظیم فروشگاه را ثبت می‌کند. کاربرد عملی پیش‌نمایش مستقیم V4 و تکمیل پذیرش عملکردی هنوز جداگانه بررسی می‌شوند.

### اتصال مستقیم آزمایشی V4

مسیر توسعهٔ محلی `/admin-portal/storefront-builder/r4/v4/` پوستهٔ مرجع را به بوم و فرمان‌های R4 متصل می‌کند. مسیر فعلی R4 و فایل مرجع حفظ شده‌اند. پوشش عملکردی و محدودیت هر بخش در [نقشهٔ قابلیت‌ها](ui/STAGE2_R4_SECTION_CAPABILITIES.md) ثبت شده است. پذیرش عملکردی Stage 2 باز است.

### ممیزی کاربردپذیری Studio V4

سناریوها، موانع پذیرش و تفاوت ترکیب آزاد با واریانت‌های تجاری در [ممیزی کاربردپذیری](ui/STAGE2_V4_USABILITY_AUDIT_FA.md) ثبت شده‌اند. Stage 2 همچنان باز است.

### جایگاه‌های ترکیب آزاد و نشست ویرایش V4

جایگاه‌های جدید و اتصال عناصر به دادهٔ واقعی فروشگاه، در همان مسیر آزمایشی V4 و قرارداد R4 توسعه یافته‌اند. [ممیزی کاربردپذیری](ui/STAGE2_V4_USABILITY_AUDIT_FA.md) دامنهٔ بررسی و محدودیت‌ها را ثبت می‌کند. Stage 2 همچنان باز است.

### اصلاح همگام‌سازی بوم و توسعهٔ چیدمان V4

در ادامهٔ کامیت محلی `a05279024760dc69c1d0461310fca02c332a9af9`، لایه‌ها از سند پیش‌نویس رسم می‌شوند و انتخاب در زمان بارگذاری تا دریافت بوم همان بازبینی نگه داشته می‌شود. آزمون A01 این ترتیب را با توقف عمدی درخواست بوم بررسی می‌کند. قاب آزاد، گروه‌بندی هم‌سطح و نسخه‌های مستقل اجزا و بخش‌های ذخیره‌شده از مدل نسخه‌دار R4 استفاده می‌کنند. [ماتریس تطابق عملکردی](ui/V4_FUNCTIONAL_PARITY_MATRIX.md) شواهد و موارد باز را ثبت می‌کند. پذیرش Stage 2 و انتشار انجام نشده‌اند.

### اتصال تجاری عناصر مستقل و خروجی V4

در ادامهٔ کامیت محلی `be2749b31988f4f406b6ffc118950381f520142c`، اتصال محصول در سند R4 و در هر نمونهٔ کامپوننت ذخیره می‌شود. نصب مستقیم قالب با تأیید صریح، تعویض و انتشار R4 را در یک تراکنش اجرا می‌کند. خروجی HTML از رندر پیش‌نویس ساخته می‌شود و عملیات تعاملی از آن حذف شده‌اند. [ماتریس تطابق](ui/V4_FUNCTIONAL_PARITY_MATRIX.md) تفاوت‌ها و موارد باز را ثبت می‌کند. Stage 2 همچنان باز است.

### محورهای تنوع، مسیرهای چیدمان و دانلود V4

در ادامهٔ کامیت `76b3e243cbb07972adf80383d65cb141feb19be3`، خرید از اجزای مستقل محصول از انتخاب جداگانهٔ ویژگی‌ها، قیمت و تصویر تنوع و اعتبارسنجی سبد R4 استفاده می‌کند. کنترل‌های چیدمان تعداد خانه‌ها و نسبت مسیرها را تغییر می‌دهند و هنگام کاهش تعداد، محتوای خانه‌های حذف‌شده حفظ می‌شود. آزمون Chromium فایل‌های خروجی JSON و HTML را واقعاً روی دیسک ذخیره کرد. [ماتریس تطابق](ui/V4_FUNCTIONAL_PARITY_MATRIX.md) شواهد و موارد باز را ثبت می‌کند. پذیرش Stage 2 هنوز کامل نیست.

### نقطهٔ ادامهٔ چرخهٔ Master Studio

در Draft PR #40، کار محلی از `6c7c011c610d34ef0989887463ed50739dcaa239` ادامه یافته است. فهرست Master برای مدیر مجاز، پیش‌نویس ترکیب R4 و نسخه‌های منتشرشدهٔ مستقل دارد. مسیر ساخت، واردکردن قالب R4، تغییر مشخصات، پیش‌نمایش، انتشار، کپی و آرشیو متصل شده است. اتصال بوم Master، گردش Gallery برای انتشارهای Master و آزمون‌های تطابق کامل باز هستند. [ماتریس و دفتر ادامهٔ کار](ui/V4_FUNCTIONAL_PARITY_MATRIX.md)

### اتصال بوم Master و نصب نسخه‌های Gallery

بوم ویرایش ترکیب Master از همان موتور، Inspector و Layers استودیوی مشتری استفاده می‌کند و پیش‌نویس، Undo/Redo و Restore مستقل دارد. نسخهٔ صریحاً منتشرشده در Gallery با شناسهٔ ثابت نصب می‌شود و نسخه‌های قبلی به‌صورت خودکار عمومی نمی‌شوند. آزمون‌های متمرکز، ویرایش Master و نصب روی سه فروشگاه را بررسی کردند. تبدیل فرمت اصلی V4 و قالب‌های ثبت‌شده، پوشش کامل ماتریس و CI نهایی باز هستند.

### واردکردن JSON اصلی V4 در Master

ادامهٔ محلی از `85f01f4673c7858728e6f50c5e83ddb64eeb97c3` برای Draft PR #40. Master می‌تواند سند اصلی تک‌صفحه‌ای را در محدودهٔ فیلدهای قابل نمایش R4 به پیش‌نویس قابل انتشار تبدیل کند. مسیر نامعتبر یا ناسازگار در رابط مشخص می‌شود و پیش‌نویس ناقص ذخیره نمی‌شود. واردکردن کامل فایل‌های چندصفحه‌ای و تبدیل قالب‌های ثبت‌شده هنوز باز است. قالب‌های ثبت‌شده علاوه بر درخت ترکیب، تنظیمات و بخش‌های تجاری دارند. انتقال کامل باید هر دو را در نسخهٔ مستقل Master حفظ کند. [ماتریس تطابق و نتایج](ui/V4_FUNCTIONAL_PARITY_MATRIX.md)

### واردکردن چندصفحه‌ای در Master

ادامهٔ محلی از `80973e8f0ca34a9badd1feade649e6f3d753df7d` برای Draft PR #40. صفحه‌ها با مسیر یکتا و ناحیه‌های متعلق به همان صفحه در سند R4 ذخیره می‌شوند. آزمون Chromium انتخاب صفحه و سربرگ مشترک، اختصاصی و پنهان را در مرجع و Django مقایسه کرد. انتشار عمومی Gallery برای این سندها تا پشتیبانی مسیرهای مشتری غیرفعال است تا نصب باعث نادیده‌گرفتن صفحه‌ها نشود. تبدیل قالب‌های ثبت‌شده و آزمون‌های باقی‌مانده در [ماتریس تطابق](ui/V4_FUNCTIONAL_PARITY_MATRIX.md) باز است.


## ادامهٔ Stage 2 V4 در Draft PR #40

کار از HEAD منتقل‌شدهٔ `3510fc1c077ece197e2a473c5c1c33d51f51a7e7` و درخت پیاده‌سازی تأییدشدهٔ `d01775ede680ed1d4e0ec49901d7effe9309df23` ادامه یافت. مسیریابی صفحه‌های منتشرشده، انتخاب صفحه در Customer Studio و انتقال صفحه‌ها همراه ناحیه‌های آن‌ها از Gallery به R4 اضافه شدند. مسیرهای موجود فروشگاه و پنل در اولویت‌اند و قالبی با مسیر متداخل قابل انتشار در Gallery نیست. رجیستری‌ها همچنان ۴۰ نوع بخش، ۹ الگوی ردیف و ۶۹ پیش‌تنظیم فروشگاه دارند. [شواهد و موارد باز](ui/V4_FUNCTIONAL_PARITY_MATRIX.md).

### پیاده‌سازی گروهی V4 در Draft PR #40

ادامه از `770b9f50e10736f35f549455aeeded7d16d56405`. مدیریت صفحه و ناحیه‌های مشترک یا مستقل (مرجع V4، بخش Pages)، Design System و ویژگی‌های واکنش‌گرا (بخش‌های Design System و Inspector)، قالب‌های ثبت‌شده با پایهٔ تجاری R4 (بخش Master و Gallery)، و دو الگوی ترکیبی Section Library به Studio متصل شدند. آزمون‌های `test_composition_pages`، `test_composition_design`، `test_master_registered_templates` و آزمون‌های مرورگر Studio رفتار را پوشش می‌دهند. ویرایش پوشش ترکیبی Master روی قالب ثبت‌شده ممکن است. تبدیل کامل ردیف‌های تجاری به عناصر مستقل و پوشش کامل ویژگی‌های رسانه، حالت‌های تعاملی و پیوندهای مؤلفه‌ها همچنان باز است. مرجع HTML بدون تغییر است. پذیرش و انتشار نهایی باز هستند.

### ادامهٔ بدون بارگذاری مجدد ویرایش مسیرهای چیدمان V4

نقطهٔ شروع [Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40) در شاخهٔ `codex/r4-composition-foundation` برابر `13bae87ebb77dfd40013d8309b93ca1eaba57764` است. پیش‌تنظیم چیدمان، تقسیم خانه، تغییر نسبت با ماوس یا عدد و افزودن، حذف و هم‌اندازه‌کردن خانه‌ها پس از پاسخ موفق R4 فقط بوم را تازه می‌کنند. با حذف خانهٔ خالیِ انتخاب‌شده، کانتینر والد انتخاب می‌شود. migration لازم نیست.

آزمون‌های Django مسیر تغییر R4، صفحات ترکیب، Master، رسانهٔ قابل‌انتقال و جداسازی کتابخانه‌ها را پوشش دادند. Chromium چرخهٔ Master، نصب Gallery در سه فروشگاه و ذخیرهٔ منبع محصول در Customer Studio را اجرا کرد. [دفتر اختلاف‌های V4](ui/STUDIO_V4_MISMATCH_LEDGER.md) شواهد تصویری تشخیصی را ثبت می‌کند. تطابق بصری و پذیرش کامل Stage 2 باز است. تأیید مالک برای HEAD شروع ثبت شده است و Workflow سیاست برای همان SHA با `startup_failure` پیش از اجرای هر Job متوقف شده است.

### اصلاح جست‌وجوی منبع تجاری در Inspector

checkpoint چیدمان در Draft PR #40 در `91d5da1797a04c0d48e5823d99ea938d53ed983d` ثبت شد. درخت آن با کامیت محلی آزموده‌شده یکسان است. Inspector هم‌اکنون هنگام تغییر عبارت جست‌وجو یا حالت منبع، نتیجهٔ قبلی را از انتخاب خارج می‌کند و پاسخ درخواست قدیمی را کنار می‌گذارد. آزمون Chromium انتخاب محصول، جلوگیری از ثبت نتیجهٔ قدیمی، ترتیب ذخیره‌شده و حفظ نشست ویرایش را بررسی کرد. [ادامهٔ کار Stage 2](ui/STAGE2_V4_HANDOVER.md) شامل مسیر اجرای fixture همسان و آزمون‌های باقی‌مانده است.

### ادامهٔ Stage 2 روی Draft PR #40

از HEAD تأییدشدهٔ `ff2ff1d1739d153eefcd66b2933b3ae575a003d1`، آزمون مشترک Chromium پیش‌نمایش Gallery را در دو عرض و Inspector و منوی چیدمان Customer Studio را در عرض ۱۰۲۴ ثبت و بررسی کرد. آزمون Chromium 158 یک مورد موفق داشت. نتیجهٔ اندازه‌گیری در [دفتر اختلاف‌های V4](ui/STUDIO_V4_MISMATCH_LEDGER.md) و ادامهٔ کار در [چک‌لیست تحویل](ui/STAGE2_V4_HANDOVER.md) ثبت شده است. هر ۱۹ گروه باز است. تأیید بصری مالک هنوز انجام نشده است.

پیش‌نمایش نسخهٔ منتشرشدهٔ Customer Studio در همان پنجرهٔ پیش‌نمایش Studio و از مدیریت نسخه‌ها در دسترس است. دو آزمون مرورگر، انتشار، مشاهده در دو عرض و استقلال نسخهٔ منتشرشده پس از بازگردانی پیش‌نویس را بررسی کردند. هشت آزمون Django مسیر پیش‌نمایش و مجوز دسترسی را بررسی کردند. [دفتر اختلاف‌های V4](ui/STUDIO_V4_MISMATCH_LEDGER.md) شامل اندازه‌گیری حالت‌های جدید است. پذیرش Stage 2 و آزمون دستی ویندوز همچنان باز است.

Stage 2, Draft PR #40: grouping and ungrouping refresh the active canvas without navigating the Studio workspace. The focused Chromium editing test passed. Visual acceptance, exact-HEAD policy and production release remain separate gates.

### Universal Template Factory Mission 2

Local work on Draft PR #40 starts from the reconstructed Gemini tree
`e023f8d9e3f27bfd4a88ac2faab063492fb086ef`. Contract schema 3.0 separates
instruction language, storefront locale and direction. Both instruction
renderers embed the same canonical technical contract. ZIP preflight and
conversion enforce route uniqueness. Diagnosis totals reconcile across
scan, compile and blocking entries, and the Importer can download every
detected entry. The six-industry fixture matrix covers both storefront
locales, Master Gallery installation and Customer R4 mutations. See
[Mission 2 verification](standard/MISSION_2_VERIFICATION.md) for commands
and acceptance limits.

### Universal Template Factory Mission 3

The local continuation of Draft PR #40 adds a reproducible Iran Suit
recovery with a separate negative fixture, a native Gallery and history
regression, and an extension of the responsive browser matrix to every
authored route. [Mission 3 verification](standard/MISSION_3_VERIFICATION.md)
describes the workflow and evidence boundaries. The owner review, external
authoring, remote CI and production gates remain separate.

### Universal Template Factory Mission 4

Draft PR #40 continues locally from the Mission 3 candidate. The correction
exports identify the current registry, requirement IDs, canonical routes
and assets to preserve. The generated contract directs message submission
to a published store content page with the platform contact form enabled.
The recovered Iran Suit workflow exercises two independent Gallery
installations and reads catalog changes without reimporting the source.
The Importer applies the native track limit to both page roots and nested
containers by grouping excess siblings in source order.

### Draft PR #40 — Owner QA Integrated 9-Defect Repair Batch

Integrated repair batch on `codex/r4-composition-foundation` resolving all nine
documented owner QA defects (`B01-01`, `A05-02`, `A05-01`, `A01-01`, `A01-02`,
`A01-03`, `A01-04`, `A03-01`, `A05-03`):

- **B01-01**: Repaired unclosed `<input>` tag in `collections.html` so the New Collection action renders as a valid, separate, enabled link.
- **A05-02**: Computed tenant-scoped public collection URLs (`resolve_storefront_url_for_store` + `catalog:collection-detail`) in `apps/dashboard/views.py` and rendered them in `collections_table.html`.
- **A05-01**: Gated product discount strikethrough in `products_table_inner.html` on `product.is_discount_active and product.final_price < product.price`.
- **A01-01, A01-02, A01-03**: Implemented an independent superuser-only Platform Master Studio under `/template-factory/studio/...` backed by an internal platform master store (`rastisi-platform-master`, excluded from merchant store counts/lists), removing the hard dependency on merchant stores for Master authoring.
- **A01-04**: Added live `compute_master_metrics()` across Platform Admin Hub, Master API, and V4 Studio (`renderMasterStats`) while keeping all 69 registered presets available in Master authoring and preserving the 19-template customer-selectable gallery policy.
- **A03-01, A05-03**: Restored full 10-tab Store workspace navigation (`default_tab="collections"`), routed customer design links to V4 Studio when enabled, guarded legacy Master controls behind `is_superuser`, and redirected legacy `/storefront-builder/r4/` paths to V4 while preserving R4 backend APIs, data, and history.

- **Independent Review Hardening (R01–R06)**:
  - **R01**: Strictly isolated Platform Master authoring to authorized Platform Admin hosts (`/template-factory/studio/...`); blocked obsolete tenant Master endpoints (`404`, zero DB mutation) even for superusers; redirected superuser `?env=master`/`?master=<id>` safely to Platform Admin host while keeping tenant `private=True` library and gallery install intact.
  - **R02**: Sealed internal platform store identity (`apps/stores/internal_store.py`, `rastisi-platform-master` / `platform-master-internal`), reserved identifiers at provisioning and subdomain normalization, failed closed (`PlatformMasterStoreCollisionError`) on collision without absorbing or hiding merchant stores, and excluded the sealed internal store from merchant counts, lists, lifecycle endpoints, and host resolution.
  - **R03**: Enforced coherent media and store ownership for pre-upgrade platform Master templates (reading already-referenced historical assets from `template.store` while storing new uploads on `platform_store`, explicitly rejecting unreferenced private merchant assets on edit, and preserving immutable releases and two-store isolation).
  - **R04**: Unified normalized dirty-state comparison (`_normalized_publish_snapshot`) across Hub metrics and per-template summaries covering `document`, `name`, `industry`, `style`, `thumbnail_page`, and `registered_preset`.
  - **R05**: Made Platform Master Gallery strictly read-only (`پیش‌نمایش` only) and fixed `refreshGallery()` to classify registered presets explicitly via `source === 'registered_preset'` with atomic release replacement.
  - **R06**: Preserved safe `200` legacy fallback when `RASTISI_R4_COMPOSITION_ENABLED=True` and `RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED=False`, and preserved all deep-link query parameters (`panel=structure|appearance|header|footer`, `open=templates`, `page`, `resource`).

Owner functional, visual, Windows local-preview, remote CI, and merge/deploy gates remain separate.

### Draft PR #51 — Stage 3 Custom Domain Infrastructure Completion (INF-01..INF-14)

Consolidated server-side infrastructure hardening on `kiro/custom-domain-management-center` (Draft PR #51, preserving `main` `ad8188fb75f544b2848ff8319be905d59cce3629` and prior Stage 3 commit `cef32380bc130f7c8c1196adf3ba111a304fa05a`):

- **INF-01 (CI #422 unauthorized skips)**: Relocated the 6 external-prerequisite edge/Pebble/Certbot/scale modules from `apps/stores/tests/` to `apps/stores/tests_edge/` (without `test_` filename prefixes so `tenant_commerce` discovers only runnable Django tests, while `.github/workflows/domain-edge-integration.yml` executes them explicitly). Zero changes to `tools/ci/test_gate.py`, `tools/ci/tiers.json`, or `tools/ci/verify_shard_coverage.py`.
- **INF-02, INF-03, INF-11 (DNS planner, diagnostics, Cloudflare adapter, provider verification)**: Fixed all 10 reproduced planner/diagnostics/guidance defects (protected intent rejection, CNAME exclusivity vs MX/NS/SOA, unrelated TXT coexistence, mixed valid+invalid A blocking, 1-to-1 unique record updates + typed canonical comparison + case-sensitive TXT + IPv6 canonicalization, authoritative TXT disagreement, IPv6-only targets, CNAME terminal IP validation, safe guidance wording). Preserved Cloudflare Auto TTL (`1`), `proxied`, and `comment` metadata with token redaction; hardened `provider_verification.py` with run-specific labels, `TestZoneGuard` update+delete ownership checks, and zero-write collision aborts.
- **INF-04, INF-05, INF-08 (Capability gating, durable journal, assisted connection)**: Strengthened `register_adapter()` verification schema (`adapter_version`, `valid_until`, `all_passed`, `checks_passed`), kept `VERIFICATION_RECORDS = {}` fail-closed, added explicit customer zone re-consent (`confirm_approved_zone`), refactored `domain_assist_service.guarded_write()` to persist credential-free `in_flight`/`committed`/`failed`/`ambiguous` journal entries without holding DB locks across external HTTP I/O, separated help-task completion from technical verification, allowed scoped repair help for degraded/down active domains, and ensured `process_domain_edge` expires due assist requests even without `RASTISI_EDGE_SPOOL_DIR`.
- **INF-06, INF-07 (Monitor, routing unification, storefront identity)**: Fixed `domain_monitor_service.check_now()` lock order (`StoreDomain` before `DomainInfrastructure`) and kept monitoring `WAITING` when provisioning enqueue raises a retryable error. Unified `check_dns_routing()` with strict RRset rules (rejecting mixed valid+invalid A, supporting IPv6-only targets). Enforced fresh store-bound storefront identity, non-expired certs, edge generation match, and zero ambiguous writes on readiness/activation while preserving owner-only OTP and single-use grants.
- **INF-09, INF-10 (Merchant lifecycle, truthful state, preview onboarding)**: Added owner-authorized merchant cancel/disconnect/reconnect routes (`settings/domain/<id>/cancel/`, `disconnect/`, `reconnect/`), durable `pending_edge_cleanup` intent on edge queue failure, truthful `customer_state()` (never masking suspension/degraded/down health behind `active`), canonical `contract_payload()` for the separate UX account, and legitimate onboarding completion in `prepare_domain_preview.py` via `store_template_service` + `onboarding_publish_service.complete_onboarding`.
- **Remaining external gates (not executed in sandbox)**: GitHub Actions FULL CI + exact-HEAD owner policy confirmation comment, Windows local preview execution, live Cloudflare test-zone verification, isolated public staging deployment, and manual 5,000-domain scale test.

### Draft PR #51 — Final Independent Review Corrections (R01–R12)

Implemented on `kiro/custom-domain-management-center` on top of `a39c7b258f1349232d66c05250ca36e2a81137e1`:

- **R01 (Domain Assist cancellation vs external write):** `domain_assist_service.cancel()` records `cancellation_pending` instead of closing while an `in_flight` write is unresolved; `_evaluate_write()` blocks new writes while pending; `guarded_write()` Phase 3 revalidates request status, domain status, and `edge_generation` (never silently marking stale completions `committed`) and finalizes pending cancellation once no `in_flight` write remains; `complete()` refuses closing while `in_flight`.
- **R02 (Recoverable durable journal):** Added bounded `IN_FLIGHT_LEASE_SECONDS` (`300`), `attempt_id`, `lease_expires_at`, and `sweep_abandoned_in_flight()` (also invoked from `expire_due()`). Switched `_record_fingerprint()` to full 64-char SHA-256. `reconcile_journal_entry()` now enforces `_acts_for` (assigned specialist or supervisor), timezone-aware fresh `observed_at` not predating `started_at`, full SHA-256 postimage + `record_id` for `committed`, and structured absence/preimage proof (rejecting bare booleans) for `failed`.
- **R03 (Global PostgreSQL lock order):** Standardized `StoreDomain -> DomainInfrastructure -> DomainOperation -> DomainAssistRequest` across `domain_provisioning_service.py`, `domain_center_service.py`, `domain_assist_service.py`, `domain_monitor_service.py`, and `domain_verification_service.py`. Added 5 barrier-synchronized PostgreSQL `TransactionTestCase` tests in `GlobalLockOrderPgBarrierTests` (`test_domain_pg_concurrency.py`).
- **R04 (Failed REMOVE & safe reconnect):** `_enqueue_disconnect_cleanup()` retains `pending_edge_cleanup` with `status="queued"` and `operation_id` until `REMOVE` succeeds (`_on_success`). Terminal `REMOVE` failures record `status="failed"`. `retry_failed()` preserves `REMOVE` instead of substituting `PROVISION`. Both `reconnect()` and `merchant_reconnect_domain()` refuse `Infra.FAILED` and pending/failed cleanup.
- **R05 (Strict DNS RRset verification):** `check_dns_routing()` always queries `A`, `AAAA`, and `CNAME`, rejecting unexpected address families, unexpected/conflicting `CNAME`, and resolver errors while preserving IPv6-only targets.
- **R06 (Truthful active state):** Unified active/readiness checks across `customer_state()`, `contract_payload()`, `status_payload()`, `advance_domain_connection()`, and `completion_evidence()` for routing, TLS, cert expiry, suspension, `FAILED`/`REMOVING`/`REMOVED`, degraded/down health, and unresolved provider writes.
- **R07 (Audited rollback authorization):** Added `rollback_of_key` to `guarded_write()` and `rollback_mode=True` in `guard_for()` so rollback restores the exact recorded `before` image (with TTL/proxied/comment) only when the live record matches the committed `after` image.
- **R08 (Zone confirmation authorization):** `confirm_approved_zone()` locks `StoreDomain` before `DomainAssistRequest`, verifies same store, enforces current store owner (`_require_current_owner`), rejects specialists/operators acting as customer, and audits `approved_by`.
- **R09 (Cloudflare/provider safety):** Added exact dedicated test-zone allowlist enforcement (`RASTISI_CLOUDFLARE_TEST_ZONE_ALLOWLIST` / `allowed_test_zones`) and explicit `revoke_access_ok` check in `provider_verification.py` and `verify_provider_adapter.py`. `VERIFICATION_RECORDS` remains `{}` (fail-closed).
- **R10–R11 (Windows wrapper & CI):** Pinned exact candidate SHA, origin check, clean status check, Python/Django checks, simulated DNS/HTTPS isolation, and credential neutralization in `Start-PR51-Stage3-Acceptance.ps1`. All 6 relocated edge/Pebble modules remain explicitly wired in `.github/workflows/domain-edge-integration.yml`.
- **Verified locally (SQLite / static) vs pending external gates:** Local SQLite tests, `verify_shard_coverage.py`, `secret_scan.py`, YAML parsing, and `git diff --check` are executed on the candidate SHA. Live PostgreSQL barrier tests, native Windows PowerShell 5.1 parse/launch, GitHub FULL CI, live Cloudflare test-zone verification, public Linux staging/CA, and the manual 5,000-domain scale test remain pending external gates.

### Draft PR #51 — Final Engineering Completion (F01, F02, F03 & Operational Acceptance)

Implemented on `kiro/custom-domain-management-center` on top of `42ace8d476fcd8096cb87fdc31fc261c0f19d30b`:

- **F01 (DNS recovery lifecycle & owner-authorized historical reconciliation):** Wired `sweep_abandoned_in_flight(limit=100, deadline=...)` into both `expire_due()` and `process_domain_edge` (both spool-configured and unconfigured branches) with a bounded 7-day closed-request lookback, canonical domain-first locking, pending-cancellation finalization, and late-worker overwrite protection. Added `authorize_historical_reconciliation()` bound to all 11 required fields (store, domain, hostname, ownership period, ownership generation, historical request, provider, approved zone, operation attempt, exact record scope, expiry) without ever reactivating historical write authorization (`read_only=True`, `write_guard=None`), plus safe escalation (`escalate_unresolved_operation()`), dashboard owner consent endpoint (`settings_domain_assist_recovery_consent`), operator `assist_escalate` action, and 12 PostgreSQL regression tests covering all 16 F01 scenarios (including 4-thread concurrent PostgreSQL worker execution).
- **F02 (Fail-closed runtime provider integration boundary & Iranian provider matrix):** Added `ScopedCredentialStore` (file-backed outside DB/repo, request/store/domain/provider/zone-bound, expiring, revocable with disk scrubbing, rejecting account-wide tokens) and `configure_runtime_providers_from_settings()` wired in `StoresConfig.ready()` (fail-closed by default, rejecting unverified/dry-run/version-mismatched/global-token configs). Documented Iranian DNS providers (ParsPack, IranServer, MihanWebHost, ArvanCloud) in `docs/domains/IRANIAN_PROVIDER_CAPABILITY_MATRIX.md` with guided manual and assisted fallbacks.
- **F03 (Bound destructive offline release path & isolated PostgreSQL 15 migration rehearsal):** Extended `deploy/release/offline_release.py` (leaving online `rastisi_release.py` unchanged) to support explicitly authorized `migration_level="DESTRUCTIVE"` only when bound to exact `from_sha`, `to_sha`, `tree_sha`, `artifact_sha256`, `lock_sha256`, `backup_record_sha256`, `inventory_sha256`, `migrations`, `destructive_ack_phrase == I-ACCEPT-DESTRUCTIVE-MIGRATION-<to_sha[:12]>`, `recovery_point_ref`, and `owner_destructive_approval_ref`, with full audit logging and unit tests. Executed isolated PostgreSQL 15 migration & `pg_restore` rollback rehearsal from baseline `c4073b7` (`stores.0020`/`cart.0009`) to candidate HEAD (`stores.0035`/`cart.0010`).
- **Operational acceptance & remaining external gates:** Verified all 22 real Nginx 1.22.1 + Edge Agent service continuity and fault-recovery tests (zero errors across live guard hosts), scheduling configuration (`deploy/cron/rastisi.crontab` and `deploy/domains/examples/rastisi-domain-agent.{service,timer}`), and clean customer UI templates. Live Cloudflare test-zone verification, public staging/Let's Encrypt CA verification, GitHub Actions FULL CI, and native Windows PowerShell 5.1 execution remain **EXTERNALLY BLOCKED** pending external credentials/hosts.


### Draft PR #51 — Final Targeted Closure & Freeze (on top of `c7ae88d`)

- **Recovery worker starvation fixed (`domain_assist_service.py`)**: Replaced fixed `[:100]` `updated_at` scan with starvation-free keyset pagination + fair wrapping cursor (`SWEEP_CURSOR_CACHE_KEY`), PostgreSQL JSONB pre-filtering (`in_flight` / `cancellation_pending`), eligible-only budget counting, and removal of the 7-day drop cutoff on abandoned `in_flight` rows so prolonged downtime never strands historical operations.
- **Recovery authorization freshness fixed (`domain_provider_connection.py`, `domain_assist_service.py`)**: `reconcile_from_provider()` now stamps `observed_at` AFTER provider I/O completes and delegates commit-time clock evaluation to `reconcile_journal_entry()` AFTER final transaction row locks are acquired, rejecting grants or requests that expire during provider I/O or lock wait without ever authorizing writes.
- **Customer & Operator recovery UI connected (`domain_wizard_service.py`, `settings_domain.html`, `platform_admin_domain_center.py`, `domain_center_detail.html`)**: Wired concise Persian owner read-only recovery consent controls (CSRF-protected POST to `settings-domain-assist-recovery-consent`) and operator readback (`recovery_grant_id` pass-through for historical grants) + `assist_escalate` controls with view-level tests.
- **Runtime credential safety hardened (`domain_provider_connection.py`, `CLOUDFLARE_VERIFICATION_PROCEDURE.md`)**: Enforced private POSIX directory/file ownership & `0700`/`0600` permissions (rejecting symlinks), controlled issuance + provider-verified least-privilege scope metadata (`scope_verified_via == "provider_api_verify"`, `token_permissions`, bounded TTL, optional live `scope_verifier`, never relying on self-declared `account_wide=False`), atomic `0600` token-scrubbing revocation, and standardized setting name `RASTISI_DOMAIN_PROVIDER_RUNTIME`. Live automation remains disabled until authorized live verification succeeds.
- **Release boundary clarified (`STAGING_RUNBOOK.md`)**: Preserved bound destructive offline release mechanism and untouched online `rastisi_release.py` protections; explicitly scoped local PostgreSQL 15 rehearsal to synthetic schema upgrade, backfill, counts, and restoration, keeping zero-downtime production installation and full live payment callback/order cutover as mandatory staging acceptance gates.

### 2026-12-28 — Offline release incident follow-up (tooling 17 candidate)

Production release `4d4d74caa6df` applied 16 cart/store migrations and was
reopened after a controlled recovery. Two confirmed service-gate failures
were inaccessible root-only run-directory traversal and oversized
release metadata (42,866 bytes against 16,384). A close observation/operation
timeout also interrupted the controller after the live fence was established;
the exact timed-out command is not proven. The local emergency guard repair
is not itself a reviewed permanent tooling release. This candidate introduces
bounded release-only metadata parsing, actual service-identity preflight
before closing ingress, safe close-verification recovery and explicit skipped
web-start diagnostics. No application, migration, payment or production
configuration changes are included. Require independent review, full CI and
isolated production-like lifecycle rehearsal before the next maintenance
window; see `docs/deployment/OFFLINE_REVIEW_RELEASE.md`.

#### V17 isolated incident acceptance rehearsal

Added `offline-incident-rehearsal.yml` for a disposable GitHub-hosted
Ubuntu VM and `deploy/release/selftest/offline_incident_host_rehearsal.py`.
The dedicated job reconstructs the 42,866-byte V16 gate rejection using
real systemd conditions and service users, checks V17 preflight refusal
while ingress remains open, exercises bounded observation timeouts and
locked close recovery, verifies synthetic PostgreSQL dump/restore in a
second private cluster, and checks the real resume component with a
loopback nginx edge. A distinct failed generation must retain its incident
and fence; the job never clears it. Ordinary offline-engine and controller
regression suites also run. This is a component/lifecycle integration
rehearsal with fixture adapters, not a full production deployment or proof
of production payment, HTTPS, Django migration, or post-incident recovery.
No runtime code, tooling version, actual store data or production settings
are changed in this test-only follow-up. Acceptance remains pending until
the exact new candidate's dedicated job and full CI pass.

#### Parallel catalog fixture isolation (V17 CI follow-up)

Full CI run 52320084313 reported one commerce error out of 2,894 tests:
`ProductCoverImagePropertyTests.test_cover_image_wins_over_creation_order`
failed in Django filesystem storage with a missing thumbnail directory.
The inherited import-time media directory was shared by three test classes,
including under parallel workers, and each class removed that directory at
teardown. Use a fresh temporary media root and scoped settings for every
test so cleanup cannot delete another test's files. This is a test-fixture
change only; product-image runtime behavior, release tooling and production
data are unchanged. Require all regular CI jobs and the dedicated incident
rehearsal to pass on the new exact head; do not waive the failed check.


### 2026-12-30 — Integrated Web Release & Persistent Live Progress (`fix/ops-integrated-web-release`)

- **Web-only Release Candidate Build Dispatch (`ReleaseBuildRequest`, migration `0006_release_build_request`):** Added durable, idempotent build request tracking in `apps/ops_center/models.py`, worker-isolated `/etc/rastisi/ops-dispatch.env` dispatch credentials (strictly absent from web env, separated from read-only `RASTISI_GITHUB_TOKEN`), live GitHub numeric repo-ID verification, strictly read-only GET polling, PostgreSQL advisory-lock serialization, and deterministic run correlation in `ci_integration.py` + `runner.py`, strict run correlation & fail-closed ambiguity handling, and independent server-side evidence verification behind the «بسته سبز شد؛ بررسی و ادامه» action.
- **Persistent Live Progress & 502 Resilience:** Added persistent top-of-page active workflow banner (`_workflow_banner.html`) across `overview`, `releases`, and `release_detail`; upgraded `ops-live-job.js` with `AbortController`, zero overlapping polls, colored animated spinner (with `prefers-reduced-motion` fallback), stale heartbeat indicator, and graceful 502/503/HTML proxy restart backoff vs. 401/403 re-login prompt.
- **Backup & Post-Release Health Clarity:** Classified active running backups vs. crashed/abrupt `IN_PROGRESS` markers in `engine_adapter.py` (remaining strictly fail-closed for release activation), localized backup evidence diagnostics into Persian, explained Step 8 post-release health warnings (including natural post-release `source_sha` mismatch), and added a 1-click post-release baseline backup CTA.
- **Persian RTL Table & Responsive Layout Fixes:** Updated table/approval CSS to preserve date and badge readability; actual browser/viewport acceptance remains pending.
- **Scope & Safety:** Application/ops_center & documentation only; host `TOOLING_VERSION` (`18-ops-live-progress-observation`), `RASTISERVICE`, Studio, Store Admin, and Production remain untouched.


### V3 independent continuation — 2026-12-30 (Draft / NO-GO)
- Remote main `2a79884b4c2d3844c8c661c881c00bcd0cbbe905`, tree `ab6d3e803d3b1e7833b85b1d729c5be0688c410d`, matched the isolated local baseline tree. V2 changes retained and hardened in a separate branch.
- Explicit flag-only web configuration; production dispatch limited to worker UID and safely opened private file; queued dispatch respects disabled flag. UUID-linked workflow title and digest-checked record, backward-compatible manual discovery, long/ambiguous-run reconciliation; stale state updates rejected and unique repo/run binding.
- GitHub polling separated from primary operations Worker loop; candidate-scoped banner and stale poll indication; bounded browser fetch, temporary failure retry and recovery test; backup marker parsing matches actual operation/pid/time/set schema and healthy job heartbeat, never opens release gates while a marker remains.
- PostgreSQL concurrency module added to security_pg; required CI and real browser/PG tests remain mandatory. No Production access or changes. Root tooling upgrades remain a separately reviewed trust-boundary task, not implemented here. Existing release/rollback workflows reference SSH secrets; actual environment settings must be verified by owner before enabling Actions Write. Keep dispatch disabled pending that review.

- Independent local verification: focused suite with full migration run 49 passed / 3 PostgreSQL-only skipped; expanded fast schema suite 50 passed / 3 PostgreSQL-only skipped (including transient evidence retry); 150 CI tooling tests passed after enabling installed PyYAML in the isolated test environment; Django migration consistency check passed. Subsequent visual-only SSH spinner markup/JS syntax checked; real Chromium unavailable locally. No CI/owner/production acceptance claimed.

#### PR #79 — CI run 52703710892 follow-up
- Exact failed PR head `699b2be61f13fe2e50345a28fdd89ddb3396ee71`: fast SQLite tier reported 2,328 tests, three unexpected failures (owner navigation registry and HTML page contracts), and three unauthorized backend skips. All three HTML failures reproduced locally: the newly added create/verify POST routes returned 405 for GET and the JSON status endpoint was treated as an HTML page. Register the two POST-only routes and one JSON-only route in the existing test contract; retain explicit permission, GET/POST method, JSON content-type and read-only DB assertions.
- The PostgreSQL-only concurrency class genuinely requires PostgreSQL advisory locks and real transactions. Use the existing precise backend skip reason convention; verified the unchanged gate permits it on SQLite and forbids it on PostgreSQL. No CI policy, thresholds, or runtime code changed in this follow-up. PostgreSQL security job reported 708 executed, zero skipped/failing on the prior head; browser and migration checks and real release rehearsal also passed on that head, not evidence for the new head.
- Local fast-schema regression: 61 discovered, 58 passed, three PostgreSQL-only skips; all original three navigation failures resolved. Real PostgreSQL not available locally. Full CI on the follow-up head and independent exact-HEAD policy review remain required. PR stays Draft; no merge or Production action.

#### PR #79 — CI run 52706640369 follow-up (browser fixture isolation)
- Exact head `8e3b7f2f45267afef4c7097357e2e1c0ae2366cc`: Fast SQLite, static core, migrations and security PostgreSQL passed. Browser tier ran six tests, one failed; aggregate static failure was a consequence of that same browser failure. Artifact `18221799155` shows simultaneous `/ops/jobs/4/status/` requests returning 500 with SQLite cursor parameter corruption (`TypeError` / `sqlite3.InterfaceError`) in Django session loading, and the fixed 3.4s observation asserted before a valid retry.
- Reuse the repository's serial live-server pattern ONLY when Django shares its in-memory SQLite connection, and guard concurrent fixture DB writes/reads with the same server lock. File-backed SQLite/PostgreSQL and runtime production server remain unchanged. Observe real DOM transitions using bounded Playwright assertions; retain no-auto-SSH, paused-worker, reload/note, completion and permission assertions; additionally fail on unexpected status endpoint 5xx and script errors. No mock or suppression of real status GETs, no CI gate change.
- Local independent HTTP probe against the real test live server: 60 concurrent status GETs in five batches (including simultaneous fixture mutation), all returned 200 and expected queued/healthy/interrupted/completed states. 25 integrated-release tests passed; Python compilation/diff checks passed. Chromium binary unavailable locally, so the exact-head six-test browser tier remains mandatory and cannot be claimed green. PR stays Draft; no merge/deploy.
#### Branch `fix/ops-portable-release-bundle` — Portable Verified Release Bundle Architecture
- Base `origin/main`: `33bc95c5a81afc6fb6e5d48d4c7591228fd91cd8` (PR #79); immutable numeric repository ID: `1458492043`.
- Implemented end-to-end offline-verifiable portable release bundle pipeline without creating a parallel release engine or weakening any of the 7 security gates, Package B backup/restore, Migration Guard, or independent single-use SSH owner authorization:
  - Cryptographic receipt & verifier (`deploy/release/portable_bundle.py`, OpenSSH Ed25519, canonical JSON, root-owned `/etc/rastisi/portable-release-trust/`, optional KRL, 4-file ZIP allowlist, inner `release.tar.gz` cross-binding).
  - Post-CI `finalize-portable-receipt` job in `.github/workflows/release-candidate.yml` (`needs: [plan, build, ci]`, protected `environment: release-receipt-signer`).
  - Owner authorization Schema v2 (`deploy/release/owner_authorization.py`, `deploy/release/owner_signer_service.py`) with Schema v1 backward compatibility.
  - Windows owner transport tool (`tools/portable_release/`), server quarantine resumable upload & offline worker intake (`apps/ops_center/services/portable_intake.py`, additive migration `0007_portable_bundle_intake`), RTL Ops Center UI, and full ADR + Persian operations guide (`docs/deployment/PORTABLE_RELEASE_BUNDLE_ADR.md`, `docs/deployment/PORTABLE_RELEASE_BUNDLE_FA.md`).
- **Explicit Owner Commissioning Blockers:** Live Ed25519 signing key provisioning in GitHub Environment / OIDC KMS, root installation of `/etc/rastisi/portable-release-trust/` on Production, and live Windows/private-repo E2E acceptance remain `BLOCKED / REQUIRES OWNER COMMISSIONING`. No merge, deploy, or Production modification performed.

### Portable release V3.1 — review fix
Offline signature verification, exact dispatch identity, cross-service quarantine ownership, immutable worker-side publishing and launcher protocol regressions are hardened. Owner commissioning and full CI/staging acceptance remain required before production.

### Portable release V3.1 — live signer CLI contract hotfix
- Run 52938139846 on main d6dfc66cd583 failed in the signing job before signing: the Python CLI did not register the workflow's mandatory `--policy-epoch` and `--artifact-id` flags. Also, the CI policy arrives as an optional JSON array, not comma-separated text; job names themselves contain commas.
- Register both required positive integer flags, parse the supplied policy as an exact JSON list, use the complete baseline when the optional override is blank, and reject malformed, duplicate or incomplete explicit policies. No change to signature format, verifier, trust anchor, production SSH or release gates; no tooling protocol version change.
- Local targeted tests cover the actual package subprocess with default and explicit JSON policies, real Ed25519 signing and offline verification, plus negative policy cases. Full exact-head CI and a fresh protected signing run remain required. No production action.

### Q5 Owner QA — Windows launcher follow-up (2026-12-30)
- Base `b207fb33de91acd9c743c293147ad5e5a1070e94`: owner verified exact HEAD/TREE and clean checkout on Windows, port 8023 and Django 5.2.20 preflight passed. Native PowerShell 5.1 stripped quotes from the multi-line `python -c` source, causing `NameError: RASTISI_QA_DB_PATH` before migrations.
- Local-only `integration/q5-windows-launcher-fix`: transport the unchanged ASCII preflight via Python stdin; all isolation/lock assertions retained. Static regression and source compile passed; actual native Windows regression remains pending owner QA. No application or migration changes, push, PR, merge, or deployment.

### Q5 Owner QA — independent final laptop closure (2026-12-30)
- Forward-only local candidate from Gemini's `a39e17f1df005e2b19b5390216cb7b60488227e1`, retaining Windows preflight base `0ae7d3e4`.
- Exact section-add response identity is captured by the locked mutation itself; a deterministic interleaving regression covers a later same-type write. Layout-tree uses the central draft accessor (healthy fast path, legacy heal path). Category uploads without resolved image frames show the original file, not a fictional storefront crop.
- Windows launcher opt-in verified full QA-root backup before migration/seed, incompatible with Reset; optional missing draft samples only by explicit switch. No process termination. No migration, push, PR, merge to main, or deployment. Native PowerShell 5.1 and actual laptop acceptance remain required.

### Q8 local owner QA correction candidate
Base: `f814198657b9bfe727d757edb64f4a7ed9fa48f5`. Local-only candidate; no push, merge, or deployment authorized. Scope: explicit fallback fitting, image slot/guide parity, checkbox/inspector styling, category form and root label, thumbnail fallback, stable media URL and kind-aware navigation, Windows test transport and acceptance evidence. No schema migration. Browser acceptance and Windows run remain separate gates; see delivery report.

### Q9 local owner visual QA closure candidate (2026-12-31)
- Exact Q8 base: `7fa98b783acc3e0511471ebdd2c7a823cca57220`. Owner Windows Q8 evidence SHA256 `ccaed3ce39c6d5a8dc5ce0e1329e06b1e6eeab1e7a211f6c6986d24748beef95`: 408 pass / 6 fail / 3 error / 2 skip, 419 individual tests. Seven dedicated visual probes passed.
- Q9 scope: stable UUID GET URL assertions (numeric POST remains intact); browser waits based on accepted mutation and independently reopened controls; storage-owned image validation handles are closed on success/failure while borrowed streams keep their position; non-symlink coverage independent of the OS privilege gate; shared admin card for standalone media form only, no redesign of Studio V4.
- Local candidate only; validation and delivery reports record exact candidate identity and observed test results. Windows native test, full suite, CI and owner visual acceptance remain required before release. No migration, push, merge, or deployment.

### Q9 / main independent pre-merge review (2026-12-31; local simulation only)
- Reviewed owner-tested Q9 `e256bc1714e9bd8a8d7a5b31c4fafef92464a3aa`, tree `2d3b66f0a12df0511337c22b3e0838ccd3b25834`, 425/425 Windows FULL tests; owner visual acceptance is separate. Verified GitHub main `d6dfc66cd583e4a784037038a1b5151c66e25e79`, 11 commits beyond shared base `69620fde6ec682d74ec0220517e13a5423a0b0ab`. Main CI run 52914559175: all 20 jobs success. Policy run 52911613931 was PR #80 head `c48e8e83ca5f929a71bddeb9a270a7d712852ee8`, not Q9. Q9 is not present on GitHub and has no PR/push CI.
- GitHub compare: 68 main paths vs 115 Q9 paths, intersecting in three. Verified all 68 changed main blobs by Git hash; local three-way file simulation reports one conflict in rollback failure handling and one in this ledger; common helpers combine cleanly. Simulation retains Q9 rollback barriers and main recovery progress and both documentation histories. All 32 release flow, 27 portable, and 13 safety regression tests passed on simulated source; compile passed. Exact GitHub commit checkout unavailable (Git TLS/auth); actual merge commit/tree/CI and Django migration run NOT verified.
- BLOCKED: native Windows test is skipped on Ubuntu and current CI gate rejects its precise reason. Separate platform test coverage and reviewed CI policy are required; do not waive the gate. Hero backfill is REVIEW by unchanged migration classifier; normal online portable release refuses REVIEW, requiring reviewed offline path and verified backup/recovery before any later production activation. No push, merge, actual migration, or deployment. Local simulation only, not a candidate approved for integration.

### Q9 Integration Final — local patch candidate (2026-12-31)
- Base is pinned to GitHub main d6dfc66cd583e4a784037038a1b5151c66e25e79; original Q9 remains e256bc1714e9bd8a8d7a5b31c4fafef92464a3aa. Deliverable is a pre/post-image-verified patch, not a claim that a GitHub integration commit exists.
- Windows-only PowerShell 5.1 subprocess probe is now an explicit required native Windows job, with a fail-closed check in CI Policy Gate. Portable transport/backup regression tests remain in normal Django discovery. No authorized-skip registry or trusted policy evaluator changed. The earlier native skip blocker has a code-level fix; actual exact-ref GitHub CI and the policy-source approval still must run.
- Retain forward-only content.0030 and migration classification REVIEW; do not use online activation or fake/reverse migration. Main-to-candidate SQLite upgrade and reverse refusal checks are included in the isolated owner harness; PostgreSQL upgrade, old-code compatibility, verified backup and offline maintenance/recovery are distinct release gates. No production data was migrated.

### Q9 Integration Closure — PR #81 reconciliation (2026-12-31; local only)
- Owner Windows Integration FULL evidence SHA256 `4c773a618425df3f2aa6a9c9a2699edbf0b8d78358eb582b021512c1817ecd5a`, actual HEAD `56aad4b746df976ce1285eb6d64989bfbd09dd5f`, tree `24acb5281b5cd8c33e9fac0095fad437f544da55`: 424/424 individual app/browser tests, 86 screenshots, native PowerShell 5.1 and SQLite migration/forward-only refusal passed. Original overall status remains INCOMPLETE because two POSIX-only Ops Center tests were incorrectly invoked on Windows; both passed on the same local source tree in Linux. No fake `fcntl`, security gate waiver or production change.
- GitHub main `ddd030bc05768da246ddaa1ca3e67663817a719c` (PR #81; CI 52954862791 success) updates portable signer CLI and tests plus this ledger. All three new base blobs independently matched GitHub SHA; candidate includes them, preserving both histories. No app, workflow or migration changes relative to the tested owner tree. Targeted Linux CI contract and portable signer checks passed (31 and 27 tests, respectively); the delivery manifest identifies the exact tree and reports. The owner evidence is reused only for unchanged app paths, not as official CI evidence.
- PostgreSQL server binaries unavailable in local environment; verified installation attempt failed (package mirror unavailable). Real PostgreSQL upgrade/schema probe remains a required exact-candidate CI gate, along with official CI Policy Source Review, native Windows job and owner visual approval; release remains REVIEW and requires the standard offline backup/recovery path. No push, PR, merge or deployment authorized or performed.

### Q9 PR #84 — official CI second regression audit (2026-12-31)
- Official run 52995771314 on head 845028fd9be87b38990c1a2488706ebb485d2ec7: PostgreSQL migration/old-code compatibility, browser regressions, native Windows, static and dashboard gates passed; three storefront shards recorded six remaining contract failures. Reviewed each failure from its artifact, not only the aggregate red status.
- Preserve the requirements while updating obsolete expectations: verify the manual validator on schema-less single banner; live hero removal must leave the design fingerprint unchanged and survive publish with stable content identity and untouched sibling; min-height is an approximate floor; no-Cell media guide reports the actual template frame and safe fallback; verify all thirteen store navigation tabs.
- No policy, skip registry, thresholds, or migration changes in this follow-up. No main merge or deployment. Exact-head official CI and owner policy confirmation remain mandatory.
- Targeted local replay: all six previously failing cases pass; all five DesignBlock tests pass. Re-run the official gate on the newly published PR head rather than reusing old receipts.
### Independent storefront popup campaigns (local feature branch; 2026-12-31)
- Store > Popup announcements: a Persian RTL merchant form with only optional text/image and active switch visible by default; live desktop/tablet/mobile preview, one-save direct public activation, no Studio publish.
- Collapsed advanced controls: optional title, separate phone image, alt text, copyable coupon, validated link/button, scheduling, repeat frequency, eligible page groups, priority, delay, size, text size, radius and colors. Highest-priority eligible announcement wins; no overlay on checkout/cart/account/admin or draft previews. Images use contain and mobile/desktop fallback.
- Tenant and permission scope, POST/CSRF mutation, safe text/URL/color validation; retained media files. Additive content.0031 creates a new dedicated table; existing records are not modified. No infrastructure or CI policy changes. New unit/integration tests and an opt-in real Chromium regression in the existing browser suite; local browser binary unavailable. No push, main merge, migration on production, or deployment.

- Local targeted popup tests: 6/6 passed (including real public page, staff permission, CSRF, tenant isolation, corrupt image, date/URL/color validation); shared image-spec consistency 4/4 passed; Django system/model migration checks and JavaScript syntax passed. The official browser run and release checks are still required.
- After rebasing onto the second PR84 CI correction (remote head 873609c2e227b1a8338934bc134f37a85b20bcf7, identical base tree), the combined popup, 14-tab navigation, and image-spec test selection passed 11/11. Additional local Node mock-DOM runtime exercise passed 17 assertions; it does not replace Chromium.

### Footer provisioning / menu guidance — owner QA follow-up (2027-01-01)
- Owner confirmed the popup preview on the prior local candidate `3f14f19a8bc01fe1649417313d18cce1a0828fa5`; subsequently reproduced `FooterSettingsNotProvisionedError` on GET `/admin-portal/footer/settings/` for the isolated `arflex-qa` store. The QA seed and real trial provisioning both omitted the explicit footer singleton.
- Fix: provision footer settings in the existing atomic trial creation path and isolated QA seed (fresh or legacy, without overwriting existing settings). The merchant settings GET displays unsaved defaults if the singleton is missing; a validated POST saves only the authorized store, using the existing unique constraint and atomic update-or-create. Strict model load semantics and public context processor remain unchanged. No schema migration for this fix.
- Correct misleading menu help: one menu per position; current form offers category or URL destinations. No change to menu rendering/permissions or approved popup source. Local-only follow-up on the popup preview, no push, merge, or production action. Owner visual acceptance and exact-head official CI remain required.

### Simple social-link setup — owner QA follow-up (2027-01-01)
- Local candidate descends from footer preview `a90e73b2796011d572ce498394bd2112f1786969`. Standard social platforms are ready as eight icon/URL/location rows; footer is the initial placement, one save validates all rows, blank primary URL explicitly removes that link, and unconfigured rows create nothing. Existing metadata, additional accounts and custom links remain manageable in collapsed advanced controls.
- Existing tenant, permission, CSRF and safe HTTP(S) URL rules are retained. The simple save checks a store-bound signed revision, locks the store and existing rows, validates before mutations and writes atomically. Blank legacy links are excluded from both storefront projections. Existing header/footer template visibility controls remain authoritative; no design is silently published or overridden.
- No new migration, infrastructure change, push, merge or deployment. Local Django checks and owner preview only; exact-head official CI and owner acceptance remain required.
- Local Django social-links and admin UX suites: 116/116 passed; system check, migration-state check and diff check passed. The installed Chromium launcher has no browser binary, so desktop/mobile visual browser acceptance remains unverified locally.

### PR #85 — CI regression contract reconciliation (2027-01-01)
- PR #84 merged: main `5bcf524281ff8b5740f85fc7ef7907ed9bb69dee`. PR #85 head `5e1ef028452bb88ab8a85a417b3c8cdb45b74c40`, owner-accepted feature tree `caff9528f36fec5fa2ad62780f9e7f40a530c4ec`, remains open. Initial run 53110397129 failed three assertions: the media field inventory still expected 23 instead of 25, and two navigation assertions omitted the approved popup tab. The tenant aggregate and CI Policy Gate failed downstream; Domain Django run 53110397167 and policy source run 53110434916 passed.
- Reconcile explicit navigation and media inventory contracts, retaining all original assertions and adding popup-specific storage policy, missing-owner rejection, store isolation, routing and permission checks. Tests-only correction; no production-code, UI, migration, workflow, skip registry or policy changes. Focused replay: 28/28 passed under Django 5.2.20. Fresh exact-head CI and owner review are required; no production deployment authorized.


## 2027-01-01 — V20 dual-source publication (development, NO-GO until reviewed)

Base GitHub main: `3b3aab6287e933e8c5ce8ac048115bf3de4858c4`, tree `0773cc94d45f7f869109909552ec5755e63ee8bc`. Independent development branch planned: `fix/ops-unified-dual-source-release`. No change to storefront popup, Studio, shop data, or migrations. V20 adds explicit trusted `hybrid` policy, keeps both V18 site-driven discovery/build and V19 signed bundle intake, selects proof per candidate, prevents cross-source staged artifact or owner grant reuse, keeps portable-only mode, and simplifies the launcher (main-only fetch and proven exact local bundle reuse). Root tooling version advances to 20; coordinated commissioning required after code/tool installation. The application and tooling are **not deployed**. Full exact-head CI, independent owner policy review where required, and Windows/production-like acceptance remain mandatory. This change does not override the existing Q9 forward-only migration guard or authorize production operations.

## 2027-01-01 — Payment and shipping provider brand artwork

- Base main `eb2d5d69ccb351dc8866f8e34d4edd4ece07f07c`; independent branch `fix/provider-brand-logos`, Draft PR pending review. Ten registered payment brands + six named shipping carriers use local, bounded PNG assets and explicit code/slug mapping; generic and unknown methods keep their existing fallback. Covers merchant payment configuration (including HTMX), shipping setup/advanced list, combined summary, platform gateway cards and subscription/SMS purchase choices, standard and live composition checkout. The manual footer logo manager remains merchant-controlled. Source and license provenance: [provider logos](ui/PROVIDER_BRAND_LOGOS.md).
- Local checks: 61/61 related Django tests + 1/1 platform checkout test passed; 6 logo-specific checks included in the 61; Django system check, migration-state dry run and diff check passed; no schema change. Initial 57-test run had one failed new assertion because it visited finance rather than the payment-config screen; corrected the test URL and replayed. Actual headless Chromium unavailable locally (missing binary and vendor download refused); real desktop/mobile browser acceptance remains open.
- No change to payment/shipping engines, provider readiness, merchant data, pricing, credentials, release infrastructure or deployment. Exact-head official CI and owner approval required; not merged or deployed.

### PR #87 — Optional product brand and platform logo style follow-up (2027-01-01)
- Parent PR head `c71a52da9c38fef8b688629d7bfdd4f0343ac5ab`. Owner reported that an active product was blocked by “ویژگی الزامی «برند»” even when Brand was selected. Reproduced on isolated merchant create/edit POSTs: two failed creates and two failed edit subcases.
- Root cause: existing industry category schemas (including HVAC cooling/heating) can mark a distinct descriptive brand attribute required even though `Product.brand` is optional. Effective schema requirements now exempt only standalone brand labels and exact known factory brand codes (including inherited mappings); other genuinely required specifications remain mandatory. New category edits cannot reintroduce the requirement, and all 46 factory brand-required mappings now default to optional. Existing mappings, legacy specification values and merchant brand associations are not rewritten; no migration, reseed of production, or tenant-boundary changes.
- Targeted SQLite replay: 83 database-backed/other tests passed; the first registry test exposed 33 additional grouped mappings, all addressed and replayed with final registry/brand-code and provider logo tests (8/8). The original CI fast tier (53157864924) also found rendered inline logo CSS violating the existing platform admin shell contract; move that logo's equivalent style to the platform stylesheet and version its URL, without changing the test or payment behavior.
- Exact-head official CI, owner review, and actual production verification remain outstanding. No main merge or server changes.
- The previously failing platform finance-shell regression passed in the local replay alongside all seven logo tests (8/8). Final system check and migration-state dry run passed. The semantic registry diff verifies only the 46 standalone brand requirement flags changed, no other mappings or fields.
- The merchant product-form tests use passwordless synthetic users and Django's force_login for authenticated owner/nonmember authorization checks; no hardcoded test password is introduced or transferred by this follow-up.

### PR #87 — Shipping checkbox at publication (2027-01-01)
- Parent PR head `b58ba183389adad6a85bcc4d551414ffb719c3c8`. Merchant reported that the physical-shipping option was hidden under advanced pricing settings. Move the single existing bound `requires_shipping` control into the visible SEO/publication step immediately after publication status; use the existing labelled checkbox design, retain the model/form default True, preserve existing stored False/True on edit and explicit unchecked state on invalid POST. Field-error tab mapping follows the control. No data rewrite, migration, new logistics logic, or change to shipping cost calculation.
- Isolated full-page draft/create/edit tests, existing wizard and logistics tests, and cart weight/digital/mixed shipping tests: 27/27 passed. The first run had two errors in new test expectations because the fixture used a root category rather than a selectable child leaf; corrected the fixture and reran the entire selection. Independent widget/default/step checks (6) and Django system/migration-state checks passed.
- Previous exact-head CI 53160025468 fast tier caught the platform-logo stylesheet selector missing its `.pa` namespace. Scope the rule to the platform admin body without altering the existing tests or logo dimensions; local CSS contract and logo suites passed 13/13. New exact-head official CI and owner acceptance required. No merge or deployment.

## 2027-01-01 — User access management (development candidate)

- Isolated branch: `codex/user-access-management`, based on verified GitHub main
  `366f705857f031ecf91f0e01ea071b800a8b1830` (PR #87 merge).
- Added merchant permission snapshots/presets, explicitly delegated provisioning,
  first-password setup, and platform team accounts with method-aware permission
  registry. Existing member role authority and tenant boundaries preserved.
- Design, migration/rollback constraints and remaining gates:
  [USER_ACCESS_MANAGEMENT.md](security/USER_ACCESS_MANAGEMENT.md).
- First focused regression run: 178 tests passed before subsequent candidate
  refinements. Registry classification: 2 tests passed. Final focused suite:
  189/189 passed on SQLite including both new migrations, system check and
  permission tests. GitHub CI, PostgreSQL, browser QA and independent review
  remain required; no production changes.

## 2027-01-01 — User access management, granular operation and session follow-up (candidate)

- Same isolated branch and main base. Explicit frozen merchant route/operation
  registry, canonical legacy aliases and future opt-in policy; granular
  price/stock/publication/cost controls, imported-product intent validation,
  and settings-section access. Platform ordinary operations now use explicit
  method/action keys and secondary capabilities; protected owner operations
  retain independent authorization.
- Platform reusable presets and explicit legacy-account adoption; owner-only
  account reset, self password changes and tracked-session revocation, session
  generations prevent previously suspended credentials from reviving.
  Additive migrations stores 0037–0038 and portal 0022–0023. No production
  data changes, no merge or deployment. See
  [USER_ACCESS_MANAGEMENT.md](security/USER_ACCESS_MANAGEMENT.md).
- Local checkpoint `6220db4fb4ec58c7b537f0991a18f40c48e2603d`: 19/19
  focused tests in SQLite and PostgreSQL 16.2. Additional exact-tree focused,
  browser and full regression runs are required before the candidate may be
  declared complete. GitHub Draft PR and CI only authorized by owner; merge
  and production release remain expressly unauthorized.
- Checkpoint `b072fa8ca52c36ea9a01ffbfd1ad5daa222e1dac`: 65/65
  focused tests independently passed on SQLite and PostgreSQL 16.2.
  Subsequent granular form/R4 sub-action coverage and write classification
  for draft-creating GET require exact-tree verification; the Chromium
  acceptance script exercises managed platform login and merchant access
  picker. Full regression and GitHub CI remain separate gates.
