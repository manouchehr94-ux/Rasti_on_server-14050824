"""Prepare an ISOLATED local preview of the custom-domain wizard and operations center (docs/domains/WINDOWS_PREVIEW.md).

Creates, idempotently, in a throw-away SQLite database: the permission groups of the Domain Center, an owner account (a store owner AND the
platform superuser, so one login shows both sides), a platform specialist account (center only), one synthetic store with its trial domain,
and one custom domain whose ownership record is ready to be «published» with the fake-DNS controls. It then CHECKS that the store's plan
allows custom domains, so the demonstration is never blocked by an entitlement.

It refuses to run unless: ``DEBUG`` is on; the database is SQLite; and the database contains no store (other than the one every migration seeds) and no account other than the preview's own (so it can
never be pointed at a real database by mistake). It sends no SMS, makes no DNS or TLS request and touches no edge component.
Passwords are throw-away values for this local database; they are printed once so the owner can log in.
"""

import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

PREVIEW_STORE_NAME = "فروشگاه پیش‌نمایش دامنه"
PREVIEW_DOMAIN = "demo-shop.example.com"
PREVIEW_OWNER = "owner"
PREVIEW_SPECIALIST = "specialist"
PREVIEW_OWNER_PHONE = "09120000001"
MIGRATION_SEED_STORE_SLUG = "akhlaghi"       # created by migration stores.0002 in every database


class Command(BaseCommand):
    help = "Create the synthetic users, store, plan check and domain fixtures of the isolated local preview (DEBUG + SQLite only)."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="Preview-Pass-1234", help="Throw-away password of the two preview accounts (local database only).")
        parser.add_argument("--json", action="store_true", dest="as_json", help="Print the access details as JSON.")

    def handle(self, *args, **options):
        if not settings.DEBUG or connection.vendor != "sqlite":
            raise CommandError("refusing to run: the preview fixtures are for a DEBUG + SQLite development database only")
        from apps.stores.models import Store

        # Every migrated database contains the one store seeded by migration stores.0002 (empty on a new database); it is not "other data".
        foreign = Store.objects.exclude(slug__startswith="preview-").exclude(name=PREVIEW_STORE_NAME).exclude(slug=MIGRATION_SEED_STORE_SLUG)
        other_users = get_user_model().objects.exclude(username__in=(PREVIEW_OWNER, PREVIEW_SPECIALIST))
        if foreign.exists() or other_users.exists():
            raise CommandError("refusing to run: this database holds stores or accounts that are not the preview's; use an empty, isolated database (RASTISI_SQLITE_PATH)")

        from django.contrib.auth.models import Group

        import io

        call_command("setup_domain_center_roles", stdout=io.StringIO())
        User = get_user_model()
        password = options["password"]

        owner, created = User.objects.get_or_create(username=PREVIEW_OWNER, defaults={"is_staff": True, "is_superuser": True, "email": "owner@preview.invalid"})
        if created:
            owner.set_password(password)
        owner.is_staff = owner.is_superuser = True
        owner.save()
        from apps.portal.models import OwnerProfile

        OwnerProfile.objects.get_or_create(user=owner, defaults={"full_name": "مالک پیش‌نمایش", "phone": PREVIEW_OWNER_PHONE})

        specialist, created = User.objects.get_or_create(username=PREVIEW_SPECIALIST, defaults={"is_staff": True, "email": "specialist@preview.invalid"})
        if created:
            specialist.set_password(password)
            specialist.save()
        specialist.groups.add(Group.objects.get(name="domain_support_specialist"))

        from django.db import transaction

        from apps.catalog.models import StoreIndustryInstallation
        from apps.catalog.services.industry_template_service import install_industry_template
        from apps.portal.services import provisioning_service

        template = self.resolve_industry_template()
        store = Store.objects.filter(name=PREVIEW_STORE_NAME).first()
        if store is None:
            store = provisioning_service.provision_trial_store(
                owner=owner, name=PREVIEW_STORE_NAME, industry_template=template,
            )

        installation = StoreIndustryInstallation.objects.select_related("industry_template").filter(store=store).first()
        if installation is None:
            with transaction.atomic():
                install_industry_template(store, template)
            installation = StoreIndustryInstallation.objects.select_related("industry_template").filter(store=store).first()
        if installation is None or not installation.industry_template.is_offerable_for_new_installation:
            raise CommandError("the preview store does not have a valid installed industry template")

        from apps.portal.services import onboarding_publish_service
        from apps.storefront_builder import layout_preset_registry, template_gallery_policy
        from apps.storefront_builder.services import store_template_service

        if store_template_service.get_applied_template(store) is None:
            selectable = [
                p for p in layout_preset_registry.list_ready_templates()
                if template_gallery_policy.is_selectable_key(p.key)
            ]
            if not selectable:
                raise CommandError("no selectable Ready Template is available for preview onboarding")
            store_template_service.select_ready_template(store=store, actor=owner, template_key=selectable[0].key)
        if store.onboarding_completed_at is None:
            onboarding_publish_service.complete_onboarding(store=store, actor=owner)
            store.refresh_from_db()

        from apps.stores.models import StoreDomain
        from apps.stores.services import domain_verification_service as dvs

        entitlement = self.check_entitlement(store)       # BEFORE creating the demo domain: a blocked plan is reported, not half-prepared
        domain = StoreDomain.objects.filter(store=store, hostname=PREVIEW_DOMAIN).first()
        if domain is None:
            domain = dvs.request_custom_domain(store=store, hostname=PREVIEW_DOMAIN, actor=owner)
            domain = dvs.begin_dns_verification(domain=domain, actor=owner)
        primary_domain = StoreDomain.objects.filter(store=store, is_primary=True).first()
        suffix = settings.RASTISI_ADMIN_DOMAIN_SUFFIX
        port = "8000"
        admin_host = f"{store.admin_subdomain}.{suffix}"
        storefront_host = primary_domain.hostname if primary_domain is not None else f"{store.platform_code}.{suffix}"
        installed_industry = f"{installation.industry_template.slug} ({installation.industry_template.name})"
        details = {
            "password": password, "owner_username": PREVIEW_OWNER, "specialist_username": PREVIEW_SPECIALIST, "otp_code": getattr(settings, "RASTISI_DEV_OTP_CODE", "") or "(RASTISI_DEV_OTP_CODE is not set)",
            "store": store.name, "store_admin_host": admin_host, "storefront_host": storefront_host,
            "industry_template": installed_industry, "demo_domain": domain.hostname, "entitlement": entitlement,
            "urls": {
                "login": f"http://rastisi.localhost:{port}/login/",
                "platform_admin_login": f"http://platformadmins.rastisi.localhost:{port}/login/",
                "merchant_domain_page": f"http://{admin_host}:{port}/admin-portal/settings/?section=domain",
                "storefront": f"http://{storefront_host}:{port}/",
                "platform_domain_center": f"http://platformadmins.rastisi.localhost:{port}/domain-center/",
                "platform_domain_detail": f"http://platformadmins.rastisi.localhost:{port}/domain-center/{domain.pk}/",
            },
        }
        if options["as_json"]:
            self.stdout.write(json.dumps(details, ensure_ascii=False, indent=2))
        else:
            self.stdout.write("PREVIEW READY")
            for key in ("owner_username", "specialist_username", "password", "otp_code", "store", "store_admin_host", "storefront_host", "industry_template", "demo_domain", "entitlement"):
                self.stdout.write(f"  {key}: {details[key]}")
            for name, url in details["urls"].items():
                self.stdout.write(f"  {name}: {url}")

    @staticmethod
    def resolve_industry_template():
        """Ensure an offerable platform industry template is available without overwriting existing rows."""
        import io
        from apps.catalog.services.industry_template_service import is_other_industry
        from apps.portal.services import provisioning_service

        templates = list(provisioning_service.latest_offerable_industry_templates())
        template = next((t for t in templates if not is_other_industry(t)), templates[0] if templates else None)
        if template is None:
            call_command("ensure_industry_registry", apply=True, stdout=io.StringIO())
            templates = list(provisioning_service.latest_offerable_industry_templates())
            template = next((t for t in templates if not is_other_industry(t)), templates[0] if templates else None)
        if template is None:
            raise CommandError("no offerable industry template is available after ensure_industry_registry --apply")
        return template

    @staticmethod
    def check_entitlement(store) -> str:
        """The demonstration must not be blocked by the plan: custom domains must be allowed for the preview store."""
        from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
        from apps.subscriptions.services import enforcement

        try:
            enforcement.enforce_feature(store, DOMAINS_CUSTOM)
        except enforcement.FeatureNotAvailable as exc:
            raise CommandError(
                "the preview store's plan does not allow custom domains, so the wizard would refuse to add a domain. "
                "Start the preview with RASTISI_DEFAULT_PLAN_CODE=none (the launcher does this) on a fresh database."
            ) from exc
        return "custom domains allowed for the preview store"
