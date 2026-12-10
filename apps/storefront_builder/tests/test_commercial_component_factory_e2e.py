"""Real end-to-end tests for the Native Commercial Component Factory:
Cart, Checkout, Runtime Product Detail (A vs B), 18 page roles, mandatory checkout validation,
and full Cart -> Coupon -> Checkout -> Order transactional workflow."""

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
from apps.core.models import ShopSettings
from apps.cart.models import Coupon
from apps.orders.models import Order, PaymentGateway, ShippingMethod
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate
from ..services import layout_service
from .test_html_template_import import make_valid_png_bytes


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class CommercialComponentFactoryE2ETests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin_user = User.objects.create_user("comm_master", is_staff=True, is_superuser=True)
        self.master_store = Store.objects.create(
            name="آوان مرجع", slug="comm-master", admin_subdomain="comm-master",
            status=Store.Status.ACTIVE, platform_code=generate_unique_platform_code(),
        )
        ShopSettings.provision_for(self.master_store)
        StoreMembership.objects.create(
            store=self.master_store, user=self.admin_user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        self.admin = Client(HTTP_HOST=f"comm-master.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        self.admin.force_login(self.admin_user)

        self.dest_user = User.objects.create_user("comm_dest", is_staff=True)
        self.dest_store = Store.objects.create(
            name="آوان مشتری", slug="comm-dest", admin_subdomain="comm-dest",
            status=Store.Status.ACTIVE, platform_code=generate_unique_platform_code(),
        )
        ShopSettings.provision_for(self.dest_store)
        StoreMembership.objects.create(
            store=self.dest_store, user=self.dest_user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        StoreDomain.objects.create(
            store=self.dest_store, hostname="comm-dest.localhost", is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        self.dest_vendor = Vendor.objects.create(store=self.dest_store, name="فروشنده مقصد", slug="dest-vendor")
        self.dest_cat = Category.objects.create(store=self.dest_store, name="پوشاک", slug="dest-apparel", is_active=True)
        self.prod_a = Product.objects.create(
            vendor=self.dest_vendor, store=self.dest_store, category=self.dest_cat,
            name="پالتو پشمی الف", slug="coat-alpha", sku="SKU-ALPHA",
            price=2000000, stock=10, status=Product.Status.ACTIVE,
        )
        self.prod_b = Product.objects.create(
            vendor=self.dest_vendor, store=self.dest_store, category=self.dest_cat,
            name="پیراهن کتان ب", slug="shirt-beta", sku="SKU-BETA",
            price=1200000, stock=8, status=Product.Status.ACTIVE,
        )
        self.shipping = ShippingMethod.objects.create(
            store=self.dest_store, name="پست پیشتاز", cost=50000, is_active=True,
        )
        self.gateway = PaymentGateway.objects.create(
            store=self.dest_store, name="درگاه تست", slug="test-gateway", is_active=True,
        )
        self.coupon = Coupon.objects.create(
            store=self.dest_store, code="AVAN10",
            type=Coupon.Type.PERCENT, value=10, is_active=True,
        )
        self.dest_admin = Client(HTTP_HOST=f"comm-dest.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        self.dest_admin.force_login(self.dest_user)
        self.dest_draft = layout_service.get_or_create_draft(self.dest_store, user=self.dest_user)
        self.public = Client(HTTP_HOST="comm-dest.localhost")
        self.master_url = reverse("dashboard:storefront-builder-v4-master")

    def _build_full_commercial_zip(self):
        buf = BytesIO()
        pages = {
            "index.html": '<h1>خانه آوان</h1><div data-product-slot="0"><span data-product-element="product_title">نمونه</span></div>',
            "products.html": '<div data-r4-element="catalog_filters">فیلتر</div><div data-r4-element="catalog_grid" data-columns="2">شبکه</div>',
            "product-detail.html": '<div data-r4-element="product_breadcrumbs">مسیر</div><div data-product-slot="0"><h1 data-product-element="product_title">نمونه</h1><span data-product-element="product_price">قیمت</span></div><div data-r4-element="product_description">توضیح</div>',
            "categories.html": '<div data-r4-element="catalog_grid" data-columns="2">دسته‌ها</div>',
            "brands.html": '<div data-r4-element="catalog_grid" data-columns="2">برندها</div>',
            "search.html": '<div data-r4-element="catalog_filters">جستجو</div><div data-r4-element="catalog_grid" data-columns="2">نتایج</div>',
            "cart.html": '<div data-r4-element="cart_items" data-empty-label="سبد خالی است">اقلام</div><div data-r4-element="cart_coupon">کد تخفیف</div><div data-r4-element="cart_summary">خلاصه</div><div data-r4-element="cart_actions">ادامه</div>',
            "checkout.html": '<div data-r4-element="checkout_customer">گیرنده</div><div data-r4-element="checkout_shipping">ارسال</div><div data-r4-element="checkout_payment">پرداخت</div><div data-r4-element="checkout_coupon">تخفیف</div><div data-r4-element="checkout_summary">خلاصه</div><div data-r4-element="checkout_submit">ثبت سفارش</div>',
            "login.html": '<div data-r4-element="auth_form">ورود</div>',
            "account.html": '<div data-r4-element="account_profile">پروفایل</div><div data-r4-element="account_addresses">نشانی‌ها</div>',
            "orders.html": '<div data-r4-element="account_orders">سفارش‌ها</div>',
            "wishlist.html": '<div data-r4-element="wishlist_items">علاقه‌مندی‌ها</div>',
            "blog.html": '<div data-r4-element="blog_posts">مقالات</div>',
            "blog-post.html": '<div data-r4-element="blog_article_body">مقاله</div>',
            "about.html": '<h1>درباره آوان</h1>',
            "contact.html": '<div data-r4-element="contact_info">تماس</div>',
            "terms.html": '<div data-r4-element="legal_content">قوانین</div>',
            "404.html": '<div data-r4-element="not_found_state">۴۰۴</div>',
        }
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("assets/img.png", make_valid_png_bytes())
            for name, body in pages.items():
                zf.writestr(name, f'<!doctype html><html lang="fa" dir="rtl"><body><main>{body}</main></body></html>')
        return SimpleUploadedFile("commercial_18.zip", buf.getvalue(), content_type="application/zip")

    def test_full_commercial_component_lifecycle_and_transactional_checkout(self):
        # 1. Import 18-page commercial ZIP without authoring products
        imp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_full_commercial_zip(),
                "name": "آوان تجاری کامل",
                "industry": "پوشاک",
                "style": "مینیمال",
                "product_slots": "{}",
            }),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        created = imp.json()
        tpl_id = created["id"]
        tpl = MasterCompositionTemplate.objects.get(pk=tpl_id)
        self.assertEqual(len(tpl.draft["pages"]), 18)

        # 1b. Verify operational pages default to standard mode (not auto-activated custom_native)
        self.assertEqual(tpl.draft["pages"]["/cart"].get("page_mode"), "standard")
        self.assertEqual(tpl.draft["pages"]["/checkout"].get("page_mode"), "standard")

        # Switch /cart and /checkout explicitly to custom_native via composition.page_update
        rev_cur = created["revision"]
        for opt_path in ("/cart", "/checkout"):
            sw = self.admin.post(
                self.master_url,
                {
                    "action": "edit",
                    "id": tpl_id,
                    "revision": rev_cur,
                    "mutation": {"type": "composition.page_update", "path": opt_path, "page_mode": "custom_native"},
                },
                content_type="application/json",
            )
            self.assertEqual(sw.status_code, 200, sw.content)
            rev_cur = sw.json()["revision"]
        created["revision"] = rev_cur

        # 2. Edit a commercial component (cart_items empty_label) + verify undo/redo + persistence
        cart_region_id, cart_node_id = next(
            (r_id, n_id)
            for r_id, r in tpl.draft["regions"].items()
            if r["placement"] == "page:/cart:body"
            for n_id, n in r["nodes"].items()
            if n["type"] == "cart_items"
        )
        ed = self.admin.post(
            self.master_url,
            {
                "action": "edit",
                "id": tpl_id,
                "revision": created["revision"],
                "mutation": {
                    "type": "composition.update",
                    "region_id": cart_region_id,
                    "node_id": cart_node_id,
                    "props": {"empty_label": "سبد خرید سفارشی خالی است"},
                },
            },
            content_type="application/json",
        )
        self.assertEqual(ed.status_code, 200, ed.content)
        rev1 = ed.json()["revision"]

        undo = self.admin.post(self.master_url, {"action": "undo", "id": tpl_id, "revision": rev1}, content_type="application/json")
        self.assertEqual(undo.status_code, 200)
        redo = self.admin.post(self.master_url, {"action": "redo", "id": tpl_id, "revision": undo.json()["revision"]}, content_type="application/json")
        self.assertEqual(redo.status_code, 200)
        rev_final = redo.json()["revision"]

        # 3. Verify mandatory checkout validation blocks publishing if checkout_submit is removed
        chk_region_id, chk_submit_id = next(
            (r_id, n_id)
            for r_id, r in tpl.draft["regions"].items()
            if r["placement"] == "page:/checkout:body"
            for n_id, n in r["nodes"].items()
            if n["type"] == "checkout_submit"
        )
        rem_chk = self.admin.post(
            self.master_url,
            {
                "action": "edit",
                "id": tpl_id,
                "revision": rev_final,
                "mutation": {"type": "composition.remove", "region_id": chk_region_id, "node_id": chk_submit_id},
            },
            content_type="application/json",
        )
        self.assertEqual(rem_chk.status_code, 200)
        bad_pub = self.admin.post(
            self.master_url,
            {"action": "publish", "id": tpl_id, "revision": rem_chk.json()["revision"], "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(bad_pub.status_code, 400)
        self.assertEqual((bad_pub.json().get("error") or bad_pub.json().get("code")), "missing_mandatory_checkout_component")

        # Undo removal so checkout is complete again, then publish to Gallery
        restore_chk = self.admin.post(self.master_url, {"action": "undo", "id": tpl_id, "revision": rem_chk.json()["revision"]}, content_type="application/json")
        self.assertEqual(restore_chk.status_code, 200)
        pub = self.admin.post(
            self.master_url,
            {"action": "publish", "id": tpl_id, "revision": restore_chk.json()["revision"], "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub.status_code, 200, pub.content)
        rel = tpl.releases.get()

        # 4. Install into isolated Customer Store & publish live storefront
        gal_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel.pk])
        self.dest_draft.refresh_from_db()
        inst = self.dest_admin.post(
            gal_url,
            {
                "draft_id": self.dest_draft.pk,
                "base_revision": self.dest_draft.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "product_slots": {"0": self.prod_a.pk},
            },
            content_type="application/json",
        )
        self.assertEqual(inst.status_code, 200, inst.content)
        self.dest_draft.refresh_from_db()
        cpub = self.dest_admin.post(
            reverse("dashboard:storefront-builder-r4-publish"),
            {"draft_id": self.dest_draft.pk, "base_revision": self.dest_draft.edit_revision},
            content_type="application/json",
        )
        self.assertEqual(cpub.status_code, 200, cpub.content)

        # 5. Product A & Product B render DIFFERENT runtime product data through the SAME PDP template
        pdp_a = self.public.get(f"/products/{self.prod_a.slug}/")
        pdp_b = self.public.get(f"/products/{self.prod_b.slug}/")
        self.assertEqual(pdp_a.status_code, 200)
        self.assertEqual(pdp_b.status_code, 200)
        self.assertContains(pdp_a, self.prod_a.name)
        self.assertContains(pdp_b, self.prod_b.name)
        self.assertNotContains(pdp_b, self.prod_a.name)

        # 6. Empty cart shows customized empty_label (and NOT sample design data)
        empty_cart = self.public.get("/cart/")
        self.assertEqual(empty_cart.status_code, 200)
        self.assertContains(empty_cart, "سبد خرید سفارشی خالی است")
        self.assertNotContains(empty_cart, "data-design-sample")

        # 7. Real Add to Cart -> Quantity Update -> Coupon Apply -> Checkout Pay -> Order Verified
        add_resp = self.public.post(reverse("cart:add", args=[self.prod_a.slug]), {"quantity": 1})
        self.assertEqual(add_resp.status_code, 200)
        cart_page = self.public.get("/cart/")
        self.assertContains(cart_page, self.prod_a.name)
        self.assertContains(cart_page, "sfb-commercial-cart_items")

        # Update quantity to 2 (2 * 2,000,000 = 4,000,000)
        from apps.cart.models import CartItem
        item = CartItem.objects.get(product=self.prod_a)
        upd_resp = self.public.post(reverse("cart:item-update", args=[item.pk]), {"quantity": 2})
        self.assertEqual(upd_resp.status_code, 200)
        self.assertContains(upd_resp, "sfb-commercial-cart_items")
        item.refresh_from_db()
        self.assertEqual(item.quantity, 2)

        # Apply 10% coupon AVAN10 (4,000,000 - 400,000 = 3,600,000 + 50,000 shipping = 3,650,000)
        chk_page = self.public.get("/checkout/")
        self.assertEqual(chk_page.status_code, 200)
        self.assertContains(chk_page, "sfb-commercial-checkout_customer")
        self.assertContains(chk_page, "sfb-commercial-checkout_submit")
        self.assertContains(chk_page, 'name="birth_date"')
        self.assertContains(chk_page, 'name="accepts_promotional_sms"')
        self.assertContains(chk_page, 'name="accepts_promotional_email"')
        self.assertContains(chk_page, reverse("orders:checkout-item-update", args=[item.pk]))
        self.assertContains(chk_page, reverse("orders:checkout-item-remove", args=[item.pk]))
        self.assertNotContains(chk_page, "data-design-sample")

        # Checkout validation error preserves field-specific errors
        bad_pay = self.public.post(
            reverse("orders:checkout-pay"),
            {"receiver_name": "", "phone": "123", "province": "", "city": "", "full_address": "", "expected_total": "1"},
        )
        self.assertEqual(bad_pay.status_code, 200)
        self.assertContains(bad_pay, "coup-err")

        ship_resp = self.public.post(reverse("orders:checkout-set-shipping", args=[self.shipping.pk]))
        self.assertEqual(ship_resp.status_code, 200)
        pay_method_resp = self.public.post(reverse("orders:checkout-set-payment", args=[self.gateway.pk]))
        self.assertEqual(pay_method_resp.status_code, 200)
        coup_resp = self.public.post(reverse("orders:checkout-coupon-apply"), {"code": "AVAN10"})
        self.assertEqual(coup_resp.status_code, 200)
        self.assertContains(coup_resp, "AVAN10")

        # Independent server-authoritative financial verification:
        # 2 * 2,000,000 = 4,000,000; 10% coupon AVAN10 = -400,000 -> 3,600,000;
        # free shipping threshold on provisioned store vs 50,000 shipping + store tax rate
        shop_cfg = ShopSettings.load(store=self.dest_store)
        subtotal = 2 * 2000000
        coupon_disc = 400000
        discounted = subtotal - coupon_disc
        shipping_cost = 0 if (shop_cfg.free_shipping_threshold and discounted >= shop_cfg.free_shipping_threshold) else 50000
        tax_rate = getattr(getattr(shop_cfg, "default_tax_class", None), "default_rate", 0) or 0
        expected_total = discounted + shipping_cost + int(round(discounted * float(tax_rate) / 100))
        pay_resp = self.public.post(
            reverse("orders:checkout-pay"),
            {
                "receiver_name": "مشتری تست آوان",
                "phone": "09121112233",
                "province": "تهران",
                "city": "تهران",
                "postal_code": "1966611111",
                "full_address": "خیابان فرشته، پلاک ۲۴",
                "expected_total": str(expected_total),
            },
        )
        self.assertEqual(pay_resp.status_code, 200, pay_resp.content)
        self.assertIn("HX-Redirect", pay_resp.headers)

        order = Order.objects.filter(store=self.dest_store).latest("id")
        self.assertEqual(order.grand_total, expected_total)
        self.assertEqual(order.items.get().product_id, self.prod_a.pk)
        self.assertEqual(order.items.get().quantity, 2)

        # 8. Remove item flow in a fresh cart
        self.public.post(reverse("cart:add", args=[self.prod_b.slug]), {"quantity": 1})
        item_b = CartItem.objects.get(product=self.prod_b)
        rem_resp = self.public.post(reverse("cart:item-remove", args=[item_b.pk]))
        self.assertEqual(rem_resp.status_code, 200)
        self.assertContains(rem_resp, "سبد خرید سفارشی خالی است")

    def test_role_contracts_block_incompatible_duplicate_and_hidden_ancestor_components(self):
        from apps.storefront_builder.composition_schema import (
            CompositionError,
            evaluate_role_contract,
            validate_commercial_publication_requirements,
        )

        # Build a valid 18-page master draft
        imp = self.admin.post(
            self.master_url,
            html_import_payload({
                "action": "import_html",
                "file": self._build_full_commercial_zip(),
                "name": "تست قرارداد نقش‌ها",
                "industry": "پوشاک",
                "style": "مینیمال",
                "product_slots": "{}",
            }),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        tpl = MasterCompositionTemplate.objects.get(pk=imp.json()["id"])

        # Complete checkout passes contract
        chk_status = evaluate_role_contract(tpl.draft, "/checkout")
        self.assertTrue(chk_status["complete"], chk_status)
        validate_commercial_publication_requirements(tpl.draft)

        # 1. Hidden ancestor of checkout_submit fails contract and blocks publish
        from copy import deepcopy
        doc_hidden = deepcopy(tpl.draft)
        chk_region = next(r for r in doc_hidden["regions"].values() if r["placement"] == "page:/checkout:body")
        submit_id = next(nid for nid, n in chk_region["nodes"].items() if n["type"] == "checkout_submit")
        parent_id = next(nid for nid, n in chk_region["nodes"].items() if submit_id in (n.get("children") or []))
        chk_region["nodes"][parent_id]["hidden"] = True
        hidden_status = evaluate_role_contract(doc_hidden, "/checkout")
        self.assertFalse(hidden_status["complete"])
        self.assertIn("checkout_submit", hidden_status["missing"])
        with self.assertRaisesRegex(CompositionError, "missing_mandatory_checkout_component"):
            validate_commercial_publication_requirements(doc_hidden)

        # 2. Incompatible component (checkout_submit inside /cart) is rejected
        doc_incompat = deepcopy(tpl.draft)
        cart_region = next(r for r in doc_incompat["regions"].values() if r["placement"] == "page:/cart:body")
        cart_items_id = next(nid for nid, n in cart_region["nodes"].items() if n["type"] == "cart_items")
        cart_region["nodes"][cart_items_id]["type"] = "checkout_submit"
        with self.assertRaisesRegex(CompositionError, "incompatible_role_component"):
            validate_commercial_publication_requirements(doc_incompat)

        # 3. Duplicate singleton control (two checkout_submit nodes) is rejected
        doc_dup = deepcopy(tpl.draft)
        chk_region2 = next(r for r in doc_dup["regions"].values() if r["placement"] == "page:/checkout:body")
        coupon_id = next(nid for nid, n in chk_region2["nodes"].items() if n["type"] == "checkout_coupon")
        chk_region2["nodes"][coupon_id]["type"] = "checkout_submit"
        with self.assertRaisesRegex(CompositionError, "duplicate_protected_component"):
            validate_commercial_publication_requirements(doc_dup)

        # 4. Incomplete /cart (missing cart_summary) keeps fallback operational body (complete=False)
        doc_partial_cart = deepcopy(tpl.draft)
        cart_region2 = next(r for r in doc_partial_cart["regions"].values() if r["placement"] == "page:/cart:body")
        summary_id = next(nid for nid, n in cart_region2["nodes"].items() if n["type"] == "cart_summary")
        cart_region2["nodes"][summary_id]["hidden"] = True
        partial_status = evaluate_role_contract(doc_partial_cart, "/cart")
        self.assertFalse(partial_status["complete"])
        self.assertIn("cart_summary", partial_status["missing"])

    def test_hybrid_principal_pages_only_package_propagates_global_design_system_to_standard_pages(self):
        from apps.storefront_builder.services.html_template_import import analyze_html_package

        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("assets/styles.css", ":root { --ink: #263d35; --accent: #ad6847; --paper: #f7f4ed; } body { color: var(--ink); background: var(--paper); }")
            zf.writestr("index.html", '<!doctype html><html lang="fa" dir="rtl"><head><link rel="stylesheet" href="assets/styles.css"></head><body><main><h1>صفحه اصلی هیبریدی</h1></main></body></html>')

        up = SimpleUploadedFile("hybrid_home_only.zip", buf.getvalue(), content_type="application/zip")
        analysis = analyze_html_package(up)
        self.assertNotEqual(analysis["status"], "not_convertible")
        self.assertIn("cart", analysis["hybrid_system_pages"])
        self.assertIn("checkout", analysis["hybrid_system_pages"])

        up.seek(0)
        imp = self.admin.post(
            self.master_url,
            html_import_payload({"action": "import_html", "file": up, "name": "قالب هیبریدی آوان", "industry": "پوشاک", "style": "مینیمال"}),
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        created = imp.json()
        pub = self.admin.post(self.master_url, {"action": "publish", "id": created["id"], "revision": created["revision"], "gallery": True}, content_type="application/json")
        self.assertEqual(pub.status_code, 200, pub.content)
        rel = MasterCompositionTemplate.objects.get(pk=created["id"]).releases.get()
        gal_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel.pk])
        self.dest_draft.refresh_from_db()
        inst = self.dest_admin.post(
            gal_url,
            {"draft_id": self.dest_draft.pk, "base_revision": self.dest_draft.edit_revision, "confirm_replace": True, "replace_composition": True},
            content_type="application/json",
        )
        self.assertEqual(inst.status_code, 200, inst.content)
        self.dest_draft.refresh_from_db()
        cpub = self.dest_admin.post(
            reverse("dashboard:storefront-builder-r4-publish"),
            {"draft_id": self.dest_draft.pk, "base_revision": self.dest_draft.edit_revision},
            content_type="application/json",
        )
        self.assertEqual(cpub.status_code, 200, cpub.content)

        # Standard /cart/ page renders centrally maintained system cart AND inherits Global Design System tokens
        cart_resp = self.public.get("/cart/")
        self.assertEqual(cart_resp.status_code, 200)
        self.assertContains(cart_resp, "data-r4-global-design-system")
        self.assertContains(cart_resp, "--brand-accent:#ad6847")
        self.assertContains(cart_resp, "--brand-background:#f7f4ed")
        self.assertContains(cart_resp, "--brand-text:#263d35")
        self.assertContains(cart_resp, "--brand-primary:#ad6847")
        self.assertContains(cart_resp, "--brand-primary-fg:#FFFFFF")
        # Configurable mode emits real width/radius CSS overrides
        from apps.storefront_builder.composition_design import global_system_theme_css
        cfg_css = global_system_theme_css(
            {"design_system": {"colors": {"accent": "#ad6847", "paper": "#f7f4ed", "ink": "#263d35"}}},
            configurable={"content_width": "narrow", "card_radius": "rounded", "density": "spacious"},
        )
        self.assertIn("--sfb-content-width:920px", cfg_css)
        self.assertIn("--sfb-radius:22px", cfg_css)
        self.assertIn("--sfb-system-gap:24px", cfg_css)
