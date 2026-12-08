"""Batch 1 tests: strict Master/Customer authorization boundaries and private HTML/ZIP import."""

import io
import json
import re
import zipfile

from ._r4_support import html_import_payload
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

from ..models import MasterCompositionRelease, MasterCompositionTemplate
from ..services import layout_service

from PIL import Image


def _make_png():
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (40, 80, 140)).save(buf, format="PNG")
    return buf.getvalue()


_PNG_1X1 = _make_png()


def _sample_zip_bytes(title="فروشگاه تست"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "index.html",
            f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>{title}</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
  <header><div class="store-logo">لوگو</div><nav><a href="/products">محصولات</a></nav></header>
  <main>
    <section class="hero">
      <h1>{title}</h1>
      <img src="assets/hero.png" alt="بنر">
      <div class="product-card" data-product-slot="0">
        <div class="product-image"></div>
        <div class="product-title">محصول نمونه</div>
        <div class="product-price">100000</div>
        <button class="add-to-cart">افزودن به سبد</button>
      </div>
    </section>
  </main>
  <footer><p>تمامی حقوق محفوظ است</p></footer>
</body>
</html>""",
        )
        zf.writestr("assets/style.css", ":root { --rs-primary: #1f4b99; --rs-bg: #ffffff; } .hero { padding: 24px; }")
        zf.writestr("assets/hero.png", _PNG_1X1)
    return buf.getvalue()


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class PrivateImportAndAuthBoundaryTests(TestCase):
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
        client = Client(HTTP_HOST=f"{slug}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        client.force_login(user)
        draft = layout_service.get_or_create_draft(store, user=user)
        category = Category.objects.create(store=store, name="دسته تست", slug=f"cat-{slug}")
        vendor = Vendor.objects.create(store=store, name=f"Vendor {slug}", slug=f"vendor-{slug}")
        product = Product.objects.create(
            vendor=vendor,
            store=store,
            category=category,
            name=f"محصول {slug}",
            slug=f"prod-{slug}",
            sku=f"SKU-{slug.upper()}",
            price=250000,
            stock=10,
            status=Product.Status.ACTIVE,
        )
        return store, user, client, draft, product

    def setUp(self):
        self.platform_store, self.owner_user, self.owner_client, self.owner_draft, self.owner_product = self._make_store(
            "platform-owner", superuser=True
        )
        self.store_a, self.admin_a, self.client_a, self.draft_a, self.product_a = self._make_store(
            "store-alpha", superuser=False
        )
        self.store_b, self.admin_b, self.client_b, self.draft_b, self.product_b = self._make_store(
            "store-beta", superuser=False
        )
        self.master_url = reverse("dashboard:storefront-builder-v4-master")
        self.private_url = reverse("dashboard:storefront-builder-v4-private")
        self.v4_url = reverse("dashboard:storefront-builder-r4-v4")

    def _extract_v4_data(self, response):
        m = re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', response.content.decode(), re.S)
        self.assertIsNotNone(m)
        return json.loads(m.group(1))

    def test_store_admin_never_receives_master_urls_or_capabilities(self):
        resp = self.client_a.get(self.v4_url)
        self.assertEqual(resp.status_code, 200)
        payload = self._extract_v4_data(resp)
        self.assertFalse(payload["can_author_master"])
        self.assertEqual(payload["studio_scope"], "customer")
        self.assertNotIn("master", payload["urls"])
        self.assertIn("private", payload["urls"])
        self.assertIn("gallery_catalogue", payload["urls"])

        # Direct Master Studio API & URL access blocked with 404
        self.assertEqual(self.client_a.get(self.master_url).status_code, 404)
        self.assertEqual(
            self.client_a.post(self.master_url, {"action": "create", "name": "Hijack"}, content_type="application/json").status_code,
            404,
        )
        upload = SimpleUploadedFile("pkg.zip", _sample_zip_bytes(), content_type="application/zip")
        self.assertEqual(
            self.client_a.post(self.master_url, html_import_payload({"action": "import_html", "file": upload})).status_code,
            404,
        )

    def test_private_html_zip_import_workflow_and_isolation(self):
        # 1. Preflight analysis in Customer Studio
        upload_analyze = SimpleUploadedFile("alpha.zip", _sample_zip_bytes("بوتیک آلفا"), content_type="application/zip")
        analyze_resp = self.client_a.post(self.private_url, {"action": "analyze_html", "file": upload_analyze})
        self.assertEqual(analyze_resp.status_code, 200, analyze_resp.content)
        analysis = analyze_resp.json()
        self.assertTrue(analysis["ok"])
        self.assertEqual(analysis["scope"], "private")
        self.assertIn(analysis["status"], {"convertible", "requires_configuration"})
        self.assertEqual(analysis["blocking_errors"], [])
        self.assertEqual(len(analysis["product_slots"]), 1)

        # 2. Cross-tenant product binding must be rejected
        upload_cross = SimpleUploadedFile("alpha.zip", _sample_zip_bytes("بوتیک آلفا"), content_type="application/zip")
        cross_resp = self.client_a.post(
            self.private_url,
            html_import_payload({
                "action": "import_html",
                "file": upload_cross,
                "name": "قالب آلفا",
                "product_slots": json.dumps({"0": self.product_b.pk}),
            }),
        )
        self.assertEqual(cross_resp.status_code, 400)
        self.assertEqual(cross_resp.json()["error"], "unknown_product")

        # 3. Scope tampering (attempting to create PLATFORM or gallery_visible) must be rejected
        upload_tamper = SimpleUploadedFile("alpha.zip", _sample_zip_bytes("بوتیک آلفا"), content_type="application/zip")
        tamper_resp = self.client_a.post(
            self.private_url,
            html_import_payload({
                "action": "import_html",
                "file": upload_tamper,
                "name": "قالب دستکاری",
                "library": "platform",
            }),
        )
        self.assertEqual(tamper_resp.status_code, 403)
        self.assertEqual(tamper_resp.json()["error"], "scope_override_forbidden")

        # 4. Authorized private import with store_a's own product
        published_before = layout_service.get_or_create_layout(self.store_a).published_version
        upload_import = SimpleUploadedFile("alpha.zip", _sample_zip_bytes("بوتیک آلفا"), content_type="application/zip")
        import_resp = self.client_a.post(
            self.private_url,
            html_import_payload({
                "action": "import_html",
                "file": upload_import,
                "name": "قالب اختصاصی آلفا",
                "industry": "ساعت",
                "style": "لوکس",
                "product_slots": json.dumps({"0": self.product_a.pk}),
            }),
        )
        self.assertEqual(import_resp.status_code, 200, import_resp.content)
        result = import_resp.json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["scope"], "private")
        self.assertIn("import_diagnostics", result)

        # Verify database invariants: private library only, zero platform templates, zero gallery releases
        tpl = MasterCompositionTemplate.objects.get(pk=result["id"])
        self.assertEqual(tpl.library, MasterCompositionTemplate.Library.PRIVATE)
        self.assertEqual(tpl.store_id, self.store_a.pk)
        self.assertEqual(MasterCompositionTemplate.objects.filter(library=MasterCompositionTemplate.Library.PLATFORM).count(), 0)
        self.assertEqual(MasterCompositionRelease.objects.count(), 0)

        # Verify all imported assets belong to store_a
        assets_a = MediaAsset.objects.filter(store=self.store_a)
        self.assertGreaterEqual(assets_a.count(), 1)
        self.assertEqual(MediaAsset.objects.filter(store=self.store_b).count(), 0)

        # Verify published storefront was NOT overwritten
        self.assertEqual(layout_service.get_or_create_layout(self.store_a).published_version, published_before)

        # 5. Reopen in Private Studio, preview, and verify cross-tenant isolation
        open_resp = self.client_a.get(f"{self.v4_url}?private={tpl.pk}")
        self.assertEqual(open_resp.status_code, 200)
        open_data = self._extract_v4_data(open_resp)
        self.assertEqual(open_data["studio_scope"], "private")
        self.assertTrue(open_data["private_editor"])
        self.assertNotIn("master", open_data["urls"])

        # Store B cannot open, preview, or mutate Store A's private template
        self.assertEqual(self.client_b.get(f"{self.v4_url}?private={tpl.pk}").status_code, 404)
        self.assertEqual(self.client_b.get(f"{self.private_url}?preview={tpl.pk}").status_code, 404)
        self.assertEqual(
            self.client_b.post(
                self.private_url,
                {"action": "archive", "id": tpl.pk, "revision": tpl.revision},
                content_type="application/json",
            ).status_code,
            404,
        )

        # 6. Store A cannot publish private template to public Gallery
        pub_attempt = self.client_a.post(
            self.private_url,
            {"action": "publish", "id": tpl.pk, "revision": tpl.revision, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub_attempt.status_code, 404)

        # 7. Store A can safely apply private template to its own draft with explicit confirmation & publish to its own store
        self.draft_a.refresh_from_db()
        apply_resp = self.client_a.post(
            self.private_url,
            {
                "action": "apply",
                "id": tpl.pk,
                "revision": tpl.revision,
                "draft_id": self.draft_a.pk,
                "base_revision": self.draft_a.edit_revision,
                "confirm_replace": True,
            },
            content_type="application/json",
        )
        self.assertEqual(apply_resp.status_code, 200, apply_resp.content)
        self.draft_a.refresh_from_db()
        self.assertEqual(self.draft_a.composition, tpl.draft)
        self.assertEqual(MasterCompositionRelease.objects.count(), 0)
