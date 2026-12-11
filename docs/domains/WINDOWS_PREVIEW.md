# Owner preview on Windows (development server, fake DNS and HTTPS)

**Status: written from the code, never executed on Windows.** The author works on Linux. Every command is either the project's standard one or the repository's own QA tool (`tools/domain_qa/fake_infra_server.py`), and every URL and name below was read from the code. If a step does not behave as described, stop at that step and report the exact text on screen; do not work around it.

What this preview is: the merchant domain wizard and the platform operations center running on your laptop against a throw-away SQLite database, with **fake** DNS and HTTPS answers that you flip by hand. What it is not: no Nginx, no certificate, no edge agent, no real domain, no real DNS lookup, no SMS. It cannot show live HTTPS. It never touches the production database, RASTISERVICE or any customer domain.

Needs: Windows PowerShell 5.1 or 7, Git, Python 3.12 (the version CI uses; the `py` launcher), and Chrome, Edge or Firefox (they resolve every `*.localhost` name to your own machine; nothing to add to the `hosts` file).

## 1. Get exactly the candidate code

```powershell
git clone https://github.com/manouchehr94-ux/Rasti_on_server-14050824.git
cd Rasti_on_server-14050824
git fetch origin kiro/custom-domain-management-center
git checkout kiro/custom-domain-management-center
git rev-parse HEAD
```

The last command must print the candidate SHA written at the top of the PR #51 description. If it differs, stop. (Already cloned: skip the first two lines, and `git status` must be clean.)

## 2. Python environment

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

If PowerShell refuses to run `Activate.ps1`, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in the same window first (it lasts only for that window).

## 3. Settings for this window

```powershell
$env:DJANGO_DEBUG = "True"
$env:RASTISI_DEV_OTP_CODE = "123456"
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:RASTISI_EDGE_SPOOL_DIR -ErrorAction SilentlyContinue
Remove-Item Env:RASTISI_DNS_MONITOR_ENABLED -ErrorAction SilentlyContinue
```

* `DJANGO_DEBUG=True` (also the default) makes the project use SQLite in `db.sqlite3` inside the repository folder, allow `*.rastisi.localhost`, and use `rastisi.localhost` as the platform host. Removing `DATABASE_URL` guarantees SQLite: the QA tool refuses to start on anything else.
* `RASTISI_DEV_OTP_CODE=123456` is the project's development-only fixed OTP for a machine without an SMS provider. It is refused at startup if `DJANGO_DEBUG` is false.
* These variables live only in this PowerShell window. Use this one window (or repeat this section) for every command below.

## 4. Database, roles, one administrator, one demo store

```powershell
python manage.py migrate
python manage.py setup_domain_center_roles
python manage.py createsuperuser
```

`createsuperuser` asks for a username (use `owner`, the name used below), an e-mail and a password. The final domain confirmation sends its OTP to the phone stored on the user's owner profile, so give the user one:

```powershell
@'
from django.contrib.auth import get_user_model
from apps.portal.models import OwnerProfile
user = get_user_model().objects.get(username="owner")
OwnerProfile.objects.get_or_create(user=user, defaults={"full_name": "Owner", "phone": "09120000001"})
print("owner profile ready")
'@ | python manage.py shell
```

Seed the project's local QA store (DEBUG only; it generates synthetic images, so allow a minute or two). It creates the store `kianstock-qa` with the admin host `kianstock-qa.rastisi.localhost` and makes `owner` its owner:

```powershell
python manage.py seed_kianstock_qa_demo --owner-username owner
```

## 5. Start the server with fake DNS and HTTPS

```powershell
python tools\domain_qa\fake_infra_server.py runserver 127.0.0.1:8000
```

It prints `FAKE DNS/HTTPS active (state file: ...)` and then the Django start-up lines. Leave it running. In a **second** PowerShell window, in the same folder:

```powershell
.\.venv\Scripts\Activate.ps1
python tools\domain_qa\fake_infra_server.py status     # the fake internet: txt, routing, tls are all false
```

The same script flips what the "internet" answers (the running server reads the file on every check):

| Command | Effect |
|---|---|
| `python tools\domain_qa\fake_infra_server.py set txt on` | the ownership TXT record "appears" |
| `python tools\domain_qa\fake_infra_server.py set routing on` | the A record now points at RastiSi (fake target 203.0.113.10) |
| `python tools\domain_qa\fake_infra_server.py set tls on` | HTTPS is "ready" |
| `python tools\domain_qa\fake_infra_server.py reset` | everything off again |

## 6. Walk through the merchant wizard

1. Open `http://rastisi.localhost:8000/login/` and sign in as `owner`. Open the store *kianstock-qa* from the store list (this hands you over to its admin host), or go straight to `http://kianstock-qa.rastisi.localhost:8000/admin-portal/settings/?section=domain`.
2. Add the domain `shop.example.com`. Expected: the four-step wizard, the exact TXT record (name and value) with copy buttons that copy exactly what is shown, a generic DNS guide that says no provider-specific guide exists, the next automatic check time, and a "check status" button. Narrow the window to phone width: the page must not scroll sideways.
3. Press "check status": the TXT record is not found (everything is off).
4. In the second window run `set txt on`, press "check status": ownership verifies. The page then asks you to point the domain: it shows the A record (203.0.113.10, the fake target).
5. Run `set routing on`, then `set tls on`, press "check status" after each: the domain becomes ready for final confirmation.
6. Press the final confirmation. The code page opens **on the same admin host** (it must not redirect to another host). Enter `123456`. Expected: the domain becomes the store's primary address. Without the correct code nothing changes.
7. The edge is not installed here, so the page cannot show provisioning progress or real HTTPS. That is expected.

## 7. Look at the operations center (platform side)

Open `http://platformadmins.rastisi.localhost:8000/domain-center/` and sign in as `owner` (a superuser holds every center permission). You should see the counters, the filters, the domain from step 6, its detail page with the audit trail, and the actions (suspend, restore, disconnect, reconnect, the assisted-connection panel). "Start provisioning" queues an operation that nothing processes in this preview, because no agent is running.

Assisted connection: from a domain that needs action, open "Let RastiSi connect my domain for me" on the merchant page, send the request, then answer it from the center's detail page.

## 8. The cron commands (optional, read-only here)

```powershell
python manage.py process_domain_edge --dry-run
python manage.py check_domain_health --dry-run
python manage.py check_background_jobs
```

Expected: the first prints a JSON line `{"skipped": "RASTISI_EDGE_SPOOL_DIR is not configured"}` and the second `{"skipped": "RASTISI_DOMAIN_HEALTH_ENABLED is off"}`, both with exit code 0 (check with `$LASTEXITCODE`). `check_background_jobs` shows no `domain_edge_*` lines, because the edge is not configured, and may exit 1 or 2 for reasons unrelated to domains.

## 9. Stop and clean up

Press `Ctrl+C` in the server window. To start over: delete `db.sqlite3` and repeat section 4. Nothing outside the repository folder and the temp-folder state file (`%TEMP%\rastisi_fake_infra.json`) was created.

## What this preview does not prove

Live HTTPS, Nginx, certificates, the agent, real DNS, a real SMS, real providers, and anything about the production server. Those are covered by CI evidence (real Nginx, real Certbot against a local ACME server) and by the staging runbook (`STAGING_RUNBOOK.md`), which has not been executed.

Chromium tests of the same pages can run on Windows too (`pip install -r tools/qa/requirements-management-browser.txt`, `python -m playwright install chromium`, then `$env:RASTISI_DOMAIN_BROWSER = "1"` and `python manage.py test apps.dashboard.tests.test_domain_wizard_browser`); they use their own temporary database.
