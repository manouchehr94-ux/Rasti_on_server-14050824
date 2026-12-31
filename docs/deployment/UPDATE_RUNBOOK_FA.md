# راهنمای جامع عملیات انتشار و به‌روزرسانی راستی‌سی — V17

**مرجع فنی:** commit `c6c1fd4b458463348762a4bf23071c08e35823a6`، ابزار `17-offline-release-preflight-reliability`.  
**تاریخ مبنا:** ۲۹ دسامبر ۲۰۲۶، پس از حادثه آفلاین ۲۸ دسامبر و انتشار آنلاین موفق V17.  
**دامنه:** تمام مسیرهای به‌روزرسانی برنامه، داده، ابزار انتشار، اتصال مخزن، بازگشت و بحران.

> این سند مجوز اجرای عملیات نیست. SHAها، مسیرها، سطح migration، backup و مجوز هر بار از محیط واقعی همان انتشار دریافت شوند. مقادیر تاریخی را کپی نکنید. اگر کد یا توپولوژی تغییر کرد، راهنما و تست‌ها را بازبینی کنید. هیچ کنترل امنیتی برای تسریع انتشار حذف نشود.

## ۱. نقطه شروع و مراجع فنی

ابتدا مسیر مناسب را از جدول بخش ۳ انتخاب کنید. این راهنما نسخه جاری رویه عملیاتی V17 است و جزئیات تخصصی موجود را به هم متصل می‌کند؛ منابع قبلی حذف نشده‌اند:

- [نقطه ورود رسمی و نصب پایه](OPS_CENTER_BOOTSTRAP.md)؛ تاریخچه نصب و تنظیم سرویس‌ها.
- [راهنمای جامع قبلی، بخش‌های A تا N](RELEASE_GUIDE_FA.md)؛ جزئیات ۲۵ گام آنلاین، تغییر مخزن، پنل، نصب و دستورهای تکمیلی. ارجاعات V14 و قدیمی‌تر تاریخچه‌اند؛ اصلاحات V17 و مسیر destructive این سند و مرجع آفلاین مقدم‌اند.
- [روش توسعه](../DEVELOPMENT_WORKFLOW.md)، [سیاست انتشار](../RELEASE_WORKFLOW.md)، [دستورالعمل ایجنت‌ها](../../AGENTS.md).
- [مسیر آفلاین REVIEW/DESTRUCTIVE](OFFLINE_REVIEW_RELEASE.md)، [ساخت ابری بسته آفلاین](OFFLINE_CLOUD_CANDIDATE.md)؛ قرارداد فنی تخصصی inventory/approval/recovery و helperهای رسمی.
- [خط لوله](RELEASE_PIPELINE.md)، [پشتیبان و بازیابی](BACKUP_AND_RECOVERY.md)، [سیاست CI](CHANGE_AWARE_CI.md).
- [تاریخچه مالکیت دامنه‌ها](../domains/OWNERSHIP_HISTORY.md)، [وضعیت پروژه](../PROJECT_STATUS.md).

در صورت تناقض واقعی با پیاده‌سازی فعلی، توقف و بررسی؛ نه انتخاب دستور قدیمی که کنترل کمتری دارد.

## ۲. معماری، مرزها و مسئولیت‌ها

مالک نیاز، معیار پذیرش و مجوز نهایی را تعیین می‌کند؛ توسعه‌دهنده/ایجنت روی شاخه مستقل تغییر و تست می‌سازد؛ بازبین مستقل diff و شواهد را بررسی می‌کند؛ GitHub نسخه مرجع را پس از Merge نگه می‌دارد؛ Workflow کاندید نرم‌افزار را می‌سازد و آزمایش می‌کند؛ Ops Center شواهد را جمع می‌کند؛ امضاکننده مستقل مالک مجوز محدود می‌دهد؛ Worker مجاز و موتور انتشار روی سرور اجرا می‌کنند؛ مدیر و مالک سلامت واقعی را تأیید می‌کنند.

**Merge ≠ CI موفق ≠ Candidate ≠ Stage ≠ Backup ≠ Approval ≠ Activation ≠ پذیرش نهایی.** هیچ یک به‌تنهایی پایان کار نیست.

| مفهوم | تعریف |
| --- | --- |
| Source SHA | کامیت کامل نسخه‌ای که واقعاً روی Production فعال است؛ نه آخرین PR یا staging قبلی |
| Target SHA | کامیت کامل بررسی‌شده موردنظر برای انتشار، ترجیحاً HEAD فعلی main |
| Release ID | شناسه بسته stage روی سرور، مستقل از SHA و Run ID |
| Artifact SHA-256 | هش بایت‌های tar.gz برنامه؛ با digest فایل ZIP در GitHub، manifest و lock hash متفاوت است |
| CI Run ID / attempt | اجرای آزمون همان بسته؛ با شماره PR و Run ID اجرا روی سرور متفاوت |
| Backup Set ID | نقطه بازیابی کامل و معتبر، نه صرفاً وجود فایل dump |
| Owner intent | مجوز امضاشده متصل به عملیات، میزبان، repo، source، target، release، artifact، CI و backup؛ یکبارمصرف و محدود |

### ۲.۱ تفکیک کد از داده

| بخش | محل/مالکیت منطقی | رفتار انتشار |
| --- | --- | --- |
| کد و static نسخه | `/srv/rastisi/releases/<release-id>` و `/srv/rastisi/current` | بسته immutable و سوئیچ اتمی لینک |
| محیط Python | venv مبتنی بر هش lock | ساخت از wheelhouse دقیق یا استفاده مجدد از venv سازگار؛ pip دستی روی محیط فعال ممنوع |
| PostgreSQL، Redis، تنظیمات، اسرار | خارج بسته برنامه | migration فقط با موتور مجاز؛ DB لپ‌تاپ یا تست به زنده کپی نمی‌شود |
| رسانه عمومی و خصوصی | `/srv/rastisi/shared/media` و `/srv/rastisi/shared/private_media` | خارج بسته کد، backup مستقل |
| وضعیت و قفل | `/srv/rastisi/state/`، `deploy.lock`، `active.json`، `in_progress.json`، `INCIDENT` و `runs/` | تاریخچه پایدار؛ یک انتشار در لحظه، تعویض inode یا حذف دستی marker ممنوع |
| ابزار نصب‌شده | `/usr/local/lib/rastisi/` و ابزار backup | مستقل از فعال شدن برنامه؛ نصب تراکنشی جدا |
| پیکربندی و نگهداری | `/etc/rastisi/`، `offline-fence/` و `offline-approvals/` | root-owned، حفاظت از محتوا و شواهد؛ بدون چاپ env و کلیدها |

محدوده فقط **RastiSi** است؛ سرویس، دیتابیس، سایت و فایل‌های **RASTISERVICE** و سایر پروژه‌ها خارج از محدوده‌اند. Nginx روی چند دامنه مشترک است؛ تغییر آفلاین فقط vhostهای بازبینی‌شده راستی‌سی با تست config. PostgreSQL/Redis/Nginx را برای رفع یک خطای برنامه کورکورانه restart نکنید.

### ۲.۲ محیط‌های اجرا

- **Windows PowerShell لپ‌تاپ:** Git/GitHub CLI، تست ایزوله، Dispatch، نظارت خارجی. فرمان bash یا Linux را روی PowerShell اجرا نکنید.
- **مرورگر مالک:** پنل `https://platformadmins.rastisi.ir/ops/releases/`، عملیات متعارف و بررسی Job.
- **SSH Linux:** بررسی‌های فقط‌خواندنی، عملیات root تعیین‌شده (صدور کد، نصب tooling، نگهداری ویژه). root خود برنامه را اجرا نمی‌کند.
- **rastisi-deploy:** موتور release، قفل و مرحله‌بندی. **rastisi:** برنامه و helper migration. Worker و owner-signer هویت اختصاصی دارند؛ وب نباید shell/root داشته باشد.
- **CI:** runner مستقل با داده مصنوعی، بدون دیتابیس/فایل مشتری یا کلید Production.

## ۳. ماتریس تصمیم: کدام مسیر؟

اندازه تغییر، تعداد فایل، تعداد PR یا حجم بسته به‌تنهایی سطح خطر را تعیین نمی‌کند. Migration Guard و سازگاری واقعی، امنیت و دامنه تغییر تعیین‌کننده‌اند.

| حالت | روش استاندارد | اثر بر دسترسی | شرط ویژه |
| --- | --- | --- | --- |
| عملیات پنل بدون تغییر کد | قابلیت موجود پنل | معمولاً بدون انتشار | مجوز و scope داده |
| فقط مستندات | شاخه، PR، CI، Merge | بدون ضرورت restart | اختلاف SHA مستنداتی را ثبت کنید |
| همان SHA روی Production و main | بررسی سلامت/تمامیت؛ no-op | بدون انتشار غیرضروری | اختلاف artifact همان SHA یا وضعیت خراب = توقف |
| CSS، UI، متن، کد معمول، bugfix | آنلاین، NONE | احتمال وقفه کوتاه سوئیچ | CI، stage، backup/restore، مالک |
| چند PR ادغام‌شده یا تغییر کدی بزرگ | یک کاندید از Source فعال تا Target نهایی | مثل آنلاین اگر NONE/ADDITIVE | همه تغییرات تجمعی ارزیابی، نه فقط آخرین PR |
| تغییر وابستگی یا lock | آنلاین اگر سازگار و migration مجاز | build/venv ممکن است طولانی‌تر شود | lock دقیق، offline wheelhouse |
| ADDITIVE | آنلاین با آزمون N-1 | احتمال قفل/کندی DB | بررسی SQL، اندازه داده و backfill |
| REVIEW | نگهداری آفلاین | پنجره توقف برنامه‌ریزی‌شده | fence واقعی، بکاپ بعد از fence |
| DESTRUCTIVE | نخست طراحی expand/contract؛ اگر ناگزیر نگهداری ویژه | ممکن است طولانی | مجوز جدا، بدون rollback کد |
| تغییر پرداخت/امنیت/tenant حتی با NONE | مسیر سازگار با Guard + بازبینی تخصصی | تابع مسیر و ریسک | تست مالی، امنیت، tenant و callback |
| Hotfix فوری | PR کوچک و همان گیت‌ها؛ rollback سالم اگر مجاز | بسته به وضعیت | بدون bypass |
| tooling، backup، signer، bootstrap | ارتقای مستقل tooling سپس در صورت نیاز برنامه | نصب استاندارد بدون restart عمدی | manifest، dry-run، مجوز مستقل |
| تغییر زیرساخت یا دامنه | طرح جدا با backup config | برآورد جداگانه | تست ایزوله، مجوز root |
| تغییر نام/انتقال GitHub | مسیر تغییر اتصال و شناسه اعتماد | rename ممکن است بدون restart | ID عددی و تاریخچه مشترک |
| کاندید قدیمی، CI شکست‌خورده، backup نامعتبر | توقف و شواهد تازه | نسخه قبلی باید فعال بماند | بدون جعل هش یا وضعیت |
| شکست فعال‌سازی یا Incident | تشخیص، rollback مجاز یا fix-forward/restore | حسب مرحله | ممنوعیت پاک‌کردن marker |
| خرابی داده یا از دست رفتن میزبان | restore مقصد مستقل و cutover بررسی‌شده | پنجره بحران | RPO/RTO، حفاظت از داده جدید |

هدف مالک برای انتشار عادی آنلاین: **اختلال بیرونی حداکثر ۱۰ ثانیه**؛ هدف پذیرش است، نه SLA اثبات‌شده یا وعده عدم توقف در تمام حالات. انتشار آفلاین عمداً public ingress/writers را می‌بندد؛ این هدف به migration مخرب تعمیم ندارد.

## ۴. استاندارد توسعه، بازبینی و Merge

1. مشکل، محدوده، معیار پذیرش و ریسک (مالی/tenant/migration/سرور) را ثبت کنید. اگر با قابلیت موجود قابل حل است PR نزنید.
2. از main واقعی روی شاخه/worktree جداگانه کار کنید. کار دیگران یا فایل محلی مالک را overwrite نکنید. تست با DB و رسانه مصنوعی باشد.
3. تغییر محدود، تست هدفمند و ثبت موارد ردشده. مستند قرارداد جدید و `docs/PROJECT_STATUS.md` را به‌روز کنید.
4. Draft PR ایجاد، SHA دقیق HEAD و base ثبت، بازبینی مستقل و CI الزامی. اگر HEAD عوض شد پذیرش قبلی خودکار معتبر نیست.
5. برای تغییر سیاست/ابزار حساس مطابق [CHANGE_AWARE_CI](CHANGE_AWARE_CI.md)، CI policy source مورد اعتماد main و بازبینی مالک یا مسیر مجاز solo-owner exact-HEAD لازم است. کامنت تنها از هویت مجاز: `RASTISI-OWNER-CONFIRM-POLICY: OWNER/REPO#PR@FULL_HEAD_SHA`. کامنت به‌تنهایی کافی نیست؛ status مورد اعتماد باید موفق باشد.
6. Draft را فقط بعد از آماده بودن خارج کنید؛ Review و چک‌های لازم از جمله Policy Source را تأیید کنید. ruleset، admin bypass یا تنظیم status دستی برای سبز کردن ممنوع.
7. Merge با قفل روی HEAD بررسی‌شده، بعد از تثبیت base و تأیید مالک. الگوی PowerShell:

~~~powershell
$repo = "OWNER/REPO"
$prNumber = 0       # شماره واقعی PR
$expectedHead = "REVIEWED_HEAD_SHA"
$expectedBase = "REVIEWED_BASE_SHA"
$p = gh pr view $prNumber --repo $repo --json headRefOid,baseRefOid,isDraft,reviewDecision,mergeStateStatus | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $p.headRefOid -ne $expectedHead -or
    $p.baseRefOid -ne $expectedBase -or $p.isDraft -or
    $p.reviewDecision -ne "APPROVED" -or $p.mergeStateStatus -ne "CLEAN") {
    throw "STOP: PR not verified"
}
gh pr checks $prNumber --repo $repo
if ($LASTEXITCODE -ne 0) { throw "STOP: checks not green" }
# فقط بعد از تایید مالک و بررسی Policy Source در PR
gh pr merge $prNumber --repo $repo --merge --match-head-commit $expectedHead
if ($LASTEXITCODE -ne 0) { throw "STOP: merge failed" }
gh pr view $prNumber --repo $repo --json state,mergeCommit,mergedAt
gh api "repos/$repo/branches/main" --jq '.commit.sha'
~~~

مقادیر نمونه را جایگزین کنید. اگر Review مجاز در پیکربندی مخزن شکل دیگری دارد، طبق قرارداد همان مخزن بررسی کنید نه حذف شرط. موفقیت همه jobهای لازم روی **main و SHA نهایی Merge** را جدا بررسی کنید. اگر main جلو رفت، diff و اعتبار شواهد نسخه جدید را مجدداً ارزیابی کنید.

**Startup failure سیاست منبع:** اگر run بدون job آغاز نشده و قابل retry نیست، اول رویداد/اکانت و خطای Actions را بررسی کنید؛ موفقیت بقیه CI جایگزین آن نیست. برای PR #76 تغییر عنوان توسط مالک مجاز رویداد تازه ایجاد کرد و Policy Source موفق شد. رویداد تازه مجاز، نه تکرار بی‌هدف یا جعل status.

## ۵. پیش‌پرواز مشترک — پیش از هر انتشار واقعی

### ۵.۱ روی سرور (SSH، فقط‌خواندنی)

~~~bash
cat /usr/local/lib/rastisi/TOOLING_VERSION
sudo -u rastisi-deploy /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py status
readlink -f /srv/rastisi/current
systemctl is-active nginx.service rastisi-rc-20261111.service \
  rastisi-inbox-delivery.service rastisi-ops-worker.service rastisi-owner-signer.service
test ! -e /etc/rastisi/offline-fence/closed.json && echo "NO MAINTENANCE MARKER"
stat -c '%n %d:%i %U %a' /srv/rastisi/state/deploy.lock
df -h /srv/rastisi
free -h
sudo nginx -t
~~~

در صورت نیاز بررسی live plan با شناسه **واقعی** release:
~~~bash
sudo -u rastisi /usr/bin/python3 /usr/local/lib/rastisi/rastisi_app_task.py \
  migrate-plan --release '<RELEASE_ID>'
~~~

معیار: وضعیت سالم، active SHA و لینک current هماهنگ، busy=false، in_progress=null، incident=null، marker آفلاین غایب، پنج سرویس فعال، قفل موجود و غیر symlink، ظرفیت دیسک/RAM/DB/Redis کافی؛ job فعال یا معلق متناقض در `/ops/jobs/` نباشد. برنامه migration نسخه **فعلی** به‌طور معمول خالی است. هشدار backup/restore رفع شود. اگر برنامه فعلی migration معوق دارد علت روشن شود نه اجرای دستی.

swap پر، فشار RAM، دیسک رو به اتمام، پایگاه داده مشغول، prepared transaction یا نویسنده غیرمنتظره پیش از تغییر بررسی شود. عدد ظرفیت ثابت برای همه releaseها نداریم؛ اندازه artifact، venv جدید، static، فضای restore scratch و headroom لازم باید برآورد شود. به‌روزرسانی OS، پاک‌کردن releaseها یا تغییر swap را با انتشار برنامه ترکیب نکنید.

### ۵.۲ روی لپ‌تاپ (PowerShell، فقط‌خواندنی)

~~~powershell
$repo = "OWNER/REPO"
$source = "FULL_ACTIVE_PRODUCTION_SHA" # از status واقعی سرور
$target = gh api "repos/$repo/branches/main" --jq '.commit.sha'
if ($LASTEXITCODE -ne 0 -or $source -notmatch '^[0-9a-f]{40}$' -or
    $target -notmatch '^[0-9a-f]{40}$') { throw "STOP: SHA invalid" }
gh api "repos/$repo" --jq '{id,full_name,default_branch}'
if ($LASTEXITCODE -ne 0) { throw "STOP: repo identity" }
if ($source -eq $target) { throw "NO-OP: same SHA; inspect health" }
$cmp = gh api "repos/$repo/compare/$source...$target" | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $cmp.status -ne "ahead" -or $cmp.merge_base_commit.sha -ne $source) {
    throw "STOP: target is not a descendant of source"
}
gh run list --repo $repo --workflow ci.yml --branch main --event push --commit $target --limit 20 --json databaseId,headSha,status,conclusion,url
~~~

از میان اجراها CI صحیح روی push main با target کامل، همه jobهای مورد انتظار، بدون failure/cancel/skip غیرمجاز انتخاب شود. نتیجه خالی یا نامطمئن مساوی عبور نیست. اگر main عقب‌تر یا divergent است، ابتدا تاریخچه را بررسی و حل کنید.

## ۶. انتشار آنلاین روزمره — NONE و ADDITIVE

این مسیر عادی حتی برای تغییرات وسیع کدی و چند PR یکجا مناسب است، به شرط عبور از Guard و کنترل‌های سازگاری. نصب مجدد ابزار برای هر release لازم نیست.

### A — ساخت کاندید در GitHub

مدیر در PowerShell، پس از بخش ۵ و موفقیت CI main:
~~~powershell
$main = gh api "repos/$repo/branches/main" --jq '.commit.sha'
if ($LASTEXITCODE -ne 0 -or $main -ne $target) { throw "STOP: main changed" }
gh workflow run release-candidate.yml --repo $repo --ref main -f "sha=$target" -f "from_sha=$source"
if ($LASTEXITCODE -ne 0) { throw "STOP: dispatch failed" }
gh run list --repo $repo --workflow release-candidate.yml --event workflow_dispatch --branch main --commit $target --limit 10
~~~

Run ID همان dispatch را از خروجی یا Actions با زمان و SHA دقیق تعیین کنید، نه آخرین run دلخواه. اگر چند run با یک target هست، از روی زمان و candidate record، source و attempt را هم تطبیق دهید.
~~~powershell
$run = 0 # شناسه واقعی همان run
gh run watch $run --repo $repo --exit-status
if ($LASTEXITCODE -ne 0) { throw "STOP: candidate failed" }
$r = gh api "repos/$repo/actions/runs/$run" | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $r.status -ne "completed" -or
    $r.conclusion -ne "success" -or $r.head_sha -ne $target -or
    $r.head_branch -ne "main" -or $r.event -ne "workflow_dispatch" -or
    $r.path -ne ".github/workflows/release-candidate.yml") {
    throw "STOP: wrong CI run"
}
$r | Select-Object id,run_attempt,head_sha,conclusion,path
gh api "repos/$repo/actions/runs/$run/artifacts" --jq '.artifacts[] | {name,id,expired,digest}'
~~~

کنترل کنید repository/head_repository، ID پایدار، مسیر Workflow، target/source/attempt، candidate.json، artifact های `candidate-<target>` و `release-<target>`، digestها و همه تست‌های لازم همان run منطبق باشند. نحوه دانلود فقط JSON کوچک و تطبیق source در بخش E راهنمای قبلی آمده است؛ ابزار پنل نیز شواهد معتبر را دریافت می‌کند. Workflow [release-candidate.yml](../../.github/workflows/release-candidate.yml) تست است نه deploy. در سطح REVIEW/DESTRUCTIVE به مسیر آفلاین بروید؛ CI یا Guard را تغییر ندهید تا انتشار آنلاین ممکن شود.

### B — پنل، Stage و Backup/Restore

1. در `/ops/releases/`، «کشف خودکار کاندیدهای آماده» یا همگام‌سازی CI؛ کاندید دقیق target و run را باز کنید.
2. source، target، digest، CI ID و سطح migration را با شواهد مستقل تطبیق دهید.
3. «مرحله‌بندی بسته» یا کنترل خودکار آماده‌سازی. Stage بسته معتبر را روی سرور دانلود، کنترل، unpack و venv را آماده می‌کند؛ active و schema زنده در این مرحله تغییر نمی‌کنند. release_id و نتیجه job را ثبت کنید.
4. «فقط آماده‌سازی پشتیبان تازه» یا مسیر خودکار؛ پشتیبان معتبر با همان source، target و artifact binding، verify و آزمایش restore در scratch ضروری است. پشتیبان source دیگر بعد از انتشار قبلی شاهد این انتشار نیست.
5. Job و گزارش ممیزی را بررسی کنید. اگر درصد ۲۵ تا ۱۰۰ می‌پرد یا در ۱۵ می‌ماند، درصد فعلی اندازه‌گیری زمان واقعی نیست. از log و وضعیت واقعی worker/engine استفاده کنید؛ اجرای دوباره، kill یا ایجاد job دوم ممنوع.
6. پس از stage و backup همه گیت‌های پیش‌نیاز سبز باشند.

### C — هشت گیت واقعی

| گیت | معنی و اقدام در رد |
| --- | --- |
| sha_binding | source و target متمایز و صحیح؛ artifact fingerprint معتبر؛ mismatch = کاندید تازه |
| active_source_match | Source = active.json واقعی؛ drift = محاسبه و ساخت مجدد |
| no_incident | هیچ بحران/کار ناتمام/شاهد backup/restore شکست‌خورده؛ ابتدا recovery |
| migration_safety | آنلاین فقط NONE/ADDITIVE؛ ناسازگار = آفلاین |
| ci_green | همه آزمون‌های لازم run دقیق از منبع معتبر؛ شکست/انقضا = شواهد تازه |
| backup_evidence | پشتیبان و restore تازه و منطبق؛ سقف سخت ۹۰ دقیقه طبق قرارداد جاری، سیاست میزبان ممکن است سخت‌تر باشد |
| repo_identity | ID عددی کاندید = مخزن فعال + anchor مورد اعتماد root؛ mismatch = بررسی اتصال |
| owner_approval | مجوز مستقل سالم و مصرف‌نشده برای intent دقیق؛ تغییر شواهد = مجوز تازه |

Stage کنترل مستقل آماده‌سازی نیز هست. برخی برچسب‌های UI تعداد تاریخی ۶/۷ را نشان می‌دهند؛ مرجع فنی [engine_adapter.py](../../apps/ops_center/services/engine_adapter.py) و [runner.py](../../apps/ops_center/runner.py). هیچ گیت لازم را براساس رنگ یک کارت حذف نکنید.

### D — تأیید مالک

قبل از تأیید مجدد main و source را بخوانید؛ اگر source عوض شده کاندید تازه لازم است. برای هم‌ترازی کامل، اگر main عوض شد، کاندید جدید از source واقعی بسازید؛ اگر مالک عمداً target قبلی بازبینی‌شده را انتخاب کند اختلاف را ثبت کنید.

در پنل «تأیید از طریق سرور (SSH)» یا WebAuthn مجاز را انتخاب کنید. در SSH با root برای request جاری:
~~~bash
sudo rastisi-ops issue-code -- '<REQUEST_ID>'
~~~
**دو خط تیره `--` در الگوی عملیاتی ما لازم است**: بعضی شناسه‌ها با خط تیره شروع می‌شوند و argparse در دستور قدیمی پنل آنها را گزینه تلقی می‌کند؛ کوتیشن به‌تنهایی کافی نیست. شناسه واقعی را به‌جای placeholder قرار دهید.

خروجی شامل ACTIVATE یا ROLLBACK، repo/host، run/release، source/target، artifact، CI و backup/evidence است. همه را با پنل تطبیق دهید. فقط مالک پس از مقایسه دقیق عبارت `ISSUE CODE` را تعاملی وارد کند. کد ۸ رقمی را مستقیم در همان درخواست پنل وارد کنید؛ در Git، chat، اسکرین‌شات یا گزارش ذخیره نکنید. اگر مغایرت، انقضا یا لغو شد، درخواست تازه معتبر بسازید. در WebAuthn از authenticator ثبت‌شده و origin/RP-ID مورد اعتماد استفاده کنید. مجوز امضاشده توسط owner-signer و مصرف زیر قفل است؛ صدور کد به‌تنهایی activate نیست.

### E — فعال‌سازی و پذیرش

پنل Worker مجاز را صف می‌کند. [موتور انتشار](../../deploy/release/rastisi_release.py) gate و preflight، backup policy، migration مجاز، static، سوئیچ current، restart کنترل‌شده، health/smoke و ثبت active را انجام می‌دهد. توقف کوتاه در restart ممکن است. صبر کنید تا نتیجه job و وضعیت موتور توافق کنند؛ قطع ارتباط SSH/مرورگر دلیل اجرای دوم نیست.

پس از پایان:
- status و `active.json`، `current` دقیقاً target/release؛ run نتیجه موفق (exit 0)، بدون incident، marker/in_progress و lock آزاد.
- plan نسخه جدید خالی؛ migrationهای اعمال‌شده دقیقاً فهرست مجاز؛ `migrations_applied: []` فقط یعنی در **همان اجرا** چیزی اعمال نشده، نه اینکه DB هیچ سابقه migration ندارد.
- Nginx، web، inbox، worker، signer سالم؛ smoke خانه/ورود/robots، admin مجاز، static/media و Studio متناسب با تغییر. redirect به login اثبات render احراز هویت‌شده نیست؛ مالک آزمون مربوط را در فروشگاه آزمایشی مجاز انجام دهد.
- دامنه اصلی و فروشگاه واقعی مانند thermco.ir با HTTPS فقط‌خواندنی؛ همه دامنه‌های متاثر را کنترل کنید. سفارش یا پرداخت واقعی برای تست ایجاد نکنید مگر با مجوز مستقل.
- SHA active را **با target منتخب و main فعلی جداگانه** مقایسه کنید. main جدید = انتشار بعدی، نه ادعای تطابق کامل.
- مدت queue/build/backup/stage/activation و اختلال کاربر جدا ثبت شود؛ ادامه نظارت 5xx، worker lag و callback reconciliation.

## ۷. تغییرات تجمیعی، Hotfix، وابستگی و نسخه هم‌SHA

فرض Production روی A و main پس از سه PR روی D است (A → B → C → D). **یک** candidate از A تا D بسازید. Migration Guard و CI کل اختلاف A...D را بررسی می‌کنند. B یا C را source نزنید اگر فعال نیستند. اگر کل اختلاف destructive شد، اندازه PRها مجوز آنلاین نیست. برای migration بزرگ از قبل expand → backfill کنترل‌شده قابل ادامه → switch سازگار → contract در انتشار جدا با تأیید خاص طراحی شود. مراحل اجرا‌نشده را وضعیت فعلی ثبت نکنید.

تغییر lock باید از hash-pinned wheelhouse و همان ABI/platform استفاده کند. venv قدیمی فقط با تطابق دقیق قابل reuse است؛ دانلود ناامن، pip روی current یا حذف lock ممنوع. build CI و آماده‌سازی پیش از سوئیچ انجام می‌شوند.

Hotfix باید کم‌دامنه با PR/CI/پذیرش باشد. اگر نسخه جدید سالم ولی باگ عملکردی دارد rollback مجاز یا fix-forward؛ اگر schema ناسازگار است fallback کد قدیم ممنوع. direct commit روی production از GitHub جداشدگی خطرناک ایجاد می‌کند.

اگر source==target، کاندید عادی جدید لازم نیست و workflowهای عادی source/target متمایز می‌خواهند. ابتدا integrity، release manifest، runtime preflight و وضعیت فعال. اگر نیاز واقعی به بازاستقرار همان SHA (خرابی فایل/اثبات integrity یا بازیابی) دارید، قرارداد same-SHA [خط لوله](RELEASE_PIPELINE.md) و تست‌ها را بررسی کنید؛ helper و مجوز مناسب لازم است و بایت‌های متفاوت با manifest ناسازگار باید رد شوند. از همان SHA برای دورزدن backup، owner approval یا incident استفاده نکنید. مستندات صرف می‌تواند تا انتشار برنامه بعدی جمع شود؛ اگر الزام مالک تطابق دقیق SHA است، پس از Merge مستندات هم کاندید استاندارد NONE از source واقعی بسازید.

## ۸. سیاست Migration و بازگشت

[Migration Guard](../../deploy/release/migration_guard.py) تغییر فایل migration بین source و target را طبقه‌بندی می‌کند (نه صرفاً تعداد migration معوق). **سطح Guard و live plan هر دو مهم‌اند؛ گزارش ایستا جایگزین بررسی زمان اجرا نیست.**

| سطح | نمونه معمول (طبقه‌بندی نهایی با کد) | سیاست |
| --- | --- | --- |
| NONE | بدون تغییر migration در اختلاف | آنلاین؛ در نبود migration جدید rollback کد مطابق موتور |
| ADDITIVE | جدول/ستون سازگار، عملیات افزایشی بررسی‌شده | آنلاین؛ N-1 روی schema جدید واقعاً آزمون شود |
| REVIEW | تغییر رفتار یا داده با ایمنی N-1 اثبات‌نشده | آفلاین، backup و fence |
| DESTRUCTIVE | حذف/rename ساختار، تغییر migration تاریخی، تغییرات برگشت‌ناپذیر | آنلاین ممنوع؛ فقط طرح مستقل دقیق با مجوز مخرب و reopen جدا |

افزودن index یا column روی جدول بزرگ ممکن است قفل/کندی ایجاد کند حتی اگر Guard افزایشی باشد. برنامه زمان، backfill دسته‌ای، قفل، حجم و آزمون scratch جدا بررسی شود. فایل migration تاریخی را edit نکنید. `manage.py migrate`، دانش ناقص `--fake` یا SQL دستی به جای موتور ممنوع.

Rollback کد schema را به عقب نمی‌برد. اگر `rollback_safe_to_previous: false` اعلام شد، با وجود previous بازگشت عادی مجاز نیست. `true` فقط برای previous همان مرز شناخته‌شده معنا دارد، نه همه نسخه‌های دورتر.

## ۹. مسیر آفلاین REVIEW / DESTRUCTIVE — عملیات ویژه

**این مسیر یک اسکریپت تک‌کلیکی عمومی برای هر تغییر سنگین نیست.** V17 پیش‌پرواز، recover-close، تشخیص شروع سرویس و gate را اصلاح کرده؛ نیاز به بررسی host-specific، approvals، inventory و شواهد مستقل پابرجاست. قبل از پنجره، طرح نسخه جاری و نحوه بازگشایی آماده باشد؛ روی سایت عمومی تست نگهداری نکنید.

### ۹.۱ ساخت ابری بدون آپلود بسته از لپ‌تاپ

بعد از گام ۵ و سبز شدن main، مطابق [OFFLINE_CLOUD_CANDIDATE](OFFLINE_CLOUD_CANDIDATE.md):
~~~powershell
gh workflow run offline-cloud-candidate.yml --repo $repo --ref main -f "sha=$target" -f "from_sha=$source"
if ($LASTEXITCODE -ne 0) { throw "STOP: dispatch failed" }
gh run list --repo $repo --workflow offline-cloud-candidate.yml --event workflow_dispatch --branch main --commit $target --limit 10
~~~
Run قطعی را تعیین و `gh run watch <RUN_ID> --repo ... --exit-status` اجرا کنید. مسیر آفلاین، main، repository، source/target، تمام jobs و attempt. بسته `offline-cloud-release-<target>-<attempt>` حاوی tar و candidate.json است. پس از انقضای artifact (۳۰ روز در workflow بررسی‌شده)، build/CI تازه. اگر retry لازم شد **همه jobs همان run** را rerun کنید؛ خروجی attempts متفاوت را مخلوط نکنید.

ابزار کوچک [fetch_offline_cloud_candidate.py](../../deploy/release/fetch_offline_cloud_candidate.py) از commit بررسی‌شده دریافت، SHA256 مستقل آن را تطبیق و در مسیر تحت مالکیت root و قابل خواندن برای rastisi منتقل کنید. از حساب app و credential فقط‌خواندنی موجود، بدون چاپ توکن:
~~~bash
systemd-run --wait --pipe --collect \
  --property=User=rastisi \
  --property=EnvironmentFile=/etc/rastisi/ops-center.env \
  /usr/bin/python3 /PATH/TO/REVIEWED/fetch_offline_cloud_candidate.py fetch \
  --repo OWNER/REPO --run-id RUN_ID --from-sha SOURCE_SHA --sha TARGET_SHA \
  --output /var/tmp/rastisi-offline-cloud-RUN_ID
~~~
این الگو placeholder دارد؛ خروجی تازه و غیرموجود باشد. verified fetch، repository/attempt، workflow path/name (از جمله run-name دقیق حاوی SHA)، CI، ZIP و tar hash، manifest و record، source/target و main را بررسی می‌کند. mismatch یعنی توقف، نه استفاده از helper قدیمی یا دور زدن شرط. فایل برنامه customer data ندارد؛ نیازی به آپلود بسته حجیم از لپ‌تاپ نیست.

### ۹.۲ Stage قبل از بستن سایت

ابتدا tooling متناظر مستقل نصب و احراز شود (بخش ۱۲). Stage با artifact hash مستقل منطبق با candidate:
~~~bash
(
  set -euo pipefail
  TARGET='FULL_TARGET_SHA'
  HASH='VERIFIED_TAR_SHA256'
  ARTIFACT='/actual/downloaded/package.tar.gz'
  echo "$HASH  $ARTIFACT" | sha256sum -c -
  WORK=$(mktemp -d /var/tmp/rastisi-stage.XXXXXX)
  chown rastisi-deploy:rastisi "$WORK"
  chmod 700 "$WORK"
  install -o rastisi-deploy -g rastisi -m 400 "$ARTIFACT" "$WORK/release.tar.gz"
  systemd-run --wait --pipe --collect --property=User=rastisi \
    /usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py stage \
    --artifact "$WORK/release.tar.gz" --sha "$TARGET" --sha256 "$HASH"
)
~~~
فقط در صورت success نتیجه stage و release_id را ثبت کنید؛ status باید source سابق فعال و هدف staged باشد. اگر دانلود، venv یا stage شکست خورد سایت را نبندید. در صورت re-stage، وضعیت و هویت artifact دوباره بررسی شود.

### ۹.۳ طراحی و بازبینی پنجره، inventory جدید

- بازخوانی source/target/release/hash، گزارش migration و live plan **هدف stage**؛ ثبت همه migrationهای مرتب‌شده و خطر واقعی.
- snapshot مستقل داده مرتبط به تغییر (دامنه‌ها شامل tenant ID، وضعیت و تاریخچه مالکیت، retired hostname و registry، cart و checkout cycles، سفارش و مالی، media و هویت inode) بدون داده خصوصی در Git.
- موجودی همه نویسنده‌ها: وب، inbox/worker، cron/timers، jobها، queue، direct DB and media writers، سرویس بیرونی، اتصال DB، prepared transactions، callbacks؛ بررسی listener و DNS همه میزبان‌های public. بررسی localhost به‌تنهایی اثبات نبود remote writer نیست؛ مالک/مدیر موجودی و فرضیات را صریح تأیید کند.
- review تغییر Nginx فقط دامنه‌های مربوط، candidate و original هر فایل، رفتار local smoke، gate systemd identities/permissions، مجوز DB/ACL، مسیر verifier و approval، lock inode، root-owned ancestry.
- inventory و controller-review و شاهدهای جاری با hashهای دقیق و run یکتا طبق [قرارداد کامل آفلاین](OFFLINE_REVIEW_RELEASE.md) و [controller](../../deploy/release/offline_controls/maintenance_controller.py). inventory قدیمی متعلق به target دیگر قابل استفاده نیست. همه شاهدها واقعی و مستقل بازبینی شوند.
- تمرین ایزوله مشابه Production با metadata واقعی، actual service identities، lifecycle کامل، TLS و data reconciliation، timing و failure injection؛ آزمون V17 لازم ولی کافی نیست (بخش ۱۵).
- از قبل زمان مجاز توقف و مالک تصمیم‌گیر برای abort/fix-forward/restore و بازگشایی تعیین شود. backup عادی پیش از پنجره مفید است اما **نقطه بازیابی نهایی بعد از fence** جدا لازم است.

### ۹.۴ توالی Controller (پس از تکمیل قرارداد و تأیید جدا)

Controller مسیر عمومی ساخت inventory نیست؛ اپراتور امین inventory/review را مطابق مرجع و کد تهیه می‌کند. هر phase با تأیید مالک مقید به run و inventory دقیق، در session مدیریت‌شده systemd ثبت شود. حلقه اجرای یکجا برای تمام phases ممنوع.

الگوی اجرای **فقط یک phase تأییدشده**؛ RUN شناسه واقعی، PHASE یکی از گزینه‌های جدول:
~~~bash
RUN='<REVIEWED_RUN_ID>'
PHASE='<ONE_APPROVED_PHASE>'
systemd-run --wait --pipe --collect \
  /usr/bin/python3 /usr/local/lib/rastisi/offline_controls/maintenance_controller.py \
  "$PHASE" --owner-approved-run "$RUN"
~~~

| Phase | قبل از شروع | نتیجه / شرط ادامه |
| --- | --- | --- |
| close | بازبینی مستقل، مالک اجازه شروع maintenance؛ V17 preflight هویت واقعی سرویس‌ها | fencing پایدار public edge و همه writerها؛ marker و journal واقعی، `fenced` تأیید |
| recover-close | فقط timeout/interruption بعد از close با همان run، مجوز مستقل | فقط مشاهده مجدد fence کامل و source/migration ledger ثابت و ثبت milestone؛ نه تکرار stop/ACL/Nginx |
| backup | fence پایدار و milestone معتبر | پشتیبان نهایی DB + media و verify + isolated restore؛ `backup-verified` |
| approval | source/target، manifest/CI/plan/fence/backup نهایی منطبق؛ مالک migration را تأیید می‌کند | approval محدود؛ DESTRUCTIVE پرونده جدا با عبارت دقیق گزارش و هش recovery |
| activate | approval معتبر و منقضی‌نشده؛ مهاجرت‌ها همان plan | migration، web محلی سالم، edge و سایر writerها بسته؛ `activated` و active مطابق |
| reopen | plan خالی، سلامت محلی، داده و مالکیت و مالی reconcile، owner reopen جدا در DESTRUCTIVE | resume permit دقیق، service/ACL و nginx بازگردانده، تست دامنه‌ها، حذف marker فقط توسط controller و `reopened` |
| abort | فقط اگر controller ثابت کند baseline بدون تغییر schema/داده و rollback-safe است؛ تأیید مالک | resume فقط release اولیه معتبر؛ اگر schema ممکن است تغییر کرده، abort معمول مجاز نیست |

**DESTRUCTIVE:** مالک بعد از final backup و restore، دقیقاً run، source، target، manifest، plan و عبارت `destructive_ack_phrase` گزارش را تأیید می‌کند؛ اپراتور امین `owner-destructive-approval.json` را طبق قرارداد واقعی ثبت می‌کند. پس از فعال‌سازی `post-migration-evidence.json` با شواهد واقعی و `owner-destructive-reopen.json` لازم است؛ booleanها فقط پس از اثبات checks. جزئیات فیلدها و expiry در مرجع آفلاین. هر مرحله nonzero = توقف، بررسی journal و live state. اگر SSH قطع شد، وضعیت unit و journal بررسی شود. تکرار کور ممنوع.

### ۹.۵ پرداخت قدیمی، callback و داده‌ها

فاکتور پرداخت‌نشده **به‌خودی‌خود** مانع همه انتشارها نیست. pending محلی نیز دلیل موفق/ناموفق بودن تراکنش در provider نیست. برای آفلاین خطر callback رسیدگی نشده و writerهای فعال مهم است. V16 و V17 مسیر محدود reviewed carry-forward برای DESTRUCTIVE با migration cart/store بازبینی‌شده دارند: فقط تلاش Zibal pending قدیمی‌تر از هفت روز، session موجود، بدون payment ID، invoice کاملاً پرداخت‌شده با مانده صفر، تطابق مبلغ/ارز/store و sibling موفق. fingerprint تمام attempt/invoice/sibling ثابت باشد. pending جدید، تغییر fingerprint، invoice باز، webhook/order/reconciliation/SMS حل‌نشده یا migration مالی خارج scope مسدود می‌شوند. نبود نتیجه در پنل درگاه دلیل ثبت «ناموفق» یا حذف رکورد نیست.

برای مورد واجد شرایط `historical_payment_policy: carry-forward-paid-invoice-v1`، witness واقعی و digest، طرح حقیقی recovery و پذیرش ریسک مالک طبق مرجع تخصصی. Handoff `historical-payment-recovery-pending.json` قبل از resume ثبت می‌شود. هیچ حذف داده یا جعل expiry/payment success، تماس خودکار جدید یا تغییر وضعیت مالی توسط ابزار انتشار انجام نمی‌شود. پس از reopen پیگیری idempotent طبق پلان و outcome واقعی؛ handoff مساوی پرداخت reconcile‌شده نیست. busy commerce متفاوت = طرح خاص.

## ۱۰. Rollback، Repair و Restore — سه عملیات متفاوت

### ۱۰.۱ بازگشت آنلاین کد

در صورت خطای سوئیچ/smoke، موتور فقط وقتی می‌تواند خودکار به previous برگردد که سازگاری با schema و داده اثبات‌شده باشد. نتیجه run با current/active تطبیق داده شود. اگر rollback سالم شد علت PR جدید و سلامت عمومی ثبت شود. اگر INCIDENT وجود دارد آن را پاک نکنید.

برای باگ **بعد از** انتشار موفق:
1. status idle، no incident و `rollback_safe_to_previous: true`، previous معتبر و سازگار؛ مقصد در پنل مجاز باشد.
2. `/ops/releases/history/`، نسخه دقیق، علت، backup/evidence لازم طبق سیستم، مجوز مستقل owner operation=ROLLBACK.
3. صدور کد با الگوی `--` یا WebAuthn؛ اجرا از پنل.
4. health/smoke، active SHA، لینک و plan؛ DB به عقب برنمی‌گردد و داده‌های جدید نباید حذف شوند.
5. main را force reset نکنید؛ اصلاح source روی PR، CI و candidate جدید با source واقعی پس از rollback. اختلاف موقت main/production ثبت شود.

### ۱۰.۲ Incident و Repair/Fix-forward

تشخیص دهید تا کدام مرحله رفته‌اید: قبل marker؛ fence ناقص؛ fence کامل؛ backup؛ قبل migration؛ migration شروع/ناقص؛ سوئیچ؛ health؛ پس از resume؛ edge باز. return code، تغییر لینک، migration ledger و actual DB به همراه journal معتبرند؛ یک عکس پنل یا status خطا کافی نیست.

- قبل migration اگر baseline بدون تغییر ثابت شد، abort رسمی controller یا rollback امن موتور با مجوز.
- اگر migration ممکن است شروع شده باشد یا irreversible است، fence و INCIDENT حفظ؛ code-only rollback ممنوع. migration دستی دوباره، تغییر ACL/Nginx برای باز کردن سایت، نوشتن جعلی active/journal، دستکاری owner approval و حذف marker ممنوع.
- اگر مشکل فقط permission gate یا metadata پس از migration است، شواهد و نسخه واقعی را ثبت کنید. fix-forward نیاز به بازبینی مستقل کد/فایل دقیق، مالک، اثبات schema و داده، لاگ و recovery point دارد؛ patch emergency حادثه قبلی دستور عمومی نیست. ابتدا اصلاح قابل تست در مخزن و tooling امین. V17 recovery عمومی هر migration شکست‌خورده را خودکار نکرده است.
- `resolve --note` تنها پس از رفع علت، اثبات سلامت/تطبیق واقعی و رویه تخصصی؛ نه اولین راه‌حل یا جایگزین reconcile/reopen. `--ignore-incident`، `--unsafe-ack`، `--skip-backup-check-ack` و `--allow-migrations` مسیر معمول پنل نیستند و برای دورزدن کنترل استفاده نشوند.

### ۱۰.۳ بازیابی داده و از دست رفتن میزبان

Backup داشتن ≠ restore اثبات‌شده. برای خرابی داده از recovery point صحیح کنترل‌شده با backup manifest، checksums، سازگاری نسخه، DB و رسانه و config مرتبط استفاده کنید. بازیابی اول در **scratch یا میزبان مستقل** بدون اتصال به مسیرهای live، سپس تطبیق tenant/store/order/payment/media، migration ledger، شمارش و صحت محتوایی، آزمون برنامه و مالک. داده جدید بین backup و حادثه باید جدا ارزیابی و حفاظت شود؛ بازگردانی می‌تواند آن را از دست بدهد. RPO (حداکثر فاصله داده قابل از دست دادن) و RTO (زمان هدف بازیابی) را برای حادثه تعیین کنید؛ ۱۰ ثانیه آنلاین برابر RTO بحران نیست. هر cutover به دیتابیس Production تأیید صریح جدا و طرح حفاظت داده لازم دارد. [Backup and recovery](BACKUP_AND_RECOVERY.md) زمینه قدیمی‌تر دارد؛ Restic/laptop mode فعلی و کد backup/restore را بررسی کنید، هیچ restore عمومی psql/pg_restore روی زنده انجام نشود.

## ۱۱. بکاپ و بازیابی در همه مسیرها

- آنلاین: backup قبل activate با source معتبر و verify و drill روی scratch؛ به مهلت و binding اعتماد کنید نه ساعت فایل. پنل می‌تواند آماده‌سازی خودکار را صف کند.
- آفلاین: backup **بعد از بسته شدن کامل نویسنده‌ها و قبل migration**؛ backup قبلی صرفاً نقطه کمکی است. fence در تمام فاصله حفظ شود. mode نصب‌شده (Restic یا receipt معتبر laptop) و قرارداد احراز شود؛ حالت تاریخی را از روی حدس انتخاب نکنید.
- بازیابی ایزوله، dump دقیق، fingerprint و manifest، integrity Restic و restore DB/رسانه طبق policy؛ نه فایل خالی یا تست syntax. backup set، evidence record و restore drill ref به release bind شوند.
- زمان‌بندی و monitoring بکاپ مستقل از انتشار. بعد از نصب ابزار ممکن است unit وجود داشته ولی timer enable/start نشده باشد؛ وضعیت `/ops/backups/`، `/ops/automation/` و `systemctl list-timers --all`. فعال‌کردن timer، پاک‌سازی retention یا تغییر محل backup یک عملیات زیرساختی جدا با بررسی storage/سیاست و مجوز است. موفقیت یک بکاپ release، اثبات زمان‌بندی روزانه نیست.
- backup و token در GitHub Actions و Git قرار نگیرند؛ دسترسی محدود، رمزنگاری/retention، مانیتورینگ شکست، گزارش بدون داده خصوصی.

## ۱۲. ارتقای مستقل Tooling (V17 و بعد)

وقتی ابزار release/backup/signer/installer تغییر کرده یا نسخه جدید الزام دارد؛ تغییر صرف app از مسیر ۶/۹. مقایسه label کافی نیست. قرارداد [installer](../../deploy/bootstrap/install_ops_tooling.py) و بخش K [راهنمای قبلی](RELEASE_GUIDE_FA.md) مرجع دستور کامل تولید archive است.

1. exact SHA بازبینی‌شده و CI لازم روی main؛ فهرست ابزار و diff را بررسی کنید. روی محیط امین خارج Production از git archive **محدود به deploy/** و installer بررسی‌شده manifest مستقل بسازید؛ SHA256 archive، manifest و installer را ثبت کنید. raw bytes Git، مراقب CRLF/LF ویندوز؛ هیچ تبدیل پنهان یا محاسبه مجدد هش برای قبول فایل دستکاری‌شده.
2. فایل‌های کامل و manifest به پوشه تازه امن منتقل شوند. archive hash قبل استخراج و اجرای installer؛ manifest و فایل‌های فهرست‌شده با منبع مستقل تطبیق. symlink / path traversal / extra files = توقف. در روش delta فقط درخت **کامل قبلی که همه فایل‌هایش با manifest بررسی شده‌اند** و فایل‌های دقیق جدید از commit هدف؛ manifest نهایی مطابق مقدار مستقل. نبود فایل را با copy تصادفی رفع نکنید.
3. preflight idle، no marker، lock inode ثابت، active digest اولیه، سرویس‌ها سالم؛ از simultaneous release/backup/worker mutating job جلوگیری شود. dry-run نصب با root. مسیر root-owned source و manifest دقیق:
~~~bash
/usr/bin/python3 "$WORK/src/deploy/bootstrap/install_ops_tooling.py" \
  --source "$WORK/src" --manifest "$WORK/manifest.sha256" \
  --expect-manifest-sha256 "$EXPECTED_MANIFEST_SHA"
~~~
4. پس از مشاهده plan و **تأیید صریح مستقل مالک**، همان source و manifest و هش‌ها را دوباره کنترل و فقط سپس apply:
~~~bash
systemd-run --wait --pipe --collect \
  /usr/bin/python3 "$WORK/src/deploy/bootstrap/install_ops_tooling.py" \
  --source "$WORK/src" --manifest "$WORK/manifest.sha256" \
  --expect-manifest-sha256 "$EXPECTED_MANIFEST_SHA" --apply
~~~
متغیرها از انتقال واقعی پر شوند. Installer تراکنش و تعویض درخت، نسخه قبلی/backup config، unit files/daemon-reload را مدیریت می‌کند؛ هیچ unit جدید را خودکار enable/start نمی‌کند و restart عمدی برنامه در نصب استاندارد ندارد.

5. status تراکنش committed، TOOLING_VERSION و digest installed bytes، check-config، lock inode و active.json بدون تغییر، سرویس‌ها active، سلامت public تأیید شود. در خطا journal و backup قدیمی محفوظ و طبق بخش K rollback همان transaction با source و manifest دقیق؛ rollback tooling مستقل از برنامه/schema. بازگشت ابزار به نسخه‌ای که قرارداد schema/fence فعلی را پشتیبانی نمی‌کند ممنوع.
6. اگر برنامه main نیز تغییر یافته، اکنون کاندید **جدا** بسازید یا ادامه دهید؛ نصب tooling به معنی تطابق کد app با main نیست.

## ۱۳. تغییر مخزن، نام، owner یا credential

شناسه اعتماد **عدد repository ID** به‌علاوه تاریخچه source است؛ slug به‌تنهایی کافی نیست. مرجع کامل هشت حالت و فرمان‌های root در بخش C [راهنمای قبلی](RELEASE_GUIDE_FA.md).

| سناریو | اقدام |
| --- | --- |
| اتصال اولیه public/private | token fine-grained read-only Contents/Actions برای همان مخزن، config trusted ID توسط root، ثبت slug در پنل |
| rename یا owner transfer همان ID | ID از API احراز و slug جدید پنل ذخیره؛ credential بررسی؛ تغییر ID بی‌دلیل ممنوع |
| مخزن جدید ID دیگر و تاریخچه مشترک | هیچ job فعال/صف و incident؛ نسب Git از SHA فعال؛ backup محرمانه config؛ تغییر anchor root و token در صورت نیاز؛ تأیید صریح مالک در پنل؛ کاندیدهای قدیم superseded و approvalهای معلق باطل؛ candidate تازه |
| بدون تاریخچه مشترک یا main عقب‌تر | توقف؛ تاریخچه و نسب صحیح برقرار؛ بدون bypass |
| token منقضی یا 403/404 | شبکه، scope و repo access؛ rotation امن، بدون چاپ token؛ restart محدود در صورت نیاز با پنجره مشخص |
| اتصال ناموفق | فایل config backup همان تراکنش امن برگردد، سرویس‌های تعیین‌شده و سلامت و پنل verify؛ DB دستکاری نشود |

مخزن زمان تدوین: `manouchehr94-ux/Rasti_on_server-14050824`، ID `1458492043`؛ برای نسخه جدید با API دوباره کنترل. مدیریت از `/ops/automation/` و «فقط ذخیره تنظیمات»، نه deploy. اگر تغییر root-owned env نیاز به restart web/worker دارد اثر آن بر دسترسی برنامه‌ریزی شود. app/signer/host trust خارج قرارداد تغییر نکند.

## ۱۴. جدول واکنش عملیاتی به خطا

| نشانه | تشخیص/اقدام اول | ادامه ممنوع تا |
| --- | --- | --- |
| CI قرمز یا Policy Source startup_failure | log exact run و HEAD، مجوز account، event و check؛ PR اصلاح یا event مجاز تازه | همه چک‌های لازم موفق |
| run سبز ولی fetch exact-run refused | metadata API name/path/display_title، repo/head/attempt/source و نسخه fetch tool | تطابق و ابزار بازبینی‌شده؛ نه حذف شرط |
| SHA active یا main تغییر کرده | status واقعی و compare، build تازه | source/target دقیق |
| artifact/manifest/hash mismatch | توقف، بازیابی exact bytes، از attempt درست | digests معتبر؛ نه overwrite hash |
| candidate در پنل پیدا نمی‌شود | API read-only repo ID، token، run و artifact expiry، sync و log | شواهد معتبر |
| stage error / disk full / venv | capacity، lock، wheelhouse؛ بررسی job و staged tree؛ prune فقط رسمی و بررسی‌شده | stage معتبر و active قبلی سالم |
| backup مربوط source قدیم، restore ناموفق | backup/restore تازه، log و scratch؛ علت رفع | evidence دقیق |
| SSH required request_id | دستور با `--`، ID همان درخواست؛ اگر منقضی است درخواست تازه | intent درست و مالک |
| درصد ثابت ۲۵ یا ۱۵ | log job و Worker، elapsed time و state؛ نه launch دوم | نتیجه نهایی واقعی |
| 503 با X-RastiSi-Fence آفلاین | maintenance عمدی/ناقص؛ marker و journal و verify | reconcile و reopen مجاز |
| close TimeoutExpired | فنس فیزیکی و source/ledger؛ recover-close تنها با شرایط V17 | fence کامل |
| service inactive بعد از systemctl start موفق | ExecCondition/Result و byte/permission/path واقعی؛ V17 preflight | علت رفع و health |
| migration خطا یا نیمه‌کاره | فنس/incident حفظ، ledger و schema و recovery point، متخصص و مالک | fix-forward/restore معتبر |
| 502 یا timeout هنگام online switch | correlate nginx/web/worker/engine و external probes؛ اگر نتیجه نامعلوم status | سلامت و تطابق، اگر طولانی شد incident escalation |
| Smoke fail/Studio auth redirect | محیط/host، مسیر، حساب مجاز و لاگ؛ redirect اثبات render نیست | smoke و پذیرش یا rollback امن |
| Reopen خطا، journal exists | همان run و شواهد immutable؛ milestone و resume permit؛ کپی دوباره بلوک overwrite ممنوع | recovery مورد تأیید |
| بحران یا lock busy | عملیات واقعی و مالک lock، wait یا recovery رسمی | no busy/in_progress/incident معتبر |
| فشار RAM/swap یا backup کند | ظرفیت و عملیات هم‌زمان بررسی | منابع کافی یا طرح جدا |
| HSTS security.W004 | هشدار امنیتی جدا؛ TLS همه دامنه‌ها و اثر HSTS بررسی | سیاست جدا؛ علت 502 را بدون سند به آن نسبت ندهید |

## ۱۵. گزارش حادثه ۲۸ دسامبر و اثبات V17

### ۱۵.۱ اتفاق و علت

انتشار آفلاین `c4073b731950…` → `4d4d74caa6df…` شامل ۱۶ migration (cart 0010 و stores 0021–0035) و طبقه DESTRUCTIVE بود. پس از fence و backup/restore نهایی، migration اعمال و لینک به release هدف منتقل شد. اما web شروع نشد. سه مشکل:
- close timeout پس از بسته‌شدن واقعی edge، writer و DB؛ نام دقیق subprocess timeout از لاگ حفظ نشده بود؛ verifier بعداً fence را تأیید کرد.
- پوشه journal با 0700 root-only برای service gate غیرقابل traverse بود.
- release.json حدود ۴۲۸۶۶ بایت بود، بیش از سقف ۱۶ KiB reader مشترک gate؛ حتی compact کردن ۲۶۴۹۴ بایت، حل مسئله نبود.

maintenance عمدی به 503 طولانی منجر شد؛ site پس از تشخیص و تعمیر اضطراری تحت فنس، سلامت و تطبیق داده باز شد. وضعیت code-only rollback به نسخه قدیمی false بود. آمار اعلام‌شده پنج دامنه، پنج ownership period و پنج registry، ۱۸ cart، صفر order و checkout cycle در محدوده بررسی؛ اثبات جامع همه داده‌ها نیست. شکست مرحله صدور reopen تعاملی در heredoc و FileExistsError در journal نشان داد retry دست‌نویس مناسب نیست؛ از کنترل‌های رسمی با شواهد immutable استفاده کنید. شناسه‌های کاربری، پرداخت و لاگ خصوصی در این سند ذخیره نشده‌اند.

### ۱۵.۲ اصلاحات و شواهد

| مورد | شاهد ثبت‌شده |
| --- | --- |
| PR #76 V17 | [PR](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/76)، HEAD بررسی‌شده `b22ed6fd17916668a210c17f62d0cab0fb81cc35`؛ Merge `c6c1fd4b458463348762a4bf23071c08e35823a6` |
| Policy Source | [run 52450011514](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52450011514) موفق پس از startup_failure |
| آزمون حادثه | workflow اختصاصی real systemd/nginx/PostgreSQL synthetic، ۲۱ check موفق PR گزارش‌شده |
| تغییر V17 | traversal فقط 0711 برای run directory و شاهدهای حساس 0600؛ metadata bounded 1 MiB فقط release.json، سایر control records 16 KiB؛ preflight واقعی قبل fence، retry یک‌بار observation و recover-close، بررسی active web و failure reason محدود |
| نصب واقعی tooling ۲۹ دسامبر | ۵۸ فایل manifest بررسی‌شده، SHA256 `39927c7e31beb9de6157b2cb1bfb94ec2aa04e6c5898029b7cb56f739358b8bc`؛ dry-run و apply موفق، lock/active unchanged و پنج سرویس فعال |
| کاندید آنلاین بعدی | [run 52472383304](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52472383304)، ۲۲/۲۲ job، from `4d4d74caa6df…`، target `c6c1fd4b4584…`، NONE |
| Stage/backup | release `20261229T075722Z-c6c1fd4b4584`، backup set `20261229T075500Z-a30a775b5c06`، verify و restore موفق در پنل |
| Activation آنلاین واقعی | source فوق → target فوق، پنل «انتشار موفق» و active.json، run `20261229T080524Z-1c2d51e12047192c26c772d5ae0e485b`؛ migration جدید ندارد؛ ثبت فعال 08:08:55 UTC؛ پایان 08:09:23 UTC طبق گزارش عملیات |

داده‌های server/monitor بالا مشاهدات/خروجی‌های ارائه‌شده توسط مالک در پرونده عملیاتی هستند، نه اتصال مستقیم این سند به Production. لینک‌های GitHub برای بازبررسی. Workflow اختصاصی با synthetic services، private PostgreSQL، fixture probes و simulated state/migration کار می‌کند؛ **اجرای کامل Django destructive migration، TLS واقعی Production، همه سناریوهای خرابی و بازیابی عمومی را تضمین نمی‌کند**. فرایند آنلاین واقعی موفق شده؛ آزمون آفلاین production-like کامل با داده مصنوعی و exact migration class قبل از پنجره بعدی هنوز لازم است. آزمون host incident فقط روی runner disposable مجاز، هرگز روی Production.

### ۱۵.۳ اندازه‌گیری زمان و حد پذیرش مالک

در پایش بیرونی PowerShell ۲۹ دسامبر (UTC؛ تهران UTC+03:30)، درخواست‌های متوالی دو دامنه اغلب HTTP 200 بودند:
- 08:08:40.556، rastisi.ir → HTTP 502، زمان درخواست 1.307s.
- 08:08:41.892، thermco.ir → timeout (8.010s / HTTP 000).
- 08:08:51.939، rastisi.ir → نخستین probe بعدی 200.
- 08:08:54.797، thermco.ir → probe بعدی 200.

طبق گزارش زمانی سرور، توقف وب حدود 08:08:38.652، گوش‌دادن process جدید 08:08:40.864 (حدود 2.21s)، اولین پاسخ 200 ثبت‌شده 08:08:45.493 (حدود 6.84s از توقف). کل عملیات فعال‌سازی حدود 75s گزارش شده و با قطعی تخمینی یکسان نیست. **دسترس‌پذیری خارجی زیر ۱۰ ثانیه دقیقاً اثبات نشده**؛ نمونه‌برداری ترتیبی، فاصله درخواست و timeout اجازه محاسبه دقیق نمی‌دهند. نسخه جدید موفقیت انتشار را اثبات می‌کند ولی zero-downtime یا SLA عمومی را نه. اگر اندازه‌گیری معتبر انتشار عادی از هدف ۱۰ ثانیه بیشتر شد، ابتدا bottleneck را تحلیل کنید؛ بررسی rollout rolling/blue-green سازگار با schema، static، session و writer isolation کار مستقل است، نه قابلیت نصب‌شده فعلی.

## ۱۶. پایش مستقل و معیار پذیرش

برای انتشار بعدی، قبل approve پایش از دو terminal موازی (دو دامنه یا بیشتر) آغاز شود، هرکدام مستقل و بدون درخواست نوشتنی. این مثال PowerShell در **هر terminal جداگانه** با URL و log متفاوت اجرا شود؛ Ctrl+C پس از بازه پایدار. از خارج سرور و بدون دور زدن TLS:
~~~powershell
$url = "https://rastisi.ir/" # پنجره دوم: https://thermco.ir/
$log = Join-Path $env:TEMP ("rastisi-probe-" + [guid]::NewGuid().ToString("N") + ".csv")
"start_utc,end_utc,url,curl_exit,http_code,duration_s" | Set-Content $log
while ($true) {
    $begin = (Get-Date).ToUniversalTime().ToString("o")
    $result = curl.exe --silent --show-error --output NUL --connect-timeout 2 --max-time 3 --write-out "%{http_code},%{time_total}" $url
    $rc = $LASTEXITCODE
    $end = (Get-Date).ToUniversalTime().ToString("o")
    "$begin,$end,$url,$rc,$result" | Tee-Object -FilePath $log -Append
    Start-Sleep -Milliseconds 1000
}
~~~
در شبکه کند timeout سه‌ثانیه‌ای ممکن است حتی بدون قطعی رخ دهد؛ baseline پیش از انتشار لازم است. sampling هر ۱ ثانیه **علاوه بر مدت درخواست** است، نه ۱ ثانیه تضمینی. برای اندازه‌گیری دقیق‌تر probe مستقل cadence ثابت/ناظر بیرونی با timestamp شروع/پایان و بار کنترل‌شده. بازه اختلال از آخرین success، failures و اولین success بعدی گزارش شود، نه عدد ساختگی. مدارک عمومی سرویس و لاگ خصوصی موتور از نظر زمان correlate شوند.

کنترل بعد انتشار: public HTTPS، HTTP status و latency، login و dashboard با حساب مجاز، دامنه‌های tenant، media/public/private access، checkout و پرداخت فقط test یا بدون mutation، inbox/worker backlog، database و Redis، migration ledger، incident/backup markers و active/main. موفقیت پنل بدون این شواهد «فعال‌شده، در انتظار پذیرش» است.

## ۱۷. برنامه آزمون قبل از هر تغییر در سیستم انتشار

| آزمون | در محیط ایزوله / CI | معیار |
| --- | --- | --- |
| NONE / UI-only و چند commit از source قدیمی تا main | full candidate + switch + smoke | فقط target، داده ثابت، health و timing |
| ADDITIVE و نسخه N-1 | PostgreSQL واقعی، migration، old code روی schema جدید، inject health failure | rollback امن فقط کد، داده حفظ |
| REVIEW/DESTRUCTIVE | rehearsal کامل مستقل با migration واقعی و داده مصنوعی مشابه، owner/fence/backup/restore/activate/reopen | عدم public writes تا اجازه، تطبیق داده |
| artifact/lock tamper، wrong repo/SHA/run/attempt | CI منفی | fail-closed پیش از stage/activation |
| مشکل backup/restore یا stale source | inject evidence mismatch | approval/activation رد |
| مجوز منقضی، wrong operation یا replay، request ID با dash | signer/CLI و panel integration | عدم صدور/مصرف نامعتبر، کد صحیح با -- |
| busy lock، قطع SSH، kill در CI تمرین | پیش و پس از switch/migration | serialized، journal باقی، incident صحیح |
| V17 gate access و metadata بیش از 43 KiB، start skipped | disposable host rehearsal واقعی systemd | preflight قبل fence؛ علت محدود؛ start واقعی سنجیده شود |
| timeout کامل و ناقص close | nginx/PostgreSQL ایزوله + controller | recover-close فقط کامل، هیچ عملیات دوباره |
| خطا پس از migration و reopen دوباره | rehearsal با سند immutable و ناقص | عدم replay migration، verify و تصمیم کنترل‌شده |
| pending historical واجد شرایط و نامعتبر/تغییریافته | PostgreSQL finance | بدون تغییر رکورد، فقط fingerprint reviewed؛ حالت نامعتبر رد |
| تغییر repo/rename و source unrelated | API fixtures/integration | stable ID و trusted anchor، supersede/revocation |
| recovery point و restore واقعی | scratch مستقل | قابل بازیابی و reconciliation دقیق |
| پنل مالک و progress | مرورگر، job state و logs | مراحل واقعی، نمایش failure و elapsed time، عدم تسلیم دوباره |

این **ماتریس پذیرش پیشنهادی** است، نه ادعای اینکه همه موارد بالا هم‌اکنون پاس شده‌اند. مسئول تست با PR/run/شناسه دقیق و محیط هر مورد را ثبت کند. به‌خصوص تمرین destructive انتها‌به‌انتها با اجرای واقعی Django و داده مصنوعی متناظر باقی مانده و پیش‌نیاز انتشار ویژه بعدی است. برای UI کم‌ریسک تست اضافه نامرتبط تحمیل نشود ولی CI لازم حذف نشود.

## ۱۸. چک‌لیست نهایی قابل کپی برای هر انتشار

- [ ] repo slug و ID، active source SHA، main target SHA، تاریخچه ancestor، diff و scope.
- [ ] PR exact HEAD و merge SHA، پذیرش مالک، Policy Source اگر لازم، CI main سبز.
- [ ] tooling نسخه/bytes، no incident/in_progress/maintenance، منابع و jobهای دیگر مناسب.
- [ ] انتخاب NONE/ADDITIVE آنلاین یا نگهداری REVIEW/DESTRUCTIVE؛ plan و ریسک واقعی.
- [ ] candidate workflow/run/attempt صحیح، همه jobs لازم، artifact/manifest/lock/tree digest و source binding.
- [ ] stage موفق و release ID؛ active بدون تغییر تا approval.
- [ ] backup تازه، verify و restore scratch موفق، backup/evidence binding.
- [ ] offline: inventory/review تازه، fence واقعی، backup بعد fence، approval جدا برای migration مخرب.
- [ ] approval مستقل مالک، intent دقیق، OTP خارج گزارش، مجوز منقضی نشده.
- [ ] monitoring بیرونی مستقل آغاز شده؛ اجرای موتور فقط یک بار با run ID و log پایدار.
- [ ] نتیجه exit موفق، active و current و migrations منطبق، lock/incident/fence وضعیت مورد انتظار.
- [ ] offline: reconcile واقعی داده و مالکیت، مجوز reopen جدا، services/ACL/edge بازیابی‌شده و marker توسط controller برداشته شده.
- [ ] smoke و health متناسب، دامنه‌ها، worker و callback، اندازه اختلال و latency، مقایسه active/main.
- [ ] گزارش PROJECT_STATUS از طریق PR مستندات، پیگیری نقص‌ها و حذف شاخه‌های موقت فقط پس از پذیرش/سیاست مخزن.

### قالب پرونده انتشار (بدون اسرار یا داده مشتری)

~~~text
Date/time UTC and local:
Operator / independent reviewer / owner approval reference:
Repository slug & stable ID:
PR numbers / reviewed HEAD(s) / main merge sha:
Production SOURCE / intended TARGET / current main at end:
Tooling version + reviewed manifest digest:
Path: online NONE / ADDITIVE / offline REVIEW / DESTRUCTIVE / tooling-only
CI main / candidate run URL + attempt + conclusion / required jobs:
Artifact SHA256 / tree / manifest / lock SHA256:
Staged release ID / stage result:
Backup set ID / verify & scratch restore ref / evidence hash:
Migration level / ordered live plan / applied / rollback-safe previous:
Offline inventory hash / fence + approval + reopen references (if applicable):
Owner intent ref (NO OTP, keys, token or grant contents):
Activation run ID / phase / exit code / active.json & current verification:
Smoke & application tests / domains / media / workers / reconciliation:
External probe interval + raw evidence location (private) / observed failures:
Activation duration / service interruption range + measurement limitations:
Final active SHA / main SHA / incident / in_progress / maintenance status:
Outcome: prepared / blocked / activated / verified / rolled back / incident
Known gaps / next action / accountable owner:
~~~

## ۱۹. نگهداری سند و کارهای باقی‌مانده

این سند و مراجع فنی با هر تغییر معنی‌دار tooling، CI policy، signer، migration guard، mode backup، topology میزبان یا UX انتشار بازبینی شوند. تاریخچه قدیمی پاک نشود؛ snapshot تاریخ‌دار از وضعیت زنده جداست. PR فقط مستندات پس از CI و merge، **به خودی خود** نیازمند deploy نیست. اگر مالک هم‌ترازی دقیق SHA آخرین main را می‌خواهد، در release منتخب بعدی یا کاندید NONE جدا اعمال شود.

نواقص/فرصت‌های باقی‌مانده زمان تدوین:
1. درصد job هنگام backup/activation مرحله‌ای و log زنده واقعی نیست؛ اصلاح UI/runner با state واقعی، elapsed time، وضعیت نامعلوم و آزمون browser جدا؛ درصد مصنوعی یا کاهش کنترل امنیتی ممنوع.
2. دستور تولیدشده پنل برای شناسه dash-leading باید `--` داشته باشد و تست legacy؛ workaround فعلی عملیاتی است، اثبات رفع در کد پنل نیست.
3. اندازه‌گیری بیرونی دقیق و SLO ۱۰ ثانیه آنلاین؛ آزمون isolated destructive end-to-end با داده مصنوعی و rehearsal واقعی قبل پنجره. V17 پیشگیری از root causeهای شناخته‌شده است نه وعده عدم خرابی آینده.
4. بررسی جداگانه زمان‌بندی backup/restore، ظرفیت دیسک/swap، و هشدار HSTS با توجه به دامنه‌های موجود؛ بدون تغییر خودکار.
5. اگر interruption عادی از هدف مالک بیشتر باشد، طرح availability جدا (rolling/blue-green، هزینه منابع این میزبان، migration compatibility، static/media، health routing و rollback) با پذیرش و CI؛ چنین معماری را نصب‌شده فرض نکنید.

**نتیجه:** انتشار روزمره و تغییرات سنگین سازگار از پنل و خط لوله رسمی انجام می‌شوند؛ اجرای دستی کد یا migration روی سرور روال نیست. عملیات مخرب و بحران همچنان مسیر کنترل‌شده با شواهد و تأیید تخصصی دارند. هیچ انتشار یا بازیابی را پیش از پذیرش واقعی و ثبت صادقانه محدودیت‌ها بسته اعلام نکنید.


## پیوست پیشنهادی — مشاهده زنده عملیات (Tooling V18، تا زمان پذیرش غیرعملیاتی)

- در نسخه پیشنهادی، درصد زمانی برای صف یا اجرای نامعین وجود ندارد. وضعیت جاری، مدت صف/اجرا، زمان مشاهده مرحله و ضربان Worker جداگانه نمایش داده می‌شوند. آخرین دریافت مرورگر با زمان آخرین ثبت متفاوت است.
- رخدادهای ثابت `RASTISI_PROGRESS_V1` از مسیر allowlisted فعلی موتور دریافت می‌شوند؛ تنها کدهای ثابت مجاز در مراحل همان Job ثبت می‌شوند. رخداد گزارش مرحله است، نه شاهد اتمام یا مجوز. برای موتور قدیمی یا مرحله‌ای بدون رخداد، عنوان کلی موتور و heartbeat نمایش داده می‌شود. Follow فقط همان اجرای ثبت‌شده را ادامه می‌دهد و رخداد تکراری مرحله جدید محسوب نمی‌شود.
- لاگ زندهٔ مرحله‌ای شامل زمان مشاهده و عنوان ثابت است، نه خروجی خام موتور. گزارش نهایی موجود همچنان پاک‌سازی شده و tail خروجی به صورت محدود نگهداری می‌شود؛ خط بسیار بزرگ یا ناقص حذف می‌شود. در حالت legacy یا Windows، گزارش داخلی موتور ممکن است تنها در پایان در دسترس باشد.
- رابط GET فقط خواندنی است، در صفحه فعال تقریباً هر سه ثانیه و در تب غیرفعال با فاصله بیشتر به‌روز می‌شود؛ در قطع ارتباط، آخرین مشاهده را نگه دارید. اگر heartbeat قدیمی یا interrupted است، دستور عملیات جدید اجرا نکنید و مسیر بازیابی همین runbook را دنبال کنید.
- موفقیت فقط از وضعیت نهایی موتور و شواهد فعلی است و عدم آمادگی پشتیبان برای انتشار باید جدا بررسی شود. پیشرفت مشاهده‌ای جایگزین هیچ گیت، health verification یا معیار ۱۰ ثانیه نیست.
- نصب مستقل tooling نسخه پیشنهادی ۱۸ قبل از انتظار رخدادهای جزئی لازم است؛ فقط پس از CI، بازبینی مستقل و مجوز مالک طبق مسیر نصب مستقل ابزار در همین راهنما، نه کپی دستی فایل‌ها. مسیر آفلاین خارج از محدوده این تغییر است.


---

## مسیر انتشار یکپارچه از داخل پنل وب (بدون PowerShell / WSL / CLI)

پس از مرج کد به `main` و تنظیم یک‌باره فایل ایزوله اجراکننده `/etc/rastisi/ops-dispatch.env` (`0600`) و پرچم غیرمحرمانه `RASTISI_GITHUB_DISPATCH_ENABLED=1` (طبق `OPS_CENTER_BOOTSTRAP.md` بخش ۱۴)، انتشارهای عادی کاملاً از داخل **مرکز عملیات RastiSi** انجام می‌شوند:

1. به مسیر `/platform-admin/ops/releases/` بروید. کارت **نسخه فعال فعلی** وضعیت همگام‌سازی `main`، تعداد کامیت‌های منتشرنشده، زمان آخرین بررسی و نسخه ابزار سرور (`TOOLING_VERSION`) را نمایش می‌دهد.
2. در کارت **ساخت و آماده‌سازی بسته نسخه جدید** روی **«درخواست ساخت بسته نسخه جدید»** کلیک کنید.
   - سامانه به‌صورت خودکار و یکتا (Idempotent) گردش‌کار رسمی `.github/workflows/release-candidate.yml` را روی `main` با `from_sha` (نسخه فعال)، `sha` (آخرین `main`) و `request_id` یکتا آغاز می‌کند.
   - کارت زنده (و نوار وضعیت بالای صفحات `overview` و `releases`) وضعیت اجرا را همراه با لینک مستقیم GitHub Actions نمایش می‌دهد و در صورت Refresh یا تغییر تب از بین نمی‌رود.
3. پس از سبز شدن اجرای GitHub (یا به‌صورت خودکار با پایش زنده)، روی **«بسته سبز شد؛ بررسی و ادامه»** کلیک کنید.
   - کلیک کاربر هرگز به‌عنوان مدرک قبولی تلقی نمی‌شود؛ سرور به‌طور مستقل از GitHub API همه جاب‌ها، `candidate.json`، اثرانگشت SHA-256، شناسه مخزن و گزارش `Migration Guard` را راستی‌آزمایی می‌کند و در صورت قبولی کامل، شما را مستقیم به صفحه جزئیات کاندید هدایت می‌کند.
4. در صفحه جزئیات کاندید، مراحل Stage، تهیه پشتیبان تأییدشده و تست بازیابی ایزوله به‌صورت زنده نمایش داده می‌شوند (در حین اجرای پشتیبان فعال، وضعیت به‌جای خطای قرمز جعلی به‌صورت «در حال اجرا» نمایش داده می‌شود؛ اما تا پایان و تأیید پشتیبان، گیت انتشار همچنان fail-closed و بسته می‌ماند).
5. برای فعال‌سازی نهایی، از احراز هویت مستقل مالک (WebAuthn یا تولید کد یک‌بارمصرف در SSH با دستور `sudo rastisi-ops issue-code -- '<REQUEST_ID>'`) استفاده کنید.
6. پس از فعال‌سازی موفق:
   - در صورت نمایش هشدار طبیعی مغایرت `source_sha` پشتیبان (چون آخرین پشتیبان مربوط به نسخه قبلی است)، گام ۸ علت دقیق را به فارسی نمایش می‌دهد و می‌توانید با دکمه **«تهیه پشتیبان پس از انتشار»** یک پشتیبان پایه برای نسخه جدید ثبت کنید.

### جدول سریع خطاها و بازیابی در مسیر وب

| وضعیت مشاهده‌شده | علت واقعی | اقدام ایمن |
| --- | --- | --- |
| «توکن مجزا برای ارسال درخواست ساخت تنظیم نشده است» | نبود فایل ایزوله اجراکننده `/etc/rastisi/ops-dispatch.env` (مجوز `0600`) یا غیرفعال بودن `RASTISI_GITHUB_DISPATCH_ENABLED=1` | تنظیم پس از بررسی مجوزهای واقعی Environment و تأیید مالک طبق بخش ۱۴ Bootstrap، پیکربندی توسط root و بازراه‌اندازی کنترل‌شده وب و Worker؛ تا آن زمان Dispatch غیرفعال بماند |
| وضعیت `نامعلوم (ambiguous)` پس از ارسال درخواست | خطای شبکه/۵xx پس از POST یا وجود چند اجرای همزمان بدون شناسه یکتا | هرگز ارسال تکراری کورکورانه نکنید؛ ابتدا «بررسی و همگام‌سازی» و صفحه GitHub Actions را بررسی کنید |
| «پشتیبان‌گیری در حال اجرا است» | وجود عملیات پشتیبان فعال با ضربان زنده | صبر کنید تا پشتیبان کامل و تأیید شود؛ گیت انتشار تا پایان بسته می‌ماند |
| «سرور موقتاً در حال بازراه‌اندازی (502/503)» | بازراه‌اندازی Gunicorn حین فعال‌سازی انتشار | صفحه به‌صورت خودکار با exponential backoff مجدداً وضعیت را دریافت می‌کند |
| «نشست مدیریت منقضی شده (401/403)» | پایان نشست کاربری یا تغییر دسترسی | دوباره وارد پنل مدیریت پلتفرم شوید و صفحه عملیات را باز کنید |
---

## بخش جدید: انتشار با بسته قابل‌حمل و امضاشده (`portable_bundle`) — بدون وابستگی سرور به GitHub

در حالت `RASTISI_RELEASE_SOURCE_PROFILE=portable_bundle`، سرور Production هیچ دسترسی به `api.github.com` و هیچ PAT ندارد. بسته امضاشده Ed25519 از طریق ابزار ویندوز مالک (`C:\RastiSi\Start-RastiSi-Release.cmd`) یا فرم بارگذاری مستقیم در صفحه `/platform-admin/ops/releases/` به قرنطینه سرور منتقل می‌شود، توسط Worker به‌صورت کاملاً آفلاین در برابر لنگر اعتماد تحت مالکیت `root` (`/etc/rastisi/portable-release-trust/`) اعتبارسنجی می‌شود و سپس از همان موتور انتشار واحد (۷ گیت امنیتی، Package B Backup، Migration Guard و تأیید مستقل SSH مالک با Schema v2) عبور می‌کند.

برای راهنمای کامل ۳ دقیقه‌ای، راه‌اندازی اولیه و عیب‌یابی به [PORTABLE_RELEASE_BUNDLE_FA.md](PORTABLE_RELEASE_BUNDLE_FA.md) و برای تصمیم معماری و مدل تهدید به [PORTABLE_RELEASE_BUNDLE_ADR.md](PORTABLE_RELEASE_BUNDLE_ADR.md) مراجعه کنید.
