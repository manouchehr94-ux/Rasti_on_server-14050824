"""Batch 5 end-to-end acceptance tests: Owner, Store Admin, Security, Contract, and Hybrid Integration."""

import io
import json
import re
import zipfile
from ._r4_support import html_import_payload
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import Category, Product, Vendor
from apps.content.models import MediaAsset
from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from .. import composition_design
from ..composition_schema import CompositionError, validate_commercial_publication_requirements
from ..models import MasterCompositionRelease, MasterCompositionTemplate
from ..services import html_template_import, layout_service

REF_DIR = Path(settings.BASE_DIR) / "docs" / "standard" / "reference_packages"


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class UniversalTemplateFactoryEndToEndTests(TestCase):
    def _make_store(self, slug, *, superuser=False):
        user = get_user_model().objects.create_user(slug, is_staff=superuser, is_superuser=superuser)
        store = Store.objects.create(
            name=f"Store {slug}",
            slug=slug,
            admin_subdomain=slug,
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=store,
            user=user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        host = "platformadmins.rastisi.localhost" if superuser else f"{slug}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        client = Client(HTTP_HOST=host)
        client.force_login(user)
        draft = layout_service.get_or_create_draft(store, user=user)
        cat = Category.objects.create(store=store, name="دسته", slug=f"cat-{slug}")
        vendor = Vendor.objects.create(store=store, name="فروشنده", slug=f"ven-{slug}")
        products = [
            Product.objects.create(
                store=store,
                category=cat,
                vendor=vendor,
                name=f"کالا {i} {slug}",
                slug=f"prod-{slug}-{i}",
                sku=f"SKU-{slug.upper()}-{i}",
                price=500_000 + i * 100_000,
                stock=15,
                status=Product.Status.ACTIVE,
            )
            for i in range(3)
        ]
        return store, user, client, draft, products

    def setUp(self):
        self.owner_store, _, self.owner_client, _, _ = self._make_store("e2e-owner", superuser=True)
        self.store_a, _, self.client_a, self.draft_a, self.products_a = self._make_store("e2e-alpha", superuser=False)
        self.store_b, _, self.client_b, self.draft_b, self.products_b = self._make_store("e2e-beta", superuser=False)
        self.master_url = "/template-factory/studio/master/"
        self.private_url = reverse("dashboard:storefront-builder-v4-private")
        self.master_inst_url = "/template-factory/studio/master/instruction/"
        self.private_inst_url = reverse("dashboard:storefront-builder-v4-private-instruction")
        self.v4_url = reverse("dashboard:storefront-builder-r4-v4")
        self.publish_url = reverse("dashboard:storefront-builder-r4-publish")

    def _upload(self, filename):
        return SimpleUploadedFile(filename, (REF_DIR / filename).read_bytes(), content_type="application/zip")

    def test_hybrid_wcag_avan_accent_contrast_and_design_system_propagation(self):
        # Verify AVAN accent #ad6847 achieves >= 4.5:1 WCAG AA contrast
        fg = composition_design._accessible_contrast_fg("#ad6847")
        ratio = composition_design._contrast_ratio(
            composition_design._relative_luminance(fg),
            composition_design._relative_luminance("#ad6847"),
        )
        self.assertGreaterEqual(ratio, 4.5, f"Contrast for #ad6847 with {fg} fell below 4.5:1: {ratio:.2f}")

        # Verify Global Design System propagation CSS includes --brand-primary, --brand-accent-fg, and font
        css = composition_design.global_system_theme_css(
            {
                "design_system": {
                    "colors": {"primary": "#2B2118", "accent": "#ad6847", "background": "#FAF7F2", "surface": "#FFFFFF", "text": "#1F1812"},
                    "typography": {"body": "vazirmatn", "heading": "vazirmatn"},
                }
            },
            configurable={"content_width": "wide", "card_radius": "soft", "density": "normal"},
        )
        self.assertIn("--brand-primary:#2B2118", css)
        self.assertIn(f"--brand-accent-fg:{fg}", css)
        self.assertIn("--sfb-content-width:1380px", css)
        self.assertIn("--sfb-font:'Vazirmatn', sans-serif", css)

    def test_hybrid_mandatory_checkout_components_enforced_in_preflight(self):
        # Custom checkout page missing mandatory checkout_submit / checkout_payment must fail preflight
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("index.html", "<!doctype html><html lang='fa' dir='rtl'><head><title>Test</title></head><body><main><h1>Home</h1></main></body></html>")
            zf.writestr("checkout.html", "<!doctype html><html lang='fa' dir='rtl'><head><title>Checkout</title></head><body><main><h1>Incomplete Checkout</h1><div data-r4-element='checkout_customer'></div></main></body></html>")
        bad_checkout = SimpleUploadedFile("bad-checkout.zip", buf.getvalue(), content_type="application/zip")
        analysis = html_template_import.analyze_html_package(bad_checkout)
        self.assertEqual(analysis["status"], "not_convertible")
        self.assertTrue(analysis["blocking_errors"])

    def test_full_platform_owner_and_store_admin_workflows_end_to_end(self):
        # === PLATFORM OWNER WORKFLOW ===
        # 1. Generate instruction in Master Studio
        inst_m = self.owner_client.post(self.master_inst_url, {"template_name": "ساعت زرین", "lang": "fa"}, content_type="application/json")
        self.assertEqual(inst_m.status_code, 200)
        self.assertEqual(inst_m.json()["scope"], "platform")

        # 2. Import Reference A into Master Studio
        imp_m = self.owner_client.post(self.master_url, html_import_payload({"action": "import_html", "file": self._upload("reference_a_persian_luxury_watch.zip"), "name": "ساعت زرین E2E"}))
        self.assertEqual(imp_m.status_code, 200, imp_m.content)
        master_id = imp_m.json()["id"]
        master_rev = imp_m.json()["revision"]

        # 3. Edit and save Master draft, reload and verify persistence
        edit_m = self.owner_client.post(
            self.master_url,
            {"action": "metadata", "id": master_id, "revision": master_rev, "name": "ساعت زرین ویرایش‌شده", "industry": "ساعت", "style": "لوکس"},
            content_type="application/json",
        )
        self.assertEqual(edit_m.status_code, 200)
        reloaded_m = MasterCompositionTemplate.objects.get(pk=master_id)
        self.assertEqual(reloaded_m.name, "ساعت زرین ویرایش‌شده")

        # 4. Publish to Gallery & install into isolated Store B
        pub_m = self.owner_client.post(
            self.master_url,
            {"action": "publish", "id": master_id, "revision": reloaded_m.revision, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub_m.status_code, 200)
        release = MasterCompositionRelease.objects.get(template=reloaded_m)
        self.draft_b.refresh_from_db()
        inst_b = self.client_b.post(
            reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk]),
            {
                "confirm_replace": True,
                "replace_composition": True,
                "draft_id": self.draft_b.pk,
                "base_revision": self.draft_b.edit_revision,
                "product_slots": {"0": self.products_b[0].pk, "1": self.products_b[1].pk, "2": self.products_b[2].pk},
            },
            content_type="application/json",
        )
        self.assertEqual(inst_b.status_code, 200, inst_b.content)
        # Verify standard system route links preserved in compiled homepage
        self.draft_b.refresh_from_db()
        serialized_b = json.dumps(self.draft_b.composition, ensure_ascii=False)
        self.assertIn("/cart/", serialized_b)
        self.assertIn("/checkout/", serialized_b)

        # === STORE ADMINISTRATOR WORKFLOW ===
        # 1. Open Customer Studio and verify Master controls are absent
        studio_a = self.client_a.get(self.v4_url)
        self.assertEqual(studio_a.status_code, 200)
        m = re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', studio_a.content.decode(), re.S)
        v4_data_a = json.loads(m.group(1))
        self.assertFalse(v4_data_a["can_author_master"])
        self.assertNotIn("master", v4_data_a["urls"])

        # 2. Generate instruction in Customer Studio
        inst_a = self.client_a.post(self.private_inst_url, {"template_name": "بوتیک سرو", "lang": "fa"}, content_type="application/json")
        self.assertEqual(inst_a.status_code, 200)
        self.assertEqual(inst_a.json()["scope"], "private")

        # 3. Direct private HTML/ZIP import of Reference C
        imp_a = self.client_a.post(
            self.private_url,
            html_import_payload({
                "action": "import_html",
                "file": self._upload("reference_c_private_store_design.zip"),
                "name": "قالب اختصاصی سرو",
                "product_slots": json.dumps({"0": self.products_a[0].pk, "1": self.products_a[1].pk}),
            }),
        )
        self.assertEqual(imp_a.status_code, 200, imp_a.content)
        priv_id = imp_a.json()["id"]
        priv_tpl = MasterCompositionTemplate.objects.get(pk=priv_id)
        self.assertEqual(priv_tpl.library, MasterCompositionTemplate.Library.PRIVATE)
        self.assertEqual(priv_tpl.store_id, self.store_a.pk)
        self.assertGreaterEqual(MediaAsset.objects.filter(store=self.store_a).count(), 1)

        # 4. Edit & save private template, reload and verify persistence
        edit_a = self.client_a.post(
            self.private_url,
            {"action": "metadata", "id": priv_id, "revision": priv_tpl.revision, "name": "قالب اختصاصی سرو نهایی", "industry": "بوتیک", "style": "مینیمال"},
            content_type="application/json",
        )
        self.assertEqual(edit_a.status_code, 200)
        priv_tpl.refresh_from_db()
        self.assertEqual(priv_tpl.name, "قالب اختصاصی سرو نهایی")

        # 5. Apply to Store A draft & publish to Store A (verify no new public Gallery release created)
        self.draft_a.refresh_from_db()
        apply_a = self.client_a.post(
            self.private_url,
            {
                "action": "apply",
                "id": priv_id,
                "revision": priv_tpl.revision,
                "draft_id": self.draft_a.pk,
                "base_revision": self.draft_a.edit_revision,
                "confirm_replace": True,
            },
            content_type="application/json",
        )
        self.assertEqual(apply_a.status_code, 200, apply_a.content)
        self.draft_a.refresh_from_db()
        pub_store_a = self.client_a.post(
            self.publish_url,
            {"draft_id": self.draft_a.pk, "base_revision": self.draft_a.edit_revision},
            content_type="application/json",
        )
        self.assertEqual(pub_store_a.status_code, 200, pub_store_a.content)
        self.assertEqual(layout_service.get_or_create_layout(self.store_a).published_version.composition, priv_tpl.draft)
        # Only the 1 Master Gallery release from earlier exists — private workflow created ZERO public releases
        self.assertEqual(MasterCompositionRelease.objects.count(), 1)
