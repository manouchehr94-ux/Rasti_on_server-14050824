"""End-to-end tests for Master Studio HTML/ZIP import, editing, publication,
Gallery installation, tenant media copy, product remapping, and Customer publish."""

from ._r4_support import html_import_payload
from io import BytesIO
import json
from uuid import uuid4
import zipfile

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

from ..models import MasterCompositionTemplate
from ..services import layout_service
from .test_html_template_import import make_valid_png_bytes


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class HtmlMasterFactoryEndToEndTests(TestCase):
    def make_store_with_product(self, name, product_name, price, *, platform=False):
        user = get_user_model().objects.create_user(name, is_staff=platform, is_superuser=platform)
        store = Store.objects.create(
            name=name, slug=name, admin_subdomain=name, status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=store, user=user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        from apps.stores.internal_store import get_or_create_platform_master_store
        product_store = get_or_create_platform_master_store() if platform else store
        vendor = Vendor.objects.create(store=product_store, name=f"فروشنده {name}", slug=f"vendor-{name}")
        category = Category.objects.create(store=product_store, name=f"دسته {name}", slug=f"cat-{name}", is_active=True)
        product = Product.objects.create(
            vendor=vendor,
            store=product_store,
            category=category,
            name=product_name,
            slug=f"prod-{name}",
            sku=f"SKU-{name.upper()}",
            price=price,
            stock=12,
            status=Product.Status.ACTIVE,
        )
        host = "platformadmins.rastisi.localhost" if platform else f"{name}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        client = Client(HTTP_HOST=host)
        client.force_login(user)
        return store, user, client, product, layout_service.get_or_create_draft(store, user=user)

    def setUp(self):
        self.master_store, self.admin_user, self.admin, self.master_product, _ = self.make_store_with_product(
            "html-master", "کالای نمونه مستر", 250000, platform=True,
        )
        self.dest_store, self.dest_user, self.dest_owner, self.dest_product, self.dest_draft = self.make_store_with_product(
            "html-customer", "کالای واقعی مشتری", 490000, platform=False,
        )
        self.master_url = "/template-factory/studio/master/"
        self.private_url = reverse("dashboard:storefront-builder-v4-private")
        self.gallery_catalogue_url = reverse("dashboard:storefront-builder-v4-gallery-catalogue")

    def _build_commercial_zip(self):
        buf = BytesIO()
        png = make_valid_png_bytes(width=8, height=8, rgb=(90, 40, 200))
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("site/styles.css", ":root{--brand:#6d28d9;} .hero{display:flex;gap:16px;padding:24px;}")
            zf.writestr("site/assets/banner.png", png)
            zf.writestr(
                "site/index.html",
                '<!doctype html><html lang="fa" dir="rtl"><head><title>قالب فروشگاهی HTML</title>'
                '<link rel="stylesheet" href="styles.css"></head><body>'
                '<header><a class="store-logo" href="/">برند تست</a>'
                '<nav><a href="index.html">خانه</a><a href="about.html">درباره ما</a></nav>'
                '<input type="search" placeholder="جستجو...">'
                '<div class="store-account">حساب</div><div class="store-cart">سبد</div></header>'
                '<main><section class="hero"><img src="assets/banner.png" alt="بنر اصلی">'
                '<h1>تیتر اولیه قابل ویرایش</h1></section>'
                '<article class="product-card" data-product-slot="0">'
                '<div data-r4-element="product_title"></div>'
                '<div data-r4-element="product_price"></div>'
                '<button data-r4-element="add_to_cart">خرید</button>'
                '<button data-r4-element="wishlist">علاقه</button>'
                '</article></main><footer><p>پاورقی مشترک</p></footer></body></html>',
            )
            zf.writestr(
                "site/about.html",
                '<!doctype html><html lang="fa" dir="rtl"><head><title>درباره ما</title></head>'
                '<body><main><p>معرفی فروشگاه</p></main></body></html>',
            )
        return SimpleUploadedFile("storefront.zip", buf.getvalue(), content_type="application/zip")

    def test_permissions_csrf_and_private_rejection(self):
        # Non-superuser cannot access Master multipart import
        resp = self.dest_owner.post(self.master_url, {"action": "analyze_html", "file": self._build_commercial_zip()})
        self.assertEqual(resp.status_code, 404)

        # Private library accepts HTML multipart import strictly into PRIVATE scope (never PLATFORM/Gallery)
        resp_priv = self.dest_owner.post(self.private_url, html_import_payload({"action": "import_html", "file": self._build_commercial_zip()}))
        self.assertEqual(resp_priv.status_code, 200, resp_priv.content)
        priv_tpl = MasterCompositionTemplate.objects.get(pk=resp_priv.json()["id"])
        self.assertEqual(priv_tpl.library, MasterCompositionTemplate.Library.PRIVATE)
        self.assertEqual(priv_tpl.store_id, self.dest_store.pk)
        self.assertEqual(MasterCompositionTemplate.objects.filter(library=MasterCompositionTemplate.Library.PLATFORM).count(), 0)
        # Attempting to tamper scope to platform on private endpoint is forbidden
        resp_tamper = self.dest_owner.post(
            self.private_url,
            html_import_payload({"action": "import_html", "file": self._build_commercial_zip(), "library": "platform"}),
        )
        self.assertEqual(resp_tamper.status_code, 403)

        # CSRF enforcement with enforce_csrf_checks=True
        csrf_client = Client(enforce_csrf_checks=True, HTTP_HOST="platformadmins.rastisi.localhost")
        csrf_client.force_login(self.admin_user)
        resp_csrf = csrf_client.post(self.master_url, {"action": "analyze_html", "file": self._build_commercial_zip()})
        self.assertEqual(resp_csrf.status_code, 403)

    def test_preflight_analyze_does_not_persist_templates_or_media(self):
        before_templates = MasterCompositionTemplate.objects.count()
        before_assets = MediaAsset.objects.count()
        resp = self.admin.post(self.master_url, {"action": "analyze_html", "file": self._build_commercial_zip()})
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual([p["slug"] for p in data["pages"]], ["/", "/about"])
        self.assertIn("site/assets/banner.png", data["assets"])
        self.assertEqual(len(data["product_slots"]), 1)
        self.assertEqual(data["product_slots"][0]["slot"], 0)
        self.assertEqual(MasterCompositionTemplate.objects.count(), before_templates)
        self.assertEqual(MediaAsset.objects.count(), before_assets)

    def test_cross_tenant_product_slot_rolls_back_media_atomically(self):
        before_templates = MasterCompositionTemplate.objects.count()
        before_assets = MediaAsset.objects.count()
        # Attempt to bind slot 0 to dest_store's product (foreign tenant!)
        resp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_commercial_zip(),
                "name": "قالب نامعتبر",
                "product_slots": json.dumps({"0": self.dest_product.pk}),
            }),
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(MasterCompositionTemplate.objects.count(), before_templates)
        self.assertEqual(MediaAsset.objects.count(), before_assets)

    def test_full_end_to_end_html_import_edit_publish_gallery_install_and_customer_publish(self):
        # 1. Import HTML/ZIP into Master Draft with valid authoring-store product slot
        resp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_commercial_zip(),
                "name": "قالب کامل فروشگاهی",
                "industry": "مد و پوشاک",
                "style": "مدرن",
                "product_slots": json.dumps({"0": self.master_product.pk}),
            }),
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        created = resp.json()
        self.assertTrue(created["ok"])
        template_id = created["id"]
        self.assertEqual(created["name"], "قالب کامل فروشگاهی")
        self.assertIn("import_diagnostics", created)
        self.assertEqual(created["import_diagnostics"]["imported_assets"], 1)

        # 2. Verify persisted diagnostics survive reopen (GET catalogue)
        catalogue = self.admin.get(self.master_url).json()
        entry = next(item for item in catalogue["templates"] if item["id"] == template_id)
        self.assertEqual(entry["import_diagnostics"]["source"], "html")

        # 3. Edit an imported native heading node in Master Studio + Undo/Redo
        template = MasterCompositionTemplate.objects.get(pk=template_id)
        target_region_id, target_node_id = None, None
        for r_id, region in template.draft["regions"].items():
            for n_id, node in region["nodes"].items():
                if node["type"] == "heading":
                    target_region_id, target_node_id = r_id, n_id
                    break
        self.assertIsNotNone(target_node_id)

        edit_resp = self.admin.post(
            self.master_url,
            {
                "action": "edit",
                "id": template_id,
                "revision": created["revision"],
                "mutation": {
                    "type": "composition.update",
                    "region_id": target_region_id,
                    "node_id": target_node_id,
                    "props": {"text": "تیتر ویرایش‌شده در مستر", "level": "h1"},
                },
            },
            content_type="application/json",
        )
        self.assertEqual(edit_resp.status_code, 200, edit_resp.content)
        rev1 = edit_resp.json()["revision"]

        undo_resp = self.admin.post(
            self.master_url,
            {"action": "undo", "id": template_id, "revision": rev1},
            content_type="application/json",
        )
        self.assertEqual(undo_resp.status_code, 200, undo_resp.content)
        rev2 = undo_resp.json()["revision"]

        redo_resp = self.admin.post(
            self.master_url,
            {"action": "redo", "id": template_id, "revision": rev2},
            content_type="application/json",
        )
        self.assertEqual(redo_resp.status_code, 200, redo_resp.content)
        rev3 = redo_resp.json()["revision"]

        # 4. Native R4 Preview in Master Studio
        preview_resp = self.admin.get(self.master_url, {"preview": template_id})
        self.assertEqual(preview_resp.status_code, 200)
        self.assertContains(preview_resp, "تیتر ویرایش‌شده در مستر")

        # 5. Publish Master Release to Gallery
        pub_resp = self.admin.post(
            self.master_url,
            {"action": "publish", "id": template_id, "revision": rev3, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub_resp.status_code, 200, pub_resp.content)
        release = template.releases.get()
        gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])

        # 6. Isolated Customer Store sees release in Gallery & previews it
        gal_list = self.dest_owner.get(self.gallery_catalogue_url).json()["templates"]
        self.assertTrue(any(item.get("thumbnail_url") == gallery_url + "?thumbnail=1" for item in gal_list))
        gal_preview = self.dest_owner.get(gallery_url)
        self.assertEqual(gal_preview.status_code, 200)

        # 7. Install into isolated Customer Store with destination product remapping
        self.dest_draft.refresh_from_db()
        install_resp = self.dest_owner.post(
            gallery_url,
            {
                "draft_id": self.dest_draft.pk,
                "base_revision": self.dest_draft.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "product_ids": [self.dest_product.pk],
            },
            content_type="application/json",
        )
        self.assertEqual(install_resp.status_code, 200, install_resp.content)

        # Verify physical MediaAsset copied to dest_store & product remapped to dest_product
        self.dest_draft.refresh_from_db()
        dest_asset_ids = {
            n["props"]["asset_id"]
            for r in self.dest_draft.composition["regions"].values()
            for n in r["nodes"].values()
            if n["type"] == "image"
        }
        self.assertEqual(len(dest_asset_ids), 1)
        dest_asset = MediaAsset.objects.get(pk=next(iter(dest_asset_ids)))
        self.assertEqual(dest_asset.store_id, self.dest_store.pk)

        dest_product_ids = {
            n["product_id"]
            for r in self.dest_draft.composition["regions"].values()
            for n in r["nodes"].values()
            if "product_id" in n
        }
        self.assertEqual(dest_product_ids, {self.dest_product.pk})

        # 8. Edit imported node in Customer Studio via native R4 mutation API
        cust_region_id, cust_heading_id = None, None
        for r_id, region in self.dest_draft.composition["regions"].items():
            for n_id, node in region["nodes"].items():
                if node["type"] == "heading":
                    cust_region_id, cust_heading_id = r_id, n_id
                    break
        mutate_url = reverse("dashboard:storefront-builder-r4-mutation")
        mut_resp = self.dest_owner.post(
            mutate_url,
            {
                "base_revision": self.dest_draft.edit_revision,
                "mutation": {
                    "type": "composition.update",
                    "draft_id": self.dest_draft.pk,
                    "operation_id": str(uuid4()),
                    "region_id": cust_region_id,
                    "node_id": cust_heading_id,
                    "props": {"text": "تیتر نهایی فروشگاه مشتری", "level": "h1"},
                },
            },
            content_type="application/json",
        )
        self.assertEqual(mut_resp.status_code, 200, mut_resp.content)

        # 9. Publish Customer Storefront & verify live public rendering
        self.dest_draft.refresh_from_db()
        cust_pub_url = reverse("dashboard:storefront-builder-r4-publish")
        cust_pub_resp = self.dest_owner.post(
            cust_pub_url,
            {"draft_id": self.dest_draft.pk, "base_revision": self.dest_draft.edit_revision},
            content_type="application/json",
        )
        self.assertEqual(cust_pub_resp.status_code, 200, cust_pub_resp.content)
        published = layout_service.get_or_create_layout(self.dest_store).published_version
        self.assertIn("تیتر نهایی فروشگاه مشتری", str(published.composition))

    def test_unresolved_product_slot_import_publish_and_empty_store_install(self):
        # 1. Analyze commercial ZIP and verify native preflight telemetry
        analyze_resp = self.admin.post(
            self.master_url,
            {"action": "analyze_html", "file": self._build_commercial_zip()},
        )
        self.assertEqual(analyze_resp.status_code, 200, analyze_resp.content)
        analysis = analyze_resp.json()
        self.assertEqual(analysis["status"], "requires_configuration")
        self.assertEqual(analysis["blocking_errors"], [])
        self.assertGreater(analysis["native_nodes"], 0)
        self.assertGreater(analysis["native_depth"], 0)
        self.assertGreater(analysis["serialized_bytes"], 0)

        # 2. Invalid product_slots returns Persian message_fa & remediation_fa
        bad_resp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_commercial_zip(),
                "name": "قالب تست خطا",
                "industry": "مد",
                "style": "مینیمال",
                "product_slots": "not-json",
            }),
        )
        self.assertEqual(bad_resp.status_code, 400)
        bad_data = bad_resp.json()
        self.assertEqual(bad_data["error"], "invalid_product_slots")
        self.assertTrue(bad_data.get("message_fa"))
        self.assertTrue(bad_data.get("remediation_fa"))

        # 3. Import commercial ZIP WITHOUT resolving product_slots (empty authoring catalogue)
        imp_resp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_commercial_zip(),
                "name": "قالب جایگاه قابل حمل",
                "industry": "پوشاک",
                "style": "مینیمال",
                "product_slots": "{}",
            }),
        )
        self.assertEqual(imp_resp.status_code, 200, imp_resp.content)
        created = imp_resp.json()
        template_id = created["id"]
        template = MasterCompositionTemplate.objects.get(pk=template_id)
        slot_nodes = [
            n
            for r in template.draft["regions"].values()
            for n in r["nodes"].values()
            if "product_slot" in n
        ]
        self.assertGreaterEqual(len(slot_nodes), 1)
        self.assertTrue(all("product_id" not in n for n in slot_nodes))

        # 4. Preview renders safe unresolved placeholder without fake prices
        preview_resp = self.admin.get(self.master_url, {"preview": template_id})
        self.assertEqual(preview_resp.status_code, 200)
        self.assertContains(preview_resp, "data-unresolved-product-slot")

        # 5. Publish to Gallery and verify Gallery catalogue exposes product_slots
        pub_resp = self.admin.post(
            self.master_url,
            {"action": "publish", "id": template_id, "revision": created["revision"], "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub_resp.status_code, 200, pub_resp.content)
        release = template.releases.get()
        gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])

        gal_list = self.dest_owner.get(self.gallery_catalogue_url).json()["templates"]
        gal_item = next(item for item in gal_list if item.get("thumbnail_url") == gallery_url + "?thumbnail=1")
        self.assertGreaterEqual(len(gal_item.get("unresolved_product_slots", [])), 1)

        # 6. Install into destination store even without mapping products (portable slot preserved)
        self.dest_draft.refresh_from_db()
        install_resp = self.dest_owner.post(
            gallery_url,
            {
                "draft_id": self.dest_draft.pk,
                "base_revision": self.dest_draft.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "product_slots": {},
            },
            content_type="application/json",
        )
        self.assertEqual(install_resp.status_code, 200, install_resp.content)
        self.dest_draft.refresh_from_db()
        dest_slot_nodes = [
            n
            for r in self.dest_draft.composition["regions"].values()
            for n in r["nodes"].values()
            if "product_slot" in n
        ]
        self.assertGreaterEqual(len(dest_slot_nodes), 1)

    def test_workspace_exposes_customer_draft_in_master_mode_and_responsive_column_flow(self):
        # BUG-HTML-06: Master Studio workspace exposes customer_draft & customer_revision
        imp_resp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_commercial_zip(),
                "name": "قالب تست مستر",
                "industry": "پوشاک",
                "style": "مینیمال",
                "product_slots": "{}",
            }),
        )
        self.assertEqual(imp_resp.status_code, 200, imp_resp.content)
        master_id = imp_resp.json()["id"]
        editor_url = "/template-factory/studio/"
        ws_resp = self.admin.get(editor_url, {"master": master_id, "v4_state": "1"})
        self.assertEqual(ws_resp.status_code, 200)
        ws_data = ws_resp.json()
        self.assertTrue(ws_data["master"])
        self.assertEqual(ws_data["draft"], master_id)
        self.assertIsNone(ws_data["customer_draft"])
        self.assertIsNone(ws_data["customer_revision"])

        # BUG-HTML-07: Mobile flex-direction: column media query produces flow="column" override
        from apps.storefront_builder.services.html_template_import import convert_html_package
        from django.core.files.uploadedfile import SimpleUploadedFile
        from contextlib import ExitStack

        html = b'''<!doctype html><html lang="fa" dir="rtl"><head><style>
        .topbar { display: flex; flex-direction: row; gap: 16px; }
        @media (max-width: 768px) { .topbar { flex-direction: column; } }
        </style></head><body><header class="topbar"><a href="/">Home</a><a href="/about">About</a></header></body></html>'''
        up = SimpleUploadedFile("resp.html", html, content_type="text/html")
        with ExitStack() as rollback:
            _, doc, _ = convert_html_package(up, store=self.master_store, rollback=rollback)
            rollback.pop_all()
        topbar = next(
            n
            for r in doc["regions"].values()
            for n in r["nodes"].values()
            if n["type"] == "container" and n.get("overrides", {}).get("tablet", {}).get("style", {}).get("flow") == "column"
        )
        self.assertEqual(topbar["overrides"]["tablet"]["style"]["flow"], "column")

    def test_commercial_marker_contract_background_image_and_32_page_budget(self):
        from apps.storefront_builder.services.html_template_import import analyze_html_package, convert_html_package
        from contextlib import ExitStack

        # 1. All commercial & product markers + local CSS background-image
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("assets/bg.png", make_valid_png_bytes())
            zf.writestr("assets/prod.png", make_valid_png_bytes())
            zf.writestr("assets/style.css", ".hero { background-image: url('bg.png'); padding: 24px; }")
            zf.writestr("index.html", '''<!doctype html><html lang="fa" dir="rtl"><head><link rel="stylesheet" href="assets/style.css"></head><body>
                <header>
                    <a data-r4-element="logo" href="index.html">آوان</a>
                    <nav data-r4-kind="menu"><a href="products.html">محصولات</a><a href="cart.html">سبد</a></nav>
                    <div data-r4-element="search">جستجو</div>
                    <div data-r4-element="account">حساب</div>
                    <div data-r4-element="cart">سبد</div>
                </header>
                <main>
                    <section class="hero"><h1>تیتر</h1></section>
                    <article data-product-slot="0">
                        <img data-product-element="product_image" src="assets/prod.png" alt="کالا">
                        <h3 data-product-element="product_title">کالا</h3>
                        <span data-product-element="product_price">قیمت</span>
                        <span data-product-element="product_old_price">قبل</span>
                        <span data-product-element="product_discount">تخفیف</span>
                        <span data-product-element="product_stock">موجودی</span>
                        <div data-product-element="product_variants">تنوع</div>
                        <a data-product-element="add_to_cart" href="cart.html">افزودن</a>
                        <a data-product-element="wishlist" href="wishlist.html">علاقه</a>
                    </article>
                </main>
            </body></html>''')
            zf.writestr("products.html", "<!doctype html><html><body><main><h1>فهرست</h1></main></body></html>")
            zf.writestr("cart.html", "<!doctype html><html><body><main><h1>سبد</h1></main></body></html>")
            zf.writestr("wishlist.html", "<!doctype html><html><body><main><h1>علاقه‌مندی</h1></main></body></html>")

        up = SimpleUploadedFile("markers.zip", buf.getvalue(), content_type="application/zip")
        analysis = analyze_html_package(up)
        self.assertEqual(analysis["status"], "requires_configuration")
        self.assertEqual(analysis["blocking_errors"], [])
        pages_by_role = {pg["role"]: pg for pg in analysis["pages"]}
        self.assertEqual(pages_by_role["cart"]["handling"], "r4_native_role")
        self.assertEqual(pages_by_role["cart"]["target_route"], "/cart/")
        self.assertEqual(pages_by_role["product_listing"]["handling"], "r4_native_listing")

        up.seek(0)
        with ExitStack() as rollback:
            _, doc, _ = convert_html_package(up, store=self.master_store, rollback=rollback)
            rollback.pop_all()
        self.assertNotIn("/p-cart", doc.get("pages", {}))
        self.assertTrue(doc["pages"]["/products"].get("native_listing"))
        all_types = {n["type"] for r in doc["regions"].values() for n in r["nodes"].values()}
        for expected in (
            "logo", "search", "account", "cart", "product_image", "product_title",
            "product_price", "product_old_price", "product_discount", "product_stock",
            "product_variants", "add_to_cart", "wishlist",
        ):
            self.assertIn(expected, all_types)
        bg_nodes = [
            n for r in doc["regions"].values() for n in r["nodes"].values()
            if isinstance(n.get("style"), dict) and "background_asset_id" in n["style"]
        ]
        self.assertGreaterEqual(len(bg_nodes), 1)

        # 2. 32-page package succeeds within scalable package budget
        buf32 = BytesIO()
        with zipfile.ZipFile(buf32, "w") as zf:
            zf.writestr("index.html", "<!doctype html><html><body><main><h1>Home</h1><p>Intro</p></main></body></html>")
            for idx in range(1, 32):
                zf.writestr(f"guide-{idx}.html", f"<!doctype html><html><body><main><h1>Page {idx}</h1><p>Body {idx}</p></main></body></html>")
        up32 = SimpleUploadedFile("pack32.zip", buf32.getvalue(), content_type="application/zip")
        res32 = analyze_html_package(up32)
        self.assertNotEqual(res32["status"], "not_convertible")
        self.assertEqual(len(res32["pages"]), 32)

    def test_mixed_bound_and_unresolved_product_slots_lifecycle(self):
        # Package with 2 product slots: bind slot 0 at Master import, leave slot 1 portable
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("assets/p.png", make_valid_png_bytes())
            zf.writestr("index.html", '''<!doctype html><html><body><main>
                <article data-product-slot="0"><h3 data-product-element="product_title">A</h3></article>
                <article data-product-slot="1"><h3 data-product-element="product_title">B</h3></article>
            </main></body></html>''')
        imp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": SimpleUploadedFile("mixed.zip", buf.getvalue(), content_type="application/zip"),
                "name": "قالب ترکیبی",
                "industry": "پوشاک",
                "style": "مینیمال",
                "product_slots": json.dumps({"0": self.master_product.pk}),
            }),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        created = imp.json()
        pub = self.admin.post(
            self.master_url,
            {"action": "publish", "id": created["id"], "revision": created["revision"], "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub.status_code, 200, pub.content)
        release = MasterCompositionTemplate.objects.get(pk=created["id"]).releases.get()
        gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])

        gal_list = self.dest_owner.get(self.gallery_catalogue_url).json()["templates"]
        item = next(e for e in gal_list if e.get("thumbnail_url") == gallery_url + "?thumbnail=1")
        self.assertEqual(item["product_count"], 1)
        self.assertEqual(item["unresolved_product_slots"], [1])

        # Reject malformed product_slots key
        self.dest_draft.refresh_from_db()
        bad = self.dest_owner.post(
            gallery_url,
            {
                "draft_id": self.dest_draft.pk,
                "base_revision": self.dest_draft.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "product_ids": [self.dest_product.pk],
                "product_slots": {"not-int": self.dest_product.pk},
            },
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        # Install with mixed mapping: bound product_ids + unresolved slot 1 bound to dest_product
        self.dest_draft.refresh_from_db()
        ok = self.dest_owner.post(
            gallery_url,
            {
                "draft_id": self.dest_draft.pk,
                "base_revision": self.dest_draft.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "product_ids": [self.dest_product.pk],
                "product_slots": {"1": self.dest_product.pk},
            },
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        self.dest_draft.refresh_from_db()
        bound_ids = {
            n["product_id"]
            for r in self.dest_draft.composition["regions"].values()
            for n in r["nodes"].values()
            if "product_id" in n
        }
        self.assertEqual(bound_ids, {self.dest_product.pk})

    def test_all_18_page_roles_preserved_editable_and_render_with_real_native_routes(self):
        from apps.core.models import ShopSettings
        from apps.stores.models import StoreDomain
        from apps.storefront_builder.composition_page_views import validate_public_page_routes

        ShopSettings.provision_for(self.master_store)
        ShopSettings.provision_for(self.dest_store)
        StoreDomain.objects.create(
            store=self.dest_store, hostname="avan-18-dest.localhost", is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        buf = BytesIO()
        role_files = {
            "index.html": ("/", "خانه آوان"),
            "products.html": ("/products", "فهرست کالاهای آوان"),
            "product-detail.html": ("/product-detail", "طراحی اختصاصی صفحه محصول"),
            "categories.html": ("/collections", "طراحی دسته‌بندی‌های آوان"),
            "brands.html": ("/brands", "طراحی برندهای آوان"),
            "search.html": ("/search", "طراحی نتایج جستجوی آوان"),
            "cart.html": ("/cart", "طراحی بالای سبد خرید آوان"),
            "checkout.html": ("/checkout", "طراحی بالای تسویه آوان"),
            "login.html": ("/login", "طراحی صفحه ورود آوان"),
            "account.html": ("/account", "طراحی پنل کاربری آوان"),
            "orders.html": ("/orders", "طراحی سفارش‌های آوان"),
            "wishlist.html": ("/wishlist", "طراحی علاقه‌مندی‌های آوان"),
            "blog.html": ("/journal", "طراحی مجله آوان"),
            "blog-post.html": ("/journal-article", "طراحی مقاله مجله آوان"),
            "about.html": ("/about", "درباره آوان"),
            "contact.html": ("/contact", "تماس با آوان"),
            "terms.html": ("/terms", "قوانین آوان"),
            "404.html": ("/404", "صفحه یافت نشد آوان"),
        }
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("assets/hero.png", make_valid_png_bytes())
            zf.writestr("assets/theme.css", ".hero { background-image: url('hero.png'); padding: 20px; } @media (max-width: 768px) { .hero { background-image: url('hero.png'); } }")
            for fname, (_, heading) in role_files.items():
                zf.writestr(fname, f'<!doctype html><html lang="fa" dir="rtl"><head><link rel="stylesheet" href="assets/theme.css"></head><body><main><section class="hero"><h1>{heading}</h1><a href="cart.html">سبد</a></section></main></body></html>')

        imp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": SimpleUploadedFile("all18.zip", buf.getvalue(), content_type="application/zip"),
                "name": "قالب ۱۸ صفحه‌ای کامل",
                "industry": "پوشاک",
                "style": "مینیمال",
                "product_slots": "{}",
            }),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        created = imp.json()
        tpl = MasterCompositionTemplate.objects.get(pk=created["id"])
        for _, (expected_slug, _) in role_files.items():
            self.assertIn(expected_slug, tpl.draft["pages"])
        validate_public_page_routes(tpl.draft)

        # Verify responsive tablet background_asset_id override was also imported & validated
        hero_nodes = [
            n for r in tpl.draft["regions"].values() for n in r["nodes"].values()
            if isinstance(n.get("style"), dict) and "background_asset_id" in n["style"]
        ]
        self.assertGreaterEqual(len(hero_nodes), 1)
        self.assertIn("background_asset_id", hero_nodes[0].get("overrides", {}).get("tablet", {}).get("style", {}))

        # Publish to Gallery -> Install into dest_store -> Publish live storefront
        pub = self.admin.post(self.master_url, {"action": "publish", "id": tpl.pk, "revision": created["revision"], "gallery": True}, content_type="application/json")
        self.assertEqual(pub.status_code, 200, pub.content)
        rel = tpl.releases.get()
        gal_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel.pk])
        self.dest_draft.refresh_from_db()
        inst = self.dest_owner.post(
            gal_url,
            {"draft_id": self.dest_draft.pk, "base_revision": self.dest_draft.edit_revision, "confirm_replace": True, "replace_composition": True},
            content_type="application/json",
        )
        self.assertEqual(inst.status_code, 200, inst.content)
        self.dest_draft.refresh_from_db()
        cpub = self.dest_owner.post(
            reverse("dashboard:storefront-builder-r4-publish"),
            {"draft_id": self.dest_draft.pk, "base_revision": self.dest_draft.edit_revision},
            content_type="application/json",
        )
        self.assertEqual(cpub.status_code, 200, cpub.content)

        # Verify live storefront routes render BOTH the editable R4 page design AND real Django views
        public = Client(HTTP_HOST="avan-18-dest.localhost")
        for url, marker in (
            ("/", "خانه آوان"),
            ("/products/", "فهرست کالاهای آوان"),
            (f"/products/{self.dest_product.slug}/", "طراحی اختصاصی صفحه محصول"),
            ("/collections/", "طراحی دسته‌بندی‌های آوان"),
            ("/cart/", "سبد خرید"),
            ("/journal/", "طراحی مجله آوان"),
            ("/about", "درباره آوان"),
            ("/contact", "تماس با آوان"),
            ("/terms", "قوانین آوان"),
        ):
            r = public.get(url)
            self.assertEqual(r.status_code, 200, (url, r.status_code))
            self.assertContains(r, marker)

    def test_unknown_product_slot_id_is_rejected_on_gallery_install(self):
        imp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_commercial_zip(),
                "name": "قالب تست جایگاه نامعتبر",
                "industry": "پوشاک",
                "style": "مینیمال",
                "product_slots": "{}",
            }),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        created = imp.json()
        pub = self.admin.post(self.master_url, {"action": "publish", "id": created["id"], "revision": created["revision"], "gallery": True}, content_type="application/json")
        self.assertEqual(pub.status_code, 200)
        rel = MasterCompositionTemplate.objects.get(pk=created["id"]).releases.get()
        gal_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel.pk])
        self.dest_draft.refresh_from_db()
        bad = self.dest_owner.post(
            gal_url,
            {
                "draft_id": self.dest_draft.pk,
                "base_revision": self.dest_draft.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "product_slots": {"999": self.dest_product.pk},
            },
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json().get("code"), "invalid_product_slots")
