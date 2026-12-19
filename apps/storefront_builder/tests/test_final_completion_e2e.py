"""Final Universal Design Engine & Template Factory Completion — Work Packages A–G Acceptance Suite."""

from __future__ import annotations

from contextlib import ExitStack
import hashlib
import io
import json
from pathlib import Path
import zipfile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from PIL import Image

from apps.catalog.models import Brand, Category, Product, Vendor
from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..composition_schema import (
    CompositionError,
    evaluate_role_contract,
    validate_commercial_publication_requirements,
    validate_composition,
)
from ..models import MasterCompositionTemplate
from ..services import ai_manifest_import, authoring_contract, html_template_import, layout_service

User = get_user_model()
V4_REFERENCE_SHA256 = "df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24"


def _png_bytes(color=(30, 64, 175), size=(64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()


def _create_verified_store(name: str, slug: str, hostname: str) -> Store:
    store = Store.objects.create(
        name=name,
        slug=slug,
        admin_subdomain=slug,
        status=Store.Status.ACTIVE,
        platform_code=generate_unique_platform_code(),
    )
    StoreDomain.objects.create(
        store=store,
        hostname=hostname,
        is_primary=True,
        verification_status=StoreDomain.VerificationStatus.VERIFIED,
        verified_at=timezone.now(),
    )
    ShopSettings.provision_for(store)
    return store


def _create_catalog(store: Store, prefix: str):
    vendor = Vendor.objects.create(store=store, name=f"{prefix} Vendor", slug=f"{prefix.lower()}-vendor")
    cat = Category.objects.create(store=store, name=f"{prefix} Classic", slug=f"{prefix.lower()}-classic")
    brand = Brand.objects.create(store=store, name=f"{prefix} Aurelia", slug=f"{prefix.lower()}-aurelia")
    p1 = Product.objects.create(
        store=store,
        vendor=vendor,
        category=cat,
        brand=brand,
        name=f"{prefix} Watch Alpha",
        slug=f"{prefix.lower()}-watch-alpha",
        sku=f"{prefix.upper()}-SKU-1",
        price=12_500_000,
        discount_percent=15,
        sold_count=42,
        stock=8,
    )
    p2 = Product.objects.create(
        store=store,
        vendor=vendor,
        category=cat,
        brand=brand,
        name=f"{prefix} Watch Beta",
        slug=f"{prefix.lower()}-watch-beta",
        sku=f"{prefix.upper()}-SKU-2",
        price=21_700_000,
        sold_count=15,
        stock=4,
    )
    p3 = Product.objects.create(
        store=store,
        vendor=vendor,
        category=cat,
        brand=brand,
        name=f"{prefix} Watch Gamma",
        slug=f"{prefix.lower()}-watch-gamma",
        sku=f"{prefix.upper()}-SKU-3",
        price=9_400_000,
        sold_count=5,
        stock=12,
    )
    return cat, brand, [p1, p2, p3]


@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    ALLOWED_HOSTS=["*"],
)
class FinalCompletionWorkPackagesTests(TestCase):
    def setUp(self):
        self.store_a = _create_verified_store("ZamanNegar Test", "zaman-a", "zaman-a.rastisi.localhost")
        self.store_b = _create_verified_store("Other Store B", "other-b", "other-b.rastisi.localhost")
        self.cat_a, self.brand_a, self.products_a = _create_catalog(self.store_a, "StoreA")
        self.cat_b, self.brand_b, self.products_b = _create_catalog(self.store_b, "StoreB")

        self.owner = User.objects.create_superuser(
            username="final_owner", email="owner@rastisi.test", password="pw-owner-123"
        )
        self.admin_a = User.objects.create_user(
            username="admin_a", email="admin_a@rastisi.test", password="pw-admin-123", is_staff=True
        )
        StoreMembership.objects.create(store=self.store_a, user=self.admin_a, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        StoreMembership.objects.create(store=self.store_a, user=self.owner, role=StoreMembership.Role.ADMINISTRATOR, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())

    def _build_commercial_zip(self) -> bytes:
        index_html = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="utf-8">
  <title>فروشگاه ساعت</title>
  <link rel="stylesheet" href="assets/style.css">
</head>
<body>
  <header>
    <a class="store-logo" href="/">زمان‌نگار</a>
    <nav>
      <a href="/">خانه</a>
      <a href="/products">محصولات</a>
      <a href="/about">درباره ما</a>
    </nav>
    <div data-r4-element="mobile_nav" aria-label="منو"></div>
  </header>
  <main>
    <section class="hero">
      <h1>ساعت‌های کلکسیونی</h1>
      <img src="assets/hero.png" alt="ساعت">
    </section>
    <section class="featured-slots">
      <article data-product-slot="0">
        <h3 data-r4-element="product_title">عنوان نمونه ۱</h3>
        <span data-r4-element="product_price">۱,۰۰۰,۰۰۰</span>
      </article>
      <article data-product-slot="1">
        <h3 data-r4-element="product_title">عنوان نمونه ۲</h3>
        <span data-r4-element="product_price">۲,۰۰۰,۰۰۰</span>
      </article>
    </section>
    <section data-r4-element="catalog_grid" data-r4-source="newest" data-r4-limit="3" data-columns="3" data-empty-label="محصولی موجود نیست"></section>
    <section data-r4-element="catalog_grid" data-r4-source="discounted" data-r4-limit="2" data-columns="2"></section>
  </main>
  <footer><p>تمامی حقوق محفوظ است</p></footer>
</body>
</html>"""
        about_html = """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><title>درباره ما</title></head>
<body><main><h1>درباره فروشگاه</h1><p>داستان برند</p></main></body></html>"""
        css = """:root { --primary: #1a2433; --accent: #c59d5f; --background: #faf9f6; --surface: #ffffff; --text: #16181d; --muted: #64748b; }
.hero { display: flex; gap: 16px; padding: 24px; }
@media (max-width: 767px) { .hero { flex-direction: column; padding: 12px; } }"""
        return _make_zip({
            "index.html": index_html,
            "about.html": about_html,
            "assets/style.css": css,
            "assets/hero.png": _png_bytes(),
        })

    # ---- WP-A & WP-C: Live Commercial Data Binding, No Sample Leakage & Authored Mobile Nav ----
    def test_wp_a_and_c_live_catalog_binding_no_sample_leak_and_authored_mobile_nav(self):
        zip_bytes = self._build_commercial_zip()
        upload = SimpleUploadedFile("watch-final.zip", zip_bytes, content_type="application/zip")
        with ExitStack() as rollback:
            _, doc, _ = html_template_import.convert_html_package(
                upload, store=self.store_a, rollback=rollback
            )

        # Verify data-r4-source & data-r4-limit compiled cleanly into native R4 props
        all_nodes = [
            n for r in doc["regions"].values() for n in r.get("nodes", {}).values()
        ]
        grids = [n for n in all_nodes if n.get("type") == "catalog_grid"]
        self.assertEqual(len(grids), 2)
        sources = {g["props"].get("data_source") for g in grids}
        self.assertEqual(sources, {"newest", "discounted"})

        # Publish to Store A
        draft = layout_service.get_or_create_draft(self.store_a, user=self.admin_a)
        draft.composition = doc
        draft.save(update_fields=["composition"])
        layout_service.publish(self.store_a, user=self.admin_a)

        client = Client()
        resp = client.get("/", HTTP_HOST="zaman-a.rastisi.localhost")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        # WP-A: Distinct real Store A products rendered; zero sample leakage; zero Store B leakage
        self.assertIn("StoreA Watch Alpha", html)
        self.assertIn("StoreA Watch Beta", html)
        self.assertIn("StoreA Watch Gamma", html)
        self.assertNotIn("StoreB Watch", html)
        self.assertNotIn("data-design-sample=\"true\"", html)
        self.assertNotIn("محصول نمونه ۱", html)
        self.assertNotIn("جایگاه محصول", html)

        # WP-C: Authored mobile_nav preserves authored header links and destinations
        self.assertIn('data-mobile-nav-source="authored"', html)
        self.assertIn('href="/about"', html)
        self.assertIn("درباره ما", html)

        # WP-A: Real PDP navigation works
        pdp = client.get(f"/products/{self.products_a[0].slug}/", HTTP_HOST="zaman-a.rastisi.localhost")
        self.assertEqual(pdp.status_code, 200)
        self.assertIn("StoreA Watch Alpha", pdp.content.decode("utf-8"))

    # ---- WP-B: Mandatory Responsive Commercial Safety (Desktop / Tablet / Mobile + Ancestors) ----
    def test_wp_b_mandatory_responsive_commercial_safety_blocks_hidden_tablet_mobile_and_ancestors(self):
        def _checkout_doc(*, hide_submit_bp=None, hide_ancestor_bp=None):
            nodes = {
                "11111111-1111-4111-8111-111111111111": {
                    "type": "container",
                    "layout": {"axis": "block", "tracks": [
                        {"cell": "22222222-2222-4222-8222-222222222222", "weight": 5000},
                        {"cell": "33333333-3333-4333-8333-333333333333", "weight": 5000},
                    ]},
                    "children": [
                        "22222222-2222-4222-8222-222222222222",
                        "33333333-3333-4333-8333-333333333333",
                    ],
                },
                "22222222-2222-4222-8222-222222222222": {
                    "type": "cell",
                    "children": [
                        "44444444-4444-4444-8444-444444444441",
                        "44444444-4444-4444-8444-444444444442",
                    ],
                },
                "33333333-3333-4333-8333-333333333333": {
                    "type": "cell",
                    "children": [
                        "44444444-4444-4444-8444-444444444443",
                        "44444444-4444-4444-8444-444444444444",
                        "44444444-4444-4444-8444-444444444445",
                    ],
                },
                "44444444-4444-4444-8444-444444444441": {"type": "checkout_customer", "props": {}},
                "44444444-4444-4444-8444-444444444442": {"type": "checkout_shipping", "props": {}},
                "44444444-4444-4444-8444-444444444443": {"type": "checkout_payment", "props": {}},
                "44444444-4444-4444-8444-444444444444": {"type": "checkout_submit", "props": {}},
                "44444444-4444-4444-8444-444444444445": {"type": "checkout_summary", "props": {}},
            }
            if hide_submit_bp == "base":
                nodes["44444444-4444-4444-8444-444444444444"]["hidden"] = True
            elif hide_submit_bp in {"tablet", "mobile"}:
                nodes["44444444-4444-4444-8444-444444444444"]["overrides"] = {hide_submit_bp: {"hidden": True}}
            if hide_ancestor_bp in {"tablet", "mobile"}:
                nodes["33333333-3333-4333-8333-333333333333"]["overrides"] = {hide_ancestor_bp: {"hidden": True}}
            return {
                "schema_version": 1,
                "pages": {"/checkout": {"name": "تسویه", "header": "shared", "footer": "shared"}},
                "regions": {
                    "99999999-9999-4999-8999-999999999999": {
                        "placement": "page:/checkout:body",
                        "root": "11111111-1111-4111-8111-111111111111",
                        "nodes": nodes,
                    }
                },
            }

        # Valid across all 3 breakpoints
        valid_doc = _checkout_doc()
        validate_composition(valid_doc)
        validate_commercial_publication_requirements(valid_doc)
        self.assertTrue(evaluate_role_contract(valid_doc, "/checkout")["complete"])

        # Direct hide on Tablet or Mobile blocks publication
        for bp in ("tablet", "mobile"):
            bad = _checkout_doc(hide_submit_bp=bp)
            status = evaluate_role_contract(bad, "/checkout")
            self.assertFalse(status["complete"])
            self.assertIn("checkout_submit", status["missing_by_breakpoint"][bp])
            with self.assertRaisesRegex(CompositionError, "missing_mandatory_checkout_component"):
                validate_commercial_publication_requirements(bad)

        # Hidden ancestor on Mobile blocks publication
        bad_anc = _checkout_doc(hide_ancestor_bp="mobile")
        status_anc = evaluate_role_contract(bad_anc, "/checkout")
        self.assertFalse(status_anc["complete"])
        self.assertIn("checkout_payment", status_anc["missing_by_breakpoint"]["mobile"])
        with self.assertRaisesRegex(CompositionError, "missing_mandatory_checkout_component"):
            validate_commercial_publication_requirements(bad_anc)

        # Cart page with cart_items hidden on Mobile via ancestor blocks with hidden_mandatory_commercial_component
        cart_doc = {
            "schema_version": 1,
            "pages": {"/cart": {"name": "سبد", "header": "shared", "footer": "shared"}},
            "regions": {
                "88888888-8888-4888-8888-888888888888": {
                    "placement": "page:/cart:body",
                    "root": "11111111-1111-4111-8111-111111111111",
                    "nodes": {
                        "11111111-1111-4111-8111-111111111111": {
                            "type": "container",
                            "layout": {"axis": "block", "tracks": [{"cell": "22222222-2222-4222-8222-222222222222", "weight": 10000}]},
                            "children": ["22222222-2222-4222-8222-222222222222"],
                        },
                        "22222222-2222-4222-8222-222222222222": {
                            "type": "cell",
                            "overrides": {"mobile": {"hidden": True}},
                            "children": ["44444444-4444-4444-8444-444444444441"],
                        },
                        "44444444-4444-4444-8444-444444444441": {"type": "cart_items", "props": {}},
                    },
                }
            },
        }
        with self.assertRaisesRegex(CompositionError, "hidden_mandatory_commercial_component"):
            validate_commercial_publication_requirements(cart_doc)

    # ---- WP-B: Standard Operational Pages & Cart/Search/404 Live Services ----
    def test_wp_b_operational_pages_cart_flow_and_global_design_system(self):
        client = Client()
        # Standard operational pages respond cleanly
        for path in ("/products/", "/cart/"):
            res = client.get(path, HTTP_HOST="zaman-a.rastisi.localhost")
            self.assertEqual(res.status_code, 200, f"Expected 200 for {path}")

        # Add real Store A product to cart via live endpoint
        add_resp = client.post(
            f"/cart/add/{self.products_a[0].slug}/",
            {"quantity": 2},
            HTTP_HOST="zaman-a.rastisi.localhost",
        )
        self.assertIn(add_resp.status_code, (200, 302))
        cart_resp = client.get("/cart/", HTTP_HOST="zaman-a.rastisi.localhost")
        self.assertEqual(cart_resp.status_code, 200)
        self.assertIn("StoreA Watch Alpha", cart_resp.content.decode("utf-8"))

    # ---- WP-E: Validator Accounting & Non-Zero Failed Compilation Metrics ----
    def test_wp_e_failed_compilation_never_reports_misleading_zero_native_metrics(self):
        # Build an HTML page exceeding MAX_HTML_NODES_PER_PAGE
        many_spans = "".join(f"<span>item-{i}</span>" for i in range(html_template_import.MAX_HTML_NODES_PER_PAGE + 40))
        bad_zip = _make_zip({
            "index.html": "<!doctype html><html><body><main><h1>Home</h1></main></body></html>",
            "huge.html": f"<!doctype html><html><body><main>{many_spans}</main></body></html>",
        })
        upload = SimpleUploadedFile("over-budget.zip", bad_zip, content_type="application/zip")
        analysis = html_template_import.analyze_html_package(upload)
        self.assertEqual(analysis["acceptance_outcome"], "CORRECTION_REQUIRED")
        self.assertFalse(analysis["analysis_complete"])
        self.assertIsNone(analysis["native_nodes"])
        self.assertIsNone(analysis["native_depth"])
        self.assertIsNone(analysis["serialized_bytes"])
        self.assertTrue(any(e.get("source_file") == "huge.html" for e in analysis["blocking_errors"]))
        self.assertIn("huge.html", analysis["correction_instruction_en"])
        self.assertIn("huge.html", analysis["correction_instruction_fa"])

    # ---- WP-F: Secure Real-Domain Readiness with DEBUG=False ----
    def test_wp_f_real_domain_readiness_disabled_by_default_and_strictly_authorized(self):
        # Verify production default is strictly False
        self.assertFalse(getattr(settings, "RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED", True))

        real_host = "zaman-a.rastisi.ir"
        StoreDomain.objects.create(
            store=self.store_a,
            hostname=real_host,
            is_primary=False,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )

        client_admin = Client()
        client_admin.force_login(self.admin_a)
        client_owner = Client()
        client_owner.force_login(self.owner)
        client_anon = Client()

        # 1. DEBUG=False + real-domain gate OFF -> 404 even for superuser
        with override_settings(DEBUG=False, RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir", RASTISI_R4_COMPOSITION_ENABLED=True, RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED=False):
            self.assertEqual(
                client_owner.get("/admin-portal/storefront-builder/r4/v4/", HTTP_HOST=real_host).status_code,
                404,
            )
            self.assertEqual(
                client_owner.get("/admin-portal/storefront-builder/r4/v4/preview/", HTTP_HOST=real_host).status_code,
                404,
            )

        # 2. DEBUG=False + real-domain gate ON -> verified domain authorized staff allowed; unverified/anon/non-owner Master blocked
        with override_settings(DEBUG=False, RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir", RASTISI_R4_COMPOSITION_ENABLED=True, RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED=True):
            # Verified real domain + authorized Store A admin -> 200
            self.assertEqual(
                client_admin.get("/admin-portal/storefront-builder/r4/v4/", HTTP_HOST=real_host).status_code,
                200,
            )
            self.assertEqual(
                client_admin.get("/admin-portal/storefront-builder/r4/v4/preview/", HTTP_HOST=real_host).status_code,
                200,
            )
            # Store admin blocked from Master Studio API
            self.assertEqual(
                client_admin.get("/admin-portal/storefront-builder/r4/v4/master/", HTTP_HOST=real_host).status_code,
                404,
            )
            # Platform owner blocked from tenant-scoped Master Studio API on real domain (must use Platform Admin host)
            self.assertEqual(
                client_owner.get("/admin-portal/storefront-builder/r4/v4/master/", HTTP_HOST=real_host).status_code,
                404,
            )
            self.assertEqual(
                client_owner.get("/template-factory/studio/master/", HTTP_HOST="platformadmins.rastisi.localhost").status_code,
                200,
            )
            # Anonymous user blocked
            self.assertIn(
                client_anon.get("/admin-portal/storefront-builder/r4/v4/", HTTP_HOST=real_host).status_code,
                (302, 403, 404),
            )
            # Unverified/rogue host returns 404 even for superuser
            self.assertEqual(
                client_owner.get("/admin-portal/storefront-builder/r4/v4/", HTTP_HOST="rogue.unverified.example").status_code,
                404,
            )
            # Static V4 visual preview remains strictly DEBUG-only (404 when DEBUG=False)
            self.assertEqual(
                client_owner.get("/admin-portal/storefront-builder/r4/v4-visual-preview/", HTTP_HOST=real_host).status_code,
                404,
            )

        # 3. CSRF enforcement on R4 mutation API
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin_a)
        csrf_resp = csrf_client.post(
            "/admin-portal/storefront-builder/r4/v4/private/",
            data=json.dumps({"action": "create"}),
            content_type="application/json",
            HTTP_HOST="zaman-a.rastisi.localhost",
        )
        self.assertEqual(csrf_resp.status_code, 403)

    # ---- WP-D & WP-G: Master Studio -> Gallery -> Customer Install + Preservation & V4 Integrity ----
    def test_wp_d_and_g_master_publish_portability_and_preservation_invariants(self):
        # Verify authoritative V4 HTML reference is untouched
        v4_ref = Path(settings.BASE_DIR) / "docs" / "ui" / "RastiSi-Universal-Design-Studio-Final-V4.html"
        actual_sha = hashlib.sha256(v4_ref.read_bytes()).hexdigest()
        self.assertEqual(actual_sha, V4_REFERENCE_SHA256)

        # Verify live preservation counts
        snap = ai_manifest_import.build_capability_snapshot_v02()
        counts = snap["counts"]
        self.assertEqual(counts["registered_storefront_templates"], 69)
        self.assertEqual(counts["registered_storefront_template_versions"], 104)
        self.assertEqual(counts["registered_sections"], 40)
        self.assertEqual(counts["row_container_presets"], 9)
        self.assertEqual(counts["premium_v3_icons"], 335)
        self.assertEqual(counts["commercial_components"], 31)

        # Platform owner imports HTML/ZIP to Master Studio, publishes to Gallery, Customer installs
        owner_client = Client()
        owner_client.force_login(self.owner)
        zip_bytes = self._build_commercial_zip()
        analyze_resp = owner_client.post(
            "/template-factory/studio/master/",
            {
                "action": "analyze_html",
                "file": SimpleUploadedFile("master-watch.zip", zip_bytes, content_type="application/zip"),
            },
            HTTP_HOST="platformadmins.rastisi.localhost",
        )
        self.assertEqual(analyze_resp.status_code, 200, analyze_resp.content.decode("utf-8"))
        adata = analyze_resp.json()
        pkg_sha = adata.get("package_sha256") or (adata.get("preflight") or {}).get("package_sha256")
        self.assertTrue(pkg_sha)

        upload = SimpleUploadedFile("master-watch.zip", zip_bytes, content_type="application/zip")
        imp_resp = owner_client.post(
            "/template-factory/studio/master/",
            {
                "action": "import_html",
                "file": upload,
                "name": "Master Watch Kit",
                "analyzed_package_sha256": pkg_sha,
                "accept_warnings": "1",
            },
            HTTP_HOST="platformadmins.rastisi.localhost",
        )
        self.assertEqual(imp_resp.status_code, 200, imp_resp.content.decode("utf-8"))
        imp_data = imp_resp.json()
        tpl_meta = imp_data.get("template") or imp_data
        tpl_id = tpl_meta["id"]
        tpl_rev = tpl_meta.get("revision", 1)

        pub_resp = owner_client.post(
            "/template-factory/studio/master/",
            data=json.dumps({"action": "publish", "id": tpl_id, "revision": tpl_rev, "gallery": True, "notes": "v1 release"}),
            content_type="application/json",
            HTTP_HOST="platformadmins.rastisi.localhost",
        )
        self.assertEqual(pub_resp.status_code, 200, pub_resp.content.decode("utf-8"))

        # Verify published Master snapshot contains zero private Store A product IDs
        tpl = MasterCompositionTemplate.objects.get(pk=tpl_id)
        release = tpl.releases.order_by("-number").first()
        published_json = json.dumps(release.document)
        self.assertNotIn('"product_id"', published_json)

        # Store B admin installs published Master template into isolated Store B
        admin_b = User.objects.create_user(
            username="admin_b", email="admin_b@rastisi.test", password="pw-admin-b", is_staff=True
        )
        StoreMembership.objects.create(store=self.store_b, user=admin_b, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        client_b = Client()
        client_b.force_login(admin_b)

        # Store B admin cannot access Master Studio
        self.assertEqual(
            client_b.get("/admin-portal/storefront-builder/r4/v4/master/", HTTP_HOST="other-b.rastisi.localhost").status_code,
            404,
        )

        # Store B installs from Gallery
        draft_b = layout_service.get_or_create_draft(self.store_b)
        install_resp = client_b.post(
            f"/admin-portal/storefront-builder/r4/v4/gallery/{release.pk}/",
            data=json.dumps({"confirm_replace": True, "draft_id": draft_b.pk, "base_revision": draft_b.edit_revision}),
            content_type="application/json",
            HTTP_HOST="other-b.rastisi.localhost",
        )
        self.assertEqual(install_resp.status_code, 200, install_resp.content.decode("utf-8"))

        # Publish Store B draft and verify Store B renders ONLY Store B products
        layout_service.publish(self.store_b, user=admin_b)
        store_b_home = Client().get("/", HTTP_HOST="other-b.rastisi.localhost")
        self.assertEqual(store_b_home.status_code, 200)
        b_html = store_b_home.content.decode("utf-8")
        self.assertIn("StoreB Watch Alpha", b_html)
        self.assertNotIn("StoreA Watch", b_html)

    # ---- Objective 2: Catalogue Correctness — Empty States, All Data Sources, Limits, Filtering & Pagination ----
    def test_catalogue_empty_states_all_sources_filtering_limits_and_pagination(self):
        from django.core.paginator import Paginator
        from django.template import Context
        from django.test import RequestFactory
        from apps.catalog.models import MerchantCollection, MerchantCollectionItem
        from apps.storefront_builder.templatetags.sfb_composition import (
            _resolve_catalog_grid_products,
            composition_document_region,
        )

        # Create a collection containing only self.products_a[0]
        col = MerchantCollection.objects.create(store=self.store_a, name="Featured Watches", slug="featured-watches", is_active=True)
        MerchantCollectionItem.objects.create(collection=col, product=self.products_a[0], order=0)

        # 1. Unavailable runtime context (preflight=True or store=None) returns None (distinct from empty [])
        self.assertIsNone(_resolve_catalog_grid_products(self.store_a, {"data_source": "auto"}, preflight=True))
        self.assertIsNone(_resolve_catalog_grid_products(None, {"data_source": "auto"}, preflight=False))

        # 2. Live published auto mode preserves intentionally empty search/filter queryset/list (NEVER falls back)
        empty_live = _resolve_catalog_grid_products(
            self.store_a, {"data_source": "auto", "limit": 6}, live_products=[], mode="published", preflight=False
        )
        self.assertIsNotNone(empty_live)
        self.assertEqual(empty_live, [])

        # 3. Live published auto mode preserves paginated Page slice
        all_a = list(Product.objects.filter(store=self.store_a).order_by("pk"))
        page2 = Paginator(all_a, 2).page(2)
        paged_live = _resolve_catalog_grid_products(
            self.store_a, {"data_source": "auto", "limit": 6}, live_products=page2, mode="published", preflight=False
        )
        self.assertEqual([p.pk for p in paged_live], [p.pk for p in page2])

        # 4. Data sources: newest, bestsellers, discounted, category, brand, collection, and limit cap
        newest_2 = _resolve_catalog_grid_products(self.store_a, {"data_source": "newest", "limit": 2}, mode="published")
        self.assertEqual(len(newest_2), 2)
        bestsellers_2 = _resolve_catalog_grid_products(self.store_a, {"data_source": "bestsellers", "limit": 2}, mode="published")
        self.assertEqual(len(bestsellers_2), 2)
        discounted_a = _resolve_catalog_grid_products(self.store_a, {"data_source": "discounted", "limit": 6}, mode="published")
        self.assertTrue(len(discounted_a) >= 1 and all(p.discount_percent > 0 for p in discounted_a))
        cat_a = _resolve_catalog_grid_products(self.store_a, {"data_source": "category", "source_slug": self.cat_a.slug, "limit": 6}, mode="published")
        self.assertTrue(len(cat_a) >= 1 and all(p.category_id == self.cat_a.pk for p in cat_a))
        brand_a = _resolve_catalog_grid_products(self.store_a, {"data_source": "brand", "source_slug": self.brand_a.slug, "limit": 6}, mode="published")
        self.assertTrue(len(brand_a) >= 1 and all(p.brand_id == self.brand_a.pk for p in brand_a))
        col_a = _resolve_catalog_grid_products(self.store_a, {"data_source": "collection", "source_slug": "featured-watches", "limit": 6}, mode="published")
        self.assertEqual([p.pk for p in col_a], [self.products_a[0].pk])

        # 5. Intentionally empty category/brand/collection (missing or unknown slug) MUST return [] (never all products)
        for ds in ("category", "brand", "collection"):
            self.assertEqual(_resolve_catalog_grid_products(self.store_a, {"data_source": ds, "source_slug": ""}, mode="published"), [])
            self.assertEqual(_resolve_catalog_grid_products(self.store_a, {"data_source": ds, "source_slug": "no-such-slug"}, mode="published"), [])

        # 6. Store B has zero discounted products -> data_source="discounted" MUST return []
        Product.objects.filter(store=self.store_b).update(discount_percent=0)
        self.assertEqual(_resolve_catalog_grid_products(self.store_b, {"data_source": "discounted"}, mode="published"), [])

        # 7. Template rendering check: empty published & draft filtered grids render .sfb-empty-state with zero fallback
        def _doc_with_grid(props):
            root_id = "11111111-1111-4111-8111-111111111111"
            cell_id = "33333333-3333-4333-8333-333333333333"
            grid_id = "22222222-2222-4222-8222-222222222222"
            return {
                "schema_version": 1,
                "regions": {
                    "00000000-0000-4000-8000-000000000001": {
                        "placement": "home_start",
                        "root": root_id,
                        "nodes": {
                            root_id: {
                                "type": "container",
                                "layout": {"axis": "block", "tracks": [{"cell": cell_id, "weight": 10000}]},
                                "children": [cell_id],
                            },
                            cell_id: {"type": "cell", "children": [grid_id]},
                            grid_id: {"type": "catalog_grid", "props": props, "style": {}},
                        },
                    }
                },
            }

        req = RequestFactory().get("/products/?q=no-match-xyz", HTTP_HOST="zaman-a.rastisi.localhost")
        # 7a. Published empty search result (products=[] passed by view)
        pub_empty_search = composition_document_region(
            Context({"request": req, "products": []}),
            self.store_a,
            _doc_with_grid({"data_source": "auto", "empty_label": "هیچ محصولی پیدا نشد"}),
            "published",
            "home_start",
        )
        self.assertIn("sfb-empty-state", pub_empty_search)
        self.assertIn("هیچ محصولی پیدا نشد", pub_empty_search)
        self.assertNotIn("StoreA Watch", pub_empty_search)
        self.assertNotIn("data-design-sample", pub_empty_search)

        # 7b. Published & draft empty category/brand/collection/discounted NEVER fall back to commercial.store_products
        for mode_name in ("published", "draft"):
            for ds, slug in (("category", "missing-cat"), ("brand", "missing-brand"), ("collection", "missing-col")):
                rendered = composition_document_region(
                    Context({"request": req}),
                    self.store_a,
                    _doc_with_grid({"data_source": ds, "source_slug": slug, "empty_label": f"empty-{ds}"}),
                    mode_name,
                    "home_start",
                )
                self.assertIn("sfb-empty-state", rendered, f"{mode_name}/{ds} should render empty state")
                self.assertIn(f"empty-{ds}", rendered)
                self.assertNotIn("StoreA Watch", rendered, f"{mode_name}/{ds} leaked unrelated store products")
                self.assertNotIn("data-design-sample", rendered, f"{mode_name}/{ds} leaked sample cards")

            rendered_disc = composition_document_region(
                Context({"request": req}),
                self.store_b,
                _doc_with_grid({"data_source": "discounted", "empty_label": "no-discounts"}),
                mode_name,
                "home_start",
            )
            self.assertIn("sfb-empty-state", rendered_disc)
            self.assertNotIn("StoreB Watch", rendered_disc)
            self.assertNotIn("data-design-sample", rendered_disc)

        # 7c. Preflight mode (unavailable runtime context) shows design-sample cards cleanly
        preflight_html = composition_document_region(
            Context({"request": req, "preflight_assets": {}}),
            self.store_a,
            _doc_with_grid({"data_source": "auto"}),
            "draft",
            "home_start",
        )
        self.assertIn('data-catalog-source="design-sample"', preflight_html)
        self.assertIn('data-design-sample="true"', preflight_html)

    # ---- Objective 3: Strict Real-Domain Host Authorization & Cross-Tenant Denial ----
    def test_real_domain_host_authorization_rejects_spoofed_inactive_and_cross_tenant_hosts(self):
        from django.test import RequestFactory
        from apps.storefront_builder.master_factory import is_r4_authoring_host_allowed

        # Verify production flags remain False by default in settings
        self.assertFalse(getattr(settings, "RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED", True))

        verified_a = "shop-a.verified.example"
        unverified_a = "shop-a.pending.example"
        StoreDomain.objects.create(
            store=self.store_a,
            hostname=verified_a,
            is_primary=False,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        StoreDomain.objects.create(
            store=self.store_a,
            hostname=unverified_a,
            is_primary=False,
            verification_status=StoreDomain.VerificationStatus.PENDING,
            verification_requested_at=timezone.now(),
            verification_token="tok-pending-1",
        )

        # Create Store B active admin & Store A revoked member
        admin_b = User.objects.create_user(
            username="sec_admin_b", email="sec_b@rastisi.test", password="pw", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store_b,
            user=admin_b,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        revoked_a = User.objects.create_user(
            username="sec_revoked_a", email="sec_rev@rastisi.test", password="pw", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store_a,
            user=revoked_a,
            role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.REVOKED,
            revoked_at=timezone.now(),
        )

        rf = RequestFactory()

        def _req(host, user, store=None):
            r = rf.get("/admin-portal/storefront-builder/r4/v4/", HTTP_HOST=host)
            r.user = user
            if store is not None:
                r.store = store
            return r

        with override_settings(
            DEBUG=False,
            RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir",
            RASTISI_R4_COMPOSITION_ENABLED=True,
            RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED=True,
            ALLOWED_HOSTS=["*"],
        ):
            # 1. Arbitrary attacker hostname sharing first label with Store A admin_subdomain MUST be denied
            self.assertFalse(is_r4_authoring_host_allowed(_req("zaman-a.attacker.example", self.admin_a)))
            self.assertFalse(is_r4_authoring_host_allowed(_req("zaman-a.attacker.example", self.owner)))
            self.assertFalse(is_r4_authoring_host_allowed(_req("zaman-a.attacker.example", self.admin_a, store=self.store_a)))
            # Multi-label spoofing under platform suffix MUST be denied
            self.assertFalse(is_r4_authoring_host_allowed(_req("evil.zaman-a.rastisi.ir", self.admin_a)))
            # Unverified StoreDomain MUST be denied
            self.assertFalse(is_r4_authoring_host_allowed(_req(unverified_a, self.admin_a)))
            self.assertFalse(is_r4_authoring_host_allowed(_req(unverified_a, self.owner)))

            # 2. Exact verified StoreDomain + active Store A member -> ALLOWED
            self.assertTrue(is_r4_authoring_host_allowed(_req(verified_a, self.admin_a, store=self.store_a)))
            # Exact authorized admin hostname under configured suffix + active Store A member -> ALLOWED
            self.assertTrue(is_r4_authoring_host_allowed(_req("zaman-a.rastisi.ir", self.admin_a, store=self.store_a)))
            # Platform superuser on verified domain or exact admin hostname -> ALLOWED
            self.assertTrue(is_r4_authoring_host_allowed(_req(verified_a, self.owner)))
            self.assertTrue(is_r4_authoring_host_allowed(_req("zaman-a.rastisi.ir", self.owner)))

            # 3. Cross-tenant denial: Store B active admin MUST be denied on Store A verified domain & admin hostname
            self.assertFalse(is_r4_authoring_host_allowed(_req(verified_a, admin_b)))
            self.assertFalse(is_r4_authoring_host_allowed(_req("zaman-a.rastisi.ir", admin_b)))
            # Mismatched request.store MUST be denied even for superuser
            self.assertFalse(is_r4_authoring_host_allowed(_req(verified_a, self.owner, store=self.store_b)))
            # Revoked Store A member MUST be denied
            self.assertFalse(is_r4_authoring_host_allowed(_req(verified_a, revoked_a, store=self.store_a)))

            # 4. Inactive / suspended store MUST be denied even on verified domain & exact admin hostname
            self.store_a.status = Store.Status.SUSPENDED
            self.store_a.save(update_fields=["status"])
            self.assertFalse(is_r4_authoring_host_allowed(_req(verified_a, self.admin_a, store=self.store_a)))
            self.assertFalse(is_r4_authoring_host_allowed(_req("zaman-a.rastisi.ir", self.admin_a, store=self.store_a)))
            self.assertFalse(is_r4_authoring_host_allowed(_req(verified_a, self.owner)))
