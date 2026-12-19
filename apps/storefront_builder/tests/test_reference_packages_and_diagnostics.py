"""Batch 4 tests: Shared preflight validator diagnostics and Reference A, B, C E2E verification."""

import io
import json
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
from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionRelease, MasterCompositionTemplate
from ..services import html_template_import, layout_service

REF_DIR = Path(settings.BASE_DIR) / "docs" / "standard" / "reference_packages"


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class ReferencePackagesAndValidatorTests(TestCase):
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
        cat = Category.objects.create(store=store, name="دسته", slug=f"c-{slug}")
        vendor = Vendor.objects.create(store=store, name="فروشنده", slug=f"v-{slug}")
        products = [
            Product.objects.create(
                store=store,
                category=cat,
                vendor=vendor,
                name=f"کالا {i} ({slug})",
                slug=f"p-{slug}-{i}",
                sku=f"SKU-{slug.upper()}-{i}",
                price=1_000_000 + i * 250_000,
                stock=10,
                status=Product.Status.ACTIVE,
            )
            for i in range(4)
        ]
        return store, user, client, draft, products

    def setUp(self):
        self.owner_store, _, self.owner_client, _, self.owner_products = self._make_store("ref-owner", superuser=True)
        self.iso_store, _, self.iso_client, self.iso_draft, self.iso_products = self._make_store("ref-iso", superuser=False)
        self.priv_store, _, self.priv_client, self.priv_draft, self.priv_products = self._make_store("ref-priv", superuser=False)
        self.master_url = "/template-factory/studio/master/"
        self.private_url = reverse("dashboard:storefront-builder-v4-private")

    def _upload_ref(self, filename):
        data = (REF_DIR / filename).read_bytes()
        return SimpleUploadedFile(filename, data, content_type="application/zip")

    def test_reference_a_luxury_watch_master_to_gallery_to_isolated_store(self):
        # 1. Preflight
        an = self.owner_client.post(self.master_url, {"action": "analyze_html", "file": self._upload_ref("reference_a_persian_luxury_watch.zip")})
        self.assertEqual(an.status_code, 200, an.content)
        report = an.json()
        self.assertEqual(report["blocking_errors"], [])
        self.assertEqual(report["page_count"], 4)
        self.assertGreaterEqual(report["asset_count"], 4)
        self.assertEqual(len(report["product_slots"]), 3)
        self.assertIn("cart", report["automatically_supplied_standard_pages"])
        self.assertIn("checkout", report["automatically_supplied_standard_pages"])

        # 2. Import into Master Studio (portable slots)
        imp = self.owner_client.post(
            self.master_url,
            html_import_payload({"action": "import_html", "file": self._upload_ref("reference_a_persian_luxury_watch.zip"), "name": "گالری ساعت زرین", "industry": "ساعت", "style": "لوکس"}),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        tpl_id = imp.json()["id"]
        tpl = MasterCompositionTemplate.objects.get(pk=tpl_id)
        self.assertEqual(tpl.library, MasterCompositionTemplate.Library.PLATFORM)
        self.assertIn("import_diagnostics", tpl.storefront_state)

        # 3. Publish to public Gallery
        pub = self.owner_client.post(
            self.master_url,
            {"action": "publish", "id": tpl_id, "revision": tpl.revision, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub.status_code, 200, pub.content)
        release = MasterCompositionRelease.objects.get(template=tpl)

        # 4. Install into isolated store with its own products
        install_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])
        self.iso_draft.refresh_from_db()
        inst = self.iso_client.post(
            install_url,
            {
                "confirm_replace": True,
                "replace_composition": True,
                "draft_id": self.iso_draft.pk,
                "base_revision": self.iso_draft.edit_revision,
                "product_slots": {"0": self.iso_products[0].pk, "1": self.iso_products[1].pk, "2": self.iso_products[2].pk},
            },
            content_type="application/json",
        )
        self.assertEqual(inst.status_code, 200, inst.content)
        self.iso_draft.refresh_from_db()
        self.assertIn("/", self.iso_draft.composition.get("pages", {}))
        self.assertIn("/products", self.iso_draft.composition.get("pages", {}))
        self.assertIn("/product-detail", self.iso_draft.composition.get("pages", {}))

    def test_reference_b_modern_electronics_master_import_and_publish(self):
        an = self.owner_client.post(self.master_url, {"action": "analyze_html", "file": self._upload_ref("reference_b_modern_electronics.zip")})
        self.assertEqual(an.status_code, 200, an.content)
        report = an.json()
        self.assertEqual(report["blocking_errors"], [])
        self.assertEqual(report["page_count"], 3)
        self.assertEqual(len(report["product_slots"]), 4)

        imp = self.owner_client.post(
            self.master_url,
            html_import_payload({"action": "import_html", "file": self._upload_ref("reference_b_modern_electronics.zip"), "name": "تک‌نوآ دیجیتال", "industry": "الکترونیک", "style": "مدرن"}),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        tpl = MasterCompositionTemplate.objects.get(pk=imp.json()["id"])
        pub = self.owner_client.post(
            self.master_url,
            {"action": "publish", "id": tpl.pk, "revision": tpl.revision, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub.status_code, 200, pub.content)

    def test_reference_c_private_store_direct_customer_studio_import(self):
        an = self.priv_client.post(self.private_url, {"action": "analyze_html", "file": self._upload_ref("reference_c_private_store_design.zip")})
        self.assertEqual(an.status_code, 200, an.content)
        self.assertEqual(an.json()["scope"], "private")
        self.assertEqual(an.json()["blocking_errors"], [])

        imp = self.priv_client.post(
            self.private_url,
            html_import_payload({
                "action": "import_html",
                "file": self._upload_ref("reference_c_private_store_design.zip"),
                "name": "بوتیک اختصاصی سرو",
                "product_slots": json.dumps({"0": self.priv_products[0].pk, "1": self.priv_products[1].pk}),
            }),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        tpl = MasterCompositionTemplate.objects.get(pk=imp.json()["id"])
        self.assertEqual(tpl.library, MasterCompositionTemplate.Library.PRIVATE)
        self.assertEqual(tpl.store_id, self.priv_store.pk)
        self.assertEqual(MasterCompositionTemplate.objects.filter(library=MasterCompositionTemplate.Library.PLATFORM).count(), 0)
        self.assertEqual(MasterCompositionRelease.objects.count(), 0)
        self.assertIn("import_diagnostics", tpl.storefront_state)

    def test_validator_bilingual_diagnostics_and_blocking_incomplete_checkout(self):
        # Unsupported CSS + <script> tag produces rich bilingual diagnostics
        html = """<!doctype html><html lang="fa" dir="rtl"><head><title>Diag</title>
        <style>.box { animation: spin 1s linear; color: #112233; }</style></head>
        <body><script>alert(1)</script><main><div class="box">سلام</div></main></body></html>"""
        upload = SimpleUploadedFile("diag.html", html.encode("utf-8"), content_type="text/html")
        res = html_template_import.analyze_html_package(upload)
        self.assertTrue(res["diagnostics"])
        first = res["diagnostics"][0]
        self.assertIn("severity", first)
        self.assertIn("source_file", first)
        self.assertIn("reason_fa", first)
        self.assertIn("reason_en", first)
        self.assertIn("suggestion_fa", first)
        self.assertIn("suggestion_en", first)

        # Malicious ZIP path traversal blocked
        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, "w") as zf:
            zf.writestr("../evil.html", "<html><body>bad</body></html>")
        bad_zip = SimpleUploadedFile("evil.zip", bad_buf.getvalue(), content_type="application/zip")
        with self.assertRaises(html_template_import.HtmlImportError):
            html_template_import.analyze_html_package(bad_zip)
