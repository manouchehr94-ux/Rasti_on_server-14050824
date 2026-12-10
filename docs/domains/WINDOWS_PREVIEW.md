# Owner preview on Windows (development server only)

Nothing new to install: the project's usual Python environment. The edge agent, Nginx and certificates are **not** part of this preview, so the preview shows what the merchant and the operator see, not live HTTPS. Not executed on Windows by the author (the work was done on Linux): every command below is the project's standard one.

```powershell
cd <repository folder>
$env:DJANGO_DEBUG = "True"
python manage.py migrate
python manage.py setup_domain_center_roles
python manage.py runserver
```

## What to look at

1. **Merchant panel, customer wizard.** Sign in to a shop's panel on its development admin host (the host the project already uses for the panel), open *Settings > Domain*, add a domain such as `shop.example.com`. You see the four steps, the exact TXT record with copy buttons (each copies exactly the value shown), the generic guide (with the note that no provider-specific guide exists), the last/next automatic check, the "check status" button and, for a verified domain, the A/CNAME record. Resize the window to phone width: the page must not scroll sideways. Without `RASTISI_DNS_MONITOR_ENABLED` the page says automatic checking is off in this environment.
2. **Final confirmation stays on the panel.** Make a domain ready (verified, connected, HTTPS ready) from the Django shell or the center, press "final confirmation": the code page opens on the same host. In development the SMS provider is not configured; use the project's existing development OTP setting.
3. **Operations center.** Open `http://platformadmins.rastisi.localhost:8000/domain-center/` as the platform owner (a superuser holds every center permission). The 13 counters, the filters, a domain's detail page and its actions (suspend, restore, disconnect, reconnect, assisted-connection panel) work against stored state; "start provisioning" queues an operation that nothing processes unless an agent runs.
4. **Assisted connection.** From a domain that needs action, open the "Let RastiSi connect my domain for me" section, send the request, then answer it from the center's detail page.
5. `python manage.py reconcile_custom_domains` prints the read-only classification of existing domains.

Chromium tests (`RASTISI_DOMAIN_BROWSER=1`, Playwright) can be run on Windows too: `pip install -r tools/qa/requirements-management-browser.txt`, `python -m playwright install chromium`, `python manage.py test apps.dashboard.tests.test_domain_wizard_browser`.
