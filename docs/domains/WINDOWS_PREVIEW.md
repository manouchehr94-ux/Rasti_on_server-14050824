# Owner preview on Windows: isolated, visual, fake DNS and HTTPS

**Status: written from the code, never executed on Windows.** The author works on Linux; the PowerShell scripts were written and reviewed by reading, and could not even be parsed by PowerShell in the authoring environment. The Python parts (`prepare_domain_preview`, the isolated database path, the fake DNS/HTTPS server, the pages) are covered by CI tests. If any step fails, stop and send the exact text on screen; do not work around it.

**What this is:** the merchant domain wizard and the platform Domain Center on your laptop, with a throw-away database, a synthetic store and a demo domain, where YOU flip fake DNS and fake HTTPS answers to walk the whole wizard. **What it is not:** it does not test Nginx, certificates, the edge agent, real DNS, an SMS provider or any DNS provider. Real infrastructure is tested only by the staging run (`STAGING_RUNBOOK.md`, not executed).

## Guarantees the launcher gives

* **Your working tree is never touched.** The candidate is cloned into its own folder (default `%LOCALAPPDATA%\RastiSiDomainPreview\src`). If you pass `-ExistingRepo`, it is only used to look for a Python environment (read-only) and the script refuses a preview folder that contains or lies inside it.
* **One explicit, isolated SQLite file** (`...\RastiSiDomainPreview\data\preview.sqlite3`, via `RASTISI_SQLITE_PATH`), and `DATABASE_URL` is removed from the process, so no production or other database can be reached. `prepare_domain_preview` additionally refuses a database that holds any store (besides the one every migration seeds) or any account other than its own.
* **Python environment reuse:** the active virtual environment, then `<ExistingRepo>\.venv`, then its own `...\venv`. A candidate is used only if it has Python 3.12+, Django 5.2, dnspython and Pillow; it is only READ. If none qualifies, the launcher creates its own environment inside the preview folder and installs `requirements.txt` there.
* **No Chromium, no Playwright, no browser download.** Use Chrome, Edge or Firefox; names ending in `.localhost` resolve to your own computer.
* The standard Django development server with `--noreload` (through the project's fake-infrastructure wrapper, which refuses to start unless DEBUG is on and the database is SQLite).
* No SMS (the fixed development OTP `123456` is used), no DNS lookup, no TLS connection, no edge, no spool.
* **The plan cannot block the demonstration:** the process runs with `RASTISI_DEFAULT_PLAN_CODE=none` (no automatic subscription) and `prepare_domain_preview` verifies, with the platform's own entitlement check, that custom domains are allowed for the preview store; if they are not, it stops with the reason instead of leaving a half-working demo.

## Run it

PowerShell, any folder (this creates a small separate bootstrap clone just to obtain the script; replace `<SHA>` with the commit written at the top of the PR #51 description):

```powershell
git clone --depth 1 --branch kiro/custom-domain-management-center --single-branch https://github.com/manouchehr94-ux/Rasti_on_server-14050824.git "$env:TEMP\rastisi-preview-bootstrap"
powershell -ExecutionPolicy Bypass -File "$env:TEMP\rastisi-preview-bootstrap\tools\domain_qa\Start-DomainPreview.ps1" -ExpectedSha <SHA>
```

Optional parameters: `-ExistingRepo C:\path\to\your\repo` (only to reuse its `.venv`), `-PreviewRoot D:\somewhere`, `-Port 8010`, `-Reset` (delete ONLY the preview database and rebuild), `-NoStart` (prepare, do not start). The first run downloads the code and, if needed, installs the requirements; later runs only fetch.

When ready it prints the accounts and exact addresses and starts the server (leave that window open). It prints, among others:

| What | Value |
|---|---|
| Login (portal) | `http://rastisi.localhost:8000/login/` with user `owner`, password `Preview-Pass-1234` |
| Merchant domain page | `http://<store-admin-host>.rastisi.localhost:8000/admin-portal/settings/?section=domain` (the exact host is printed) |
| Domain Center | `http://platformadmins.rastisi.localhost:8000/domain-center/` (user `owner`, or `specialist` with the same password for a center-only account) |
| Final-confirmation OTP | `123456` |
| Demo domain | `demo-shop.example.com` (ownership record already generated) |

## Review of the launcher (final acceptance round)

What was reviewed by reading the script and what a test now guards (`test_domain_preview_launcher_static`, a text check that is **not** a substitute for running it):

* **Environment reuse.** A Python environment is reused only if it imports every package the project needs with SQLite and DEBUG (Django 5.2, dnspython, Pillow, jdatetime, requests, cryptography, beautifulsoup4, openpyxl, PySocks) on Python 3.12 or newer; otherwise the launcher builds its own inside the preview folder. A reused environment is only read.
* **Isolation.** Before the preview's own values are set, every `RASTISI_*`, `DJANGO_*`, `DATABASE_*`, `PAYMENT_*`, `PG*`, `REDIS*`, `SENTRY*`, `SMS_*`, `ZIBAL*`, `ZARINPAL*` variable that your shell exports is removed **from the launcher's own process** (your shell is unchanged) and the launcher prints which were ignored. The database is one explicit SQLite file. Nothing is deleted except that file (`-Reset`) and those process variables.
* **Development-only credentials.** The password and the fixed one-time code exist only in the preview database and process, and the fixed code only works with DEBUG and the console SMS backend. They are printed so you can log in; they protect nothing.
* **Failure handling.** Every step stops with a message that names the step (clone, checkout, environment, install, migrate, fixtures, port) and nothing continues; a busy port is reported before anything is prepared (not with `-NoStart`).
* **Files are pure ASCII with LF endings**, because Windows PowerShell 5.1 reads a BOM-less UTF-8 file as ANSI and a curly quote would end a string.
* **No Chromium, no Playwright, no Node, no winget.** The only installer is pip, only inside the launcher's own virtual environment.

Still true: **the script has never been run on Windows and has never been parsed by PowerShell.** The first run is the owner's acceptance; if a step fails, send the exact output.

## Walk through it

In a **second PowerShell window** use the fake-internet controls (the path is printed by the launcher):

```powershell
$ctl = "$env:LOCALAPPDATA\RastiSiDomainPreview\src\tools\domain_qa\Set-FakeInternet.ps1"
powershell -ExecutionPolicy Bypass -File $ctl -Action status       # the active scenario: TXT missing, routing and HTTPS off at the start
```

1. Sign in at the login address as `owner`, open the store from the list (or go straight to the merchant domain page). The wizard shows `demo-shop.example.com`, the exact TXT record with copy buttons, the provider guide block (generic until a provider is chosen; try choosing «کلودفلر» and then «سرویس دیگر»), and the support-ticket text.
2. Press «بررسی وضعیت». The page is labelled as a simulation and names the active TXT scenario (at the start: «رکورد TXT وجود ندارد»); the message says «هنوز پیدا نشد» with the preview prefix. Run `-Action txt-on`, press it again: ownership is verified (and the message says it was simulated).
3. The wizard now asks for the routing record (A record for the fake target 203.0.113.10). Run `-Action routing-on`, check; run `-Action tls-on`, check: the domain is ready for the final confirmation.
4. Press the final confirmation: the code page opens on the same admin host; enter `123456`. The domain becomes the store's public address. (An unknown code changes nothing; the confirmation cannot be switched off by any setting.)
5. Open the Domain Center. At the top you see the operational panel: the edge agent is «not configured» and the cycle «never ran» because no edge exists in a preview, which is expected here. The counters, the inventory, the detail page with its actions and the assisted-connection panel work against the stored state.
6. «کمک راستیسی»: on a not-yet-connected domain request assistance as `owner`, then in the Domain Center (as `specialist` or `owner`) assign, start, send the exact records, ask a question and complete. Completion is refused without observed evidence unless a reason is written; a closed request that used an external access shows «لغو دسترسی هنوز تأیید نشده» to the customer until they confirm.
7. `-Action reset` returns the fake internet to all-off; the launcher's `-Reset` rebuilds the database.

Stop the server with `Ctrl+C`. To remove everything the preview created, delete the preview folder; nothing outside it (and `%TEMP%\rastisi_fake_infra.json`, `%TEMP%\rastisi-preview-bootstrap`) was written.

## Known limits

* Adding a domain for a store on a real plan can be refused by the plan; this preview deliberately has no subscription so that the plan cannot interfere.
* Nothing here shows provisioning progress, HTTPS or provider automation (provider automation is unavailable to customers and is not shown).
* Windows execution of the scripts is unverified (see the status line).

## Simulated DNS verification: two explicit modes (defect fix)

The first preview showed «automatic verification is not enabled in this environment» and then answered «Check status» with «the TXT record was not found or differs; DNS propagation may take some time», although no DNS lookup had happened. That contradiction is gone.

* **Production (and staging) run `real`**: ownership, routing and HTTPS checks query the actual DNS and host, and the answer is classified honestly: *not found*, *found but with another value*, or *the resolver did not answer* (never reported as a missing record).
* **The preview runs `simulated`** (`RASTISI_DNS_VERIFICATION_MODE=simulated`, set by the launcher). Nothing touches the network. The application refuses this mode unless `DJANGO_DEBUG=True` and the database is SQLite, and repeats the DEBUG check at run time, so it can never verify a real customer's domain. Every message that comes from a simulated answer starts with «[پیش‌نمایش آزمایشی؛ هیچ جستجوی DNS واقعی انجام نشد]», the domain page shows a banner, names the active scenario and states what the button does (it shows the scenario's result; there is no background check in the preview).
* **The simulated ingress address** 203.0.113.10 is a documentation address (RFC 5737). The page says it is never a real target. Outside local development and the preview, a documentation address in `RASTISI_CUSTOM_DOMAIN_A_TARGETS` or `..._AAAA_TARGETS` stops the application at start-up; the real ingress comes only from that configuration (or `RASTISI_CUSTOM_DOMAIN_CNAME_TARGET`).

The TXT scenarios (one is active at a time; change it from the second window; press «بررسی وضعیت» to see the result):

| `-Action` | Scenario | What the page then says |
|---|---|---|
| `txt-missing` (also `txt-off`) | no TXT record exists | «هنوز پیدا نشد (در DNS چیزی با این نام نیست)…» |
| `txt-wrong` | a TXT record exists with another value | «رکوردی با این نام در DNS هست، اما مقدارش … یکی نیست» |
| `txt-pending` | published, not visible yet (propagation) | «رکورد منتشر شده اما هنوز دیده نمی‌شود؛ انتشارِ DNS در جریان است» |
| `txt-unavailable` | the DNS resolver cannot be reached | «بررسیِ DNS انجام نشد چون سرویسِ DNS پاسخ نداد. این به معنیِ نبودنِ رکورد نیست» |
| `txt-on` (also `txt-correct`) | the TXT record is correct | ownership verified, with the simulation prefix |

`routing-on`, `tls-on` and `all-on` simulate the A/CNAME and HTTPS steps; `reset` returns to «TXT missing, nothing connected». The launcher scrubs any `RASTISI_DNS_VERIFICATION_MODE` your shell exports before it sets its own. Nothing in the preview writes to any DNS zone, and the guidance still tells the customer not to change MX, SPF or DKIM records.
