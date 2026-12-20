"""Loopback-only RastiSi preview for the Windows incremental launcher."""

import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server


def check_dependencies():
    from pip._vendor.packaging.requirements import Requirement

    requirements = [
        Requirement(line.split("#", 1)[0].strip())
        for line in Path("requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    requirements.append(Requirement("playwright"))
    for requirement in requirements:
        if requirement.marker and not requirement.marker.evaluate():
            continue
        try:
            installed = version(requirement.name)
        except PackageNotFoundError:
            print(f"وابستگی نصب نشده است: {requirement.name}", flush=True)
            return 1
        if not requirement.specifier.contains(installed, prereleases=True):
            print(f"نسخهٔ نصب‌شده نیاز پروژه را برآورده نمی‌کند: {requirement.name}", flush=True)
            return 1
    return subprocess.call([sys.executable, "-m", "pip", "check"])


def browser_path(playwright, explicit):
    if explicit:
        if not explicit.is_file():
            raise RuntimeError("فایل اجرایی مرورگر انتخاب‌شده یافت نشد.")
        return explicit
    cached = Path(playwright.chromium.executable_path)
    if cached.is_file():
        return cached
    local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", local / "ms-playwright"))
    for candidate in sorted(cache.glob("chromium-*/chrome-win*/chrome.exe"), reverse=True):
        if candidate.is_file():
            return candidate
    for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if not os.environ.get(variable):
            continue
        for relative in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
            candidate = Path(os.environ[variable]) / relative
            if candidate.is_file():
                return candidate
    raise RuntimeError("Chromium محلی پیدا نشد. مسیر Chrome یا Edge نصب‌شده را با -Browser بدهید.")


def configure(data):
    for key in list(os.environ):
        if key.startswith(("DJANGO_", "RASTISI_", "ZIBAL_", "SMSRASTI_")) or key in {
            "DATABASE_URL", "REDIS_URL",
        }:
            os.environ.pop(key)
    os.environ.update(
        DJANGO_SETTINGS_MODULE="shop_core.settings",
        DJANGO_DEBUG="True",
        DJANGO_MEDIA_ROOT=str(data / "media"),
        DJANGO_PRIVATE_MEDIA_ROOT=str(data / "private-media"),
        RASTISI_R4_COMPOSITION_ENABLED="True",
        RASTISI_EMAIL_PROVIDER="fake",
        PAYMENTS_SIMULATION_ENABLED="True",
    )
    sys.path.insert(0, str(Path.cwd()))

    import django
    from django.conf import settings

    settings.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(data / "preview.sqlite3")}}
    settings.ALLOWED_HOSTS = ["a01-studio.rastisi.localhost", "a01-shop.localhost", "127.0.0.1"]
    django.setup()


def migrate(data, backups):
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    database = data / "preview.sqlite3"
    existing = database.is_file() and database.stat().st_size > 0
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    known = executor.loader.disk_migrations.keys()
    if executor.loader.applied_migrations.keys() - known:
        raise RuntimeError("پایگاه پیش‌نمایش با نسخهٔ تازه‌تری ساخته شده است. نسخهٔ سازگار را اجرا کنید یا ResetPreview را انتخاب کنید.")
    steps = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if not steps:
        print("پایگاه محلی آماده است. مهاجرت جدیدی وجود ندارد.", flush=True)
        return
    if existing:
        target = backups / f"before-migrate-{timestamp()}.sqlite3"
        with sqlite3.connect(database) as source, sqlite3.connect(target) as copy:
            source.backup(copy)
        print(f"نسخهٔ پشتیبان پیش از مهاجرت: {target}", flush=True)
    print(f"راه‌اندازی پایگاه محلی و اعمال {len(steps)} مهاجرت باقی‌مانده…", flush=True)
    call_command("migrate", interactive=False, verbosity=1)


def timestamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def fixture(admin_host, public_host):
    from django.contrib.auth import get_user_model
    from django.db import transaction
    from django.test import Client
    from django.utils import timezone

    from apps.core.models import ShopSettings
    from apps.storefront_builder import layout_preset_registry
    from apps.storefront_builder.services import layout_service, preset_service
    from apps.stores.models import Store, StoreDomain, StoreMembership

    with transaction.atomic():
        store, created = Store.objects.get_or_create(
            slug="a01-local-preview",
            defaults={"name": "فروشگاه آزمایشی A01", "status": Store.Status.ACTIVE, "admin_subdomain": "a01-studio"},
        )
        user, new_user = get_user_model().objects.get_or_create(
            username="a01-local-owner", defaults={"is_staff": True},
        )
        if new_user:
            user.set_unusable_password()
            user.save(update_fields=["password"])
        if created:
            ShopSettings.provision_for(store)
            StoreMembership.objects.create(
                store=store, user=user, role=StoreMembership.Role.OWNER,
                status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
            )
            StoreDomain.objects.create(
                store=store, hostname=public_host, is_primary=True,
                verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
            )
            draft = layout_service.get_or_create_draft(store, user=user)
            preset_service.apply_preset(draft, layout_preset_registry.get_layout_preset("stationery_spectrum"))
            layout_service.publish(store)
    client = Client(HTTP_HOST=admin_host)
    client.force_login(user)
    return client.cookies["sessionid"].value


class PreviewServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class PreviewRequests(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        if isinstance(code, int) and code >= 400:
            super().log_request(code, size)


def preview(args):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        executable = browser_path(playwright, args.browser)
    print(f"استفاده از مرورگر نصب‌شده: {executable}", flush=True)
    data = args.state / "data"
    backups = args.state / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    if args.reset and data.exists():
        target = backups / f"reset-{timestamp()}"
        shutil.move(data, target)
        print(f"دادهٔ جلسهٔ قبلی در {target} نگه‌داری شد.", flush=True)
    data.mkdir(parents=True, exist_ok=True)
    configure(data)
    migrate(data, backups)

    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application

    admin_host = "a01-studio.rastisi.localhost"
    public_host = "a01-shop.localhost"
    session = fixture(admin_host, public_host)
    print("راه‌اندازی Studio روی حلقهٔ محلی…", flush=True)
    with sync_playwright() as playwright:
        with make_server(
            "127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()),
            server_class=PreviewServer, handler_class=PreviewRequests,
        ) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with playwright.chromium.launch(
                    executable_path=str(executable), headless=args.smoke,
                    args=["--no-proxy-server", f"--host-resolver-rules=MAP {admin_host} 127.0.0.1, MAP {public_host} 127.0.0.1"],
                ) as browser:
                    context = browser.new_context(no_viewport=not args.smoke, viewport=None if not args.smoke else {"width": 1366, "height": 650})
                    context.add_cookies([{"name": "sessionid", "value": session, "domain": admin_host, "path": "/"}])
                    page = context.new_page()
                    page.goto(f"http://{admin_host}:{server.server_port}/admin-portal/storefront-builder/r4/")
                    page.get_by_role("button", name="ترکیب عناصر", exact=True).click()
                    create = page.locator('[data-composition-element="container"]')
                    create.click(trial=True)
                    if args.smoke:
                        create.click()
                        page.get_by_text("ذخیره شد.", exact=True).wait_for()
                        print("آزمون محلی بازشدن Studio و ذخیرهٔ کانتینر موفق بود.", flush=True)
                    else:
                        print("Studio آماده است. برای پایان این جلسه، تب Studio را ببندید.", flush=True)
                        page.wait_for_event("close", timeout=0)
            finally:
                server.shutdown()
                worker.join()


def master_studio_preview(state, *, seed_demo=False):
    """Start the isolated Master Studio preview and print fresh local credentials."""
    import secrets

    data = state / "data"
    if not (data / "preview.sqlite3").is_file():
        raise RuntimeError("The existing preview database was not found. Use the same repository and preview state.")
    configure(data)

    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password
    from django.core.management import call_command
    from django.db import transaction
    from django.utils import timezone
    from apps.stores.models import Store, StoreMembership

    settings.RASTISI_PLATFORM_ADMIN_HOSTS = frozenset({"platformadmins.rastisi.localhost"})
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, "platformadmins.rastisi.localhost", "rastisi.localhost"]
    settings.RASTISI_LOCAL_MASTER_PREVIEW = True
    backups = state / "backups"
    backups.mkdir(exist_ok=True)
    migrate(data, backups)
    store = Store.objects.get(slug="a01-local-preview", admin_subdomain="a01-studio", status=Store.Status.ACTIVE)
    if seed_demo:
        from demo_catalog import seed_demo_catalog

        print(f"A01 demo watch products added: {seed_demo_catalog()}", flush=True)
    users = get_user_model().objects
    username = "a01-preview-platform-admin"
    marker = "a01-preview-platform-admin@example.invalid"
    user = users.filter(username__iexact=username).first()

    if user is not None and (
        user.username != username or user.email != marker
        or not (user.is_active and user.is_staff and user.is_superuser and user.has_usable_password())
        or not StoreMembership.objects.filter(
            user=user, store=store, role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE,
        ).exists()
    ):
        raise RuntimeError("The local administrator name conflicts with an existing or disabled account. No account was changed.")

    # The password is intentionally generated and rotated on every local Master
    # Studio launch. Only the terminal receives the plaintext; the database
    # stores Django's password hash, and no credential file is written.
    password = secrets.token_urlsafe(32)
    validate_password(password, get_user_model()(username=username, email=marker))

    with transaction.atomic():
        if user is None:
            user = users.create_superuser(username=username, email=marker, password=password)
            StoreMembership.objects.create(
                store=store, user=user, role=StoreMembership.Role.ADMINISTRATOR,
                status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
            )
        else:
            user.set_password(password)
            user.save(update_fields=["password"])

    print("", flush=True)
    print("=" * 68, flush=True)
    print("RASTISI LOCAL MASTER STUDIO — LOGIN CREDENTIALS", flush=True)
    print(f"Username: {username}", flush=True)
    print(f"Password: {password}", flush=True)
    print("A new password is generated and displayed on every launch.", flush=True)
    print("Local preview only — never use these credentials in Production.", flush=True)
    print("Login: http://platformadmins.rastisi.localhost:8000/login/", flush=True)
    print("=" * 68, flush=True)
    call_command("runserver", "127.0.0.1:8000", use_reloader=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-dependencies", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--browser", type=Path)
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--master-studio", action="store_true")
    parser.add_argument("--seed-demo-catalog", action="store_true")
    args = parser.parse_args()
    if args.check_dependencies:
        return check_dependencies()
    if args.state is None:
        parser.error("--state is required")
    if args.master_studio and (args.reset or args.smoke):
        parser.error("--master-studio cannot be combined with --reset or --smoke")
    if args.seed_demo_catalog and not args.master_studio:
        parser.error("--seed-demo-catalog requires --master-studio")
    try:
        if args.master_studio:
            master_studio_preview(args.state, seed_demo=args.seed_demo_catalog)
        else:
            preview(args)
    except KeyboardInterrupt:
        print("جلسهٔ پیش‌نمایش پایان یافت.", flush=True)
    except Exception as error:
        print(f"پیش‌نمایش متوقف شد: {error}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
