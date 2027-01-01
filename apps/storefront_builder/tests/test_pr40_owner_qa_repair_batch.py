"""Integrated Regression & Live Chromium Verification for PR #40 Owner QA Repair Batch.



Covers all 9 documented defects from the Mission 6 repair package:

- B01-01: Collections search input malformed HTML swallowing "+ New Collection" anchor

- A05-02: Collections View link using admin host instead of canonical tenant public storefront host

- A05-01: Products table rendering struck-through price for expired/inactive/equal discounts

- A01-01: Platform dashboard "Open Master Studio" quick action 404 / broken route

- A01-02: Platform Master Studio coupled to merchant store domain / failing with 0 merchant stores

- A01-03: Platform Master Hub merchant-store launcher coupling & independent Master lifecycle

- A01-04: Hardcoded Master KPIs & 69 registered presets vs. 19 customer-selectable gallery policy

- A03-01: Retiring legacy editor presentation in favor of V4 as single normal authoring UI + authz

- A05-03: Merchant sidebar "Store" landing on management hub with all 10 tabs reachable

"""



from __future__ import annotations



import json

import os

import re

import unittest

from datetime import timedelta

from decimal import Decimal

from urllib.parse import urlparse



from django.conf import settings

from django.contrib.auth import get_user_model

from django.contrib.staticfiles.testing import StaticLiveServerTestCase

from django.test import Client, TestCase, override_settings

from django.urls import reverse

from django.utils import timezone



from apps.catalog.models import Category, MerchantCollection, MerchantCollectionItem, Product, Vendor

from apps.content.models import FooterSettings

from apps.storefront_builder.master_factory import PLATFORM_MASTER_STORE_SLUG, compute_master_metrics

from apps.storefront_builder.models import MasterCompositionRelease, MasterCompositionTemplate

from apps.storefront_builder.layout_preset_registry import list_layout_presets, list_selectable_templates

from apps.stores.models import Store, StoreDomain, StoreMembership

from apps.stores.services.platform_code_service import generate_unique_platform_code



User = get_user_model()



PLATFORM_HOST = "platformadmins.rastisi.localhost"

STORE_A_PUBLIC_HOST = "a01-shop.rastisi.localhost"

STORE_A_ADMIN_HOST = "a01-admin.rastisi.localhost"

STORE_B_PUBLIC_HOST = "b02-shop.rastisi.localhost"

STORE_B_ADMIN_HOST = "b02-admin.rastisi.localhost"





def _create_tenant_store(slug: str, name: str, public_host: str, admin_subdomain: str) -> Store:

    store = Store.objects.create(

        slug=slug,

        name=name,

        status=Store.Status.ACTIVE,

        admin_subdomain=admin_subdomain,

        platform_code=generate_unique_platform_code(),

        onboarding_completed_at=timezone.now(),

    )

    StoreDomain.objects.create(

        store=store,

        hostname=public_host,

        is_primary=True,

        verification_status="verified",

        verified_at=timezone.now(),

    )

    FooterSettings.provision_for(store)

    return store





def _attach_owner(store: Store, user) -> StoreMembership:

    return StoreMembership.objects.create(

        store=store,

        user=user,

        role=StoreMembership.Role.OWNER,

        status=StoreMembership.MembershipStatus.ACTIVE,

        accepted_at=timezone.now(),

    )





def _extract_v4_boot_json(html: str) -> dict:

    match = re.search(

        r'<script[^>]+id="r4-v4-data"[^>]*>(.*?)</script>',

        html,

        flags=re.DOTALL,

    )

    assert match is not None, "r4V4BootData JSON script tag not found in V4 response"

    return json.loads(match.group(1))





@override_settings(

    DEBUG=True,

    RASTISI_R4_COMPOSITION_ENABLED=True,

    RASTISI_LOCAL_MASTER_PREVIEW=True,

    RASTISI_PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST],

    RASTISI_ADMIN_BASE_DOMAIN="rastisi.localhost",

    ALLOWED_HOSTS=["*"],

)

class PR40RepairBatchBackendTests(TestCase):

    """Comprehensive backend, DOM, API, isolation, and authz tests for all 9 defects."""



    def setUp(self):

        self.store_a = _create_tenant_store("a01-shop", "فروشگاه الف", STORE_A_PUBLIC_HOST, "a01-admin")

        self.store_b = _create_tenant_store("b02-shop", "فروشگاه ب", STORE_B_PUBLIC_HOST, "b02-admin")



        self.superuser = User.objects.create_superuser(

            username="qa_platform_super",

            email="super@rastisi.test",

            password="StrongPassword123!",

        )

        self.merchant_a = User.objects.create_user(

            username="qa_merchant_a",

            email="merchanta@rastisi.test",

            password="StrongPassword123!",

            is_staff=True,

        )

        self.merchant_b = User.objects.create_user(

            username="qa_merchant_b",

            email="merchantb@rastisi.test",

            password="StrongPassword123!",

            is_staff=True,

        )

        self.unprivileged = User.objects.create_user(

            username="qa_plain_user",

            email="plain@rastisi.test",

            password="StrongPassword123!",

            is_staff=False,

        )

        _attach_owner(self.store_a, self.merchant_a)

        _attach_owner(self.store_b, self.merchant_b)



        self.cat_a = Category.objects.create(store=self.store_a, name="ساعت", slug="watches", is_active=True)

        self.vendor_a = Vendor.objects.create(store=self.store_a, name="فروشنده الف", slug="vendor-a", owner=self.merchant_a)



        self.client_a = Client(HTTP_HOST=STORE_A_ADMIN_HOST)

        self.client_a.force_login(self.merchant_a)



        self.client_b = Client(HTTP_HOST=STORE_B_ADMIN_HOST)

        self.client_b.force_login(self.merchant_b)



        self.platform_client = Client(HTTP_HOST=PLATFORM_HOST)

        self.platform_client.force_login(self.superuser)



    # ------------------------------------------------------------------

    # B01-01: Collections DOM structure & full CRUD / membership isolation

    # ------------------------------------------------------------------

    def test_b01_01_collections_new_button_valid_html_and_crud_isolation(self):

        spring_col = MerchantCollection.objects.create(

            store=self.store_a,

            name="کلکسیون بهاره",

            slug="spring-collection",

            is_active=True,

        )

        p1 = Product.objects.create(

            store=self.store_a,

            vendor=self.vendor_a,

            category=self.cat_a,

            name="ساعت کلاسیک نقره‌ای",

            sku="WATCH-01",

            slug="watch-01",

            price=Decimal("2500000"),

        )

        p2 = Product.objects.create(

            store=self.store_a,

            vendor=self.vendor_a,

            category=self.cat_a,

            name="ساعت اسپرت مشکی",

            sku="WATCH-02",

            slug="watch-02",

            price=Decimal("3200000"),

        )

        MerchantCollectionItem.objects.create(collection=spring_col, product=p1)



        list_url = reverse("dashboard:collection-list")

        add_url = reverse("dashboard:collection-add")

        res = self.client_a.get(list_url)

        self.assertEqual(res.status_code, 200)

        html = res.content.decode("utf-8")



        # Input tag must be properly closed before the New Collection anchor.

        self.assertRegex(

            html,

            r'<input[^>]*name="q"[^>]*>\s*<a\s+href="' + re.escape(add_url) + r'"[^>]*class="btn btn-primary"',

        )



        # Create QA collection via dashboard POST.

        create_res = self.client_a.post(

            add_url,

            {

                "name": "QA-M6-Collection-Dashboard",

                "description": "تست ایزوله",

                "price_mode": "standard",

            },

        )

        self.assertIn(create_res.status_code, (200, 302))

        qa_col = MerchantCollection.objects.get(store=self.store_a, name="QA-M6-Collection-Dashboard")



        # Attach SKUs via collection-products-add across separate requests.

        add_prod_url = reverse("dashboard:collection-products-add", args=[qa_col.pk])

        self.assertIn(self.client_a.post(add_prod_url, {"product_ids": [str(p1.pk)]}).status_code, (200, 302))

        self.assertIn(self.client_a.post(add_prod_url, {"product_ids": [str(p2.pk)]}).status_code, (200, 302))

        self.assertEqual(list(qa_col.items.order_by("product_id").values_list("product_id", flat=True)), [p1.pk, p2.pk])



        # Remove p2 membership only -> p2 itself must remain in catalog.

        item_p2 = qa_col.items.get(product=p2)

        rem_url = reverse("dashboard:collection-product-remove", args=[qa_col.pk, item_p2.pk])

        self.assertIn(self.client_a.post(rem_url).status_code, (200, 302))

        self.assertEqual(list(qa_col.items.values_list("product_id", flat=True)), [p1.pk])

        self.assertTrue(Product.objects.filter(pk=p2.pk).exists())



        # Edit QA collection and toggle active/inactive.

        edit_url = reverse("dashboard:collection-edit", args=[qa_col.pk])

        edit_res = self.client_a.post(

            edit_url,

            {"name": "QA-M6-Collection-Updated", "description": "ویرایش‌شده", "price_mode": "standard"},

        )

        self.assertIn(edit_res.status_code, (200, 302))

        toggle_url = reverse("dashboard:collection-toggle", args=[qa_col.pk])

        self.assertIn(self.client_a.post(toggle_url).status_code, (200, 302))

        qa_col.refresh_from_db()

        self.assertEqual(qa_col.name, "QA-M6-Collection-Updated")

        self.assertFalse(qa_col.is_active)



        # Delete QA collection only -> spring collection and products stay intact.

        delete_url = reverse("dashboard:collection-delete", args=[qa_col.pk])

        del_res = self.client_a.post(delete_url)

        self.assertIn(del_res.status_code, (200, 302))

        self.assertFalse(MerchantCollection.objects.filter(pk=qa_col.pk).exists())

        spring_col.refresh_from_db()

        self.assertEqual(spring_col.name, "کلکسیون بهاره")

        self.assertEqual(list(spring_col.items.values_list("product_id", flat=True)), [p1.pk])



    # ------------------------------------------------------------------

    # A05-02: Collections View link uses canonical tenant public host + port + Unicode slug

    # ------------------------------------------------------------------

    def test_a05_02_collection_public_view_url_uses_tenant_storefront_host(self):

        active_col = MerchantCollection.objects.create(

            store=self.store_a,

            name="کلکسیون بهاره",

            slug="کلکسیون-بهاره",

            is_active=True,

        )

        inactive_col = MerchantCollection.objects.create(

            store=self.store_a,

            name="کلکسیون مخفی",

            slug="hidden-collection",

            is_active=False,

        )



        # Request with port 8000 on admin host -> public link must point to public storefront host:8000.

        client_with_port = Client(HTTP_HOST=f"{STORE_A_ADMIN_HOST}:8000")

        client_with_port.force_login(self.merchant_a)

        res = client_with_port.get(reverse("dashboard:collection-list"))

        self.assertEqual(res.status_code, 200)

        html = res.content.decode("utf-8")



        collections_ctx = {c.pk: c for c in res.context["collections"]}

        public_url = collections_ctx[active_col.pk].public_url

        parsed = urlparse(public_url)

        self.assertEqual(parsed.hostname, STORE_A_PUBLIC_HOST)

        self.assertEqual(parsed.port, 8000)

        self.assertNotIn(STORE_A_ADMIN_HOST, public_url)

        self.assertIn(public_url, html)



        # Verify public storefront serves HTTP 200 for active Unicode-slug collection and 404 for inactive.

        public_client = Client(HTTP_HOST=f"{STORE_A_PUBLIC_HOST}:8000")

        pub_res = public_client.get(parsed.path)

        self.assertEqual(pub_res.status_code, 200)



        inactive_path = reverse("catalog:collection-detail", args=[inactive_col.slug])

        inactive_res = public_client.get(inactive_path)

        self.assertEqual(inactive_res.status_code, 404)



    # ------------------------------------------------------------------

    # A05-01: Products table discount display (active vs expired/future/zero/equal)

    # ------------------------------------------------------------------

    def test_a05_01_products_table_only_strikes_through_active_lower_discounts(self):

        now = timezone.now()

        p_active = Product.objects.create(

            store=self.store_a,

            vendor=self.vendor_a,

            category=self.cat_a,

            name="ساعت تخفیف فعال",

            sku="WATCH-ACTIVE",

            slug="watch-active",

            price=Decimal("2000000"),

            discount_percent=20,

            discount_starts_at=now - timedelta(days=1),

            discount_ends_at=now + timedelta(days=5),

        )

        p_expired = Product.objects.create(

            store=self.store_a,

            vendor=self.vendor_a,

            category=self.cat_a,

            name="ساعت تخفیف منقضی",

            sku="WATCH-10",

            slug="watch-10",

            price=Decimal("1800000"),

            discount_percent=10,

            discount_starts_at=now - timedelta(days=10),

            discount_ends_at=now - timedelta(days=1),

        )

        p_future = Product.objects.create(

            store=self.store_a,

            vendor=self.vendor_a,

            category=self.cat_a,

            name="ساعت تخفیف آینده",

            sku="WATCH-FUTURE",

            slug="watch-future",

            price=Decimal("1500000"),

            discount_percent=15,

            discount_starts_at=now + timedelta(days=2),

            discount_ends_at=now + timedelta(days=10),

        )

        p_zero = Product.objects.create(

            store=self.store_a,

            vendor=self.vendor_a,

            category=self.cat_a,

            name="ساعت بدون تخفیف",

            sku="WATCH-ZERO",

            slug="watch-zero",

            price=Decimal("1200000"),

            discount_percent=0,

        )

        p_equal = Product.objects.create(

            store=self.store_a,

            vendor=self.vendor_a,

            category=self.cat_a,

            name="ساعت قیمت صفر",

            sku="WATCH-EQUAL",

            slug="watch-equal",

            price=Decimal("0"),

            discount_percent=25,

            discount_starts_at=now - timedelta(days=1),

            discount_ends_at=now + timedelta(days=5),

        )



        # Sanity check model semantics.

        self.assertTrue(p_active.is_discount_active() and p_active.final_price < p_active.price)

        self.assertFalse(p_expired.is_discount_active())

        self.assertFalse(p_future.is_discount_active())

        self.assertFalse(p_zero.is_discount_active())

        self.assertEqual(p_equal.final_price, p_equal.price)



        res = self.client_a.get(reverse("dashboard:product-list"))

        self.assertEqual(res.status_code, 200)

        html = res.content.decode("utf-8")



        # Exactly ONE line-through price must appear (only for WATCH-ACTIVE).

        self.assertEqual(html.count("text-decoration:line-through"), 1)



        # Verify per-row isolation.

        rows = re.findall(r"<tr[^>]*>.*?</tr>", html, flags=re.DOTALL)

        row_by_sku = {}

        for sku in ("WATCH-ACTIVE", "WATCH-10", "WATCH-FUTURE", "WATCH-ZERO", "WATCH-EQUAL"):

            matched = [r for r in rows if sku in r]

            self.assertEqual(len(matched), 1, f"Expected 1 row for {sku}")

            row_by_sku[sku] = matched[0]



        self.assertIn("text-decoration:line-through", row_by_sku["WATCH-ACTIVE"])

        self.assertNotIn("text-decoration:line-through", row_by_sku["WATCH-10"])

        self.assertNotIn("text-decoration:line-through", row_by_sku["WATCH-FUTURE"])

        self.assertNotIn("text-decoration:line-through", row_by_sku["WATCH-ZERO"])

        self.assertNotIn("text-decoration:line-through", row_by_sku["WATCH-EQUAL"])



    # ------------------------------------------------------------------

    # A01-01, A01-02, A01-03: Independent Platform Master Studio & Lifecycle

    # ------------------------------------------------------------------

    def test_a01_01_02_03_independent_platform_master_studio_zero_stores_and_lifecycle(self):

        # 1. Quick action redirects directly to /template-factory/studio/ (never 404, never merchant domain).

        studio_url = "/template-factory/studio/"

        hub_url = "/template-factory/master-studio/"

        master_api_url = "/template-factory/studio/master/"



        quick_res = self.platform_client.post("/", {"action": "open-local-master-studio"})

        self.assertEqual(quick_res.status_code, 302)

        self.assertEqual(quick_res["Location"], studio_url)



        # 2. Platform Master Hub loads with independent launch URL and no merchant-store coupling.

        hub_res = self.platform_client.get(hub_url)

        self.assertEqual(hub_res.status_code, 200)

        self.assertContains(hub_res, studio_url)



        # 3. Platform Master Studio works even with ZERO active merchant stores!

        Store.objects.exclude(slug=PLATFORM_MASTER_STORE_SLUG).delete()

        self.assertEqual(Store.objects.exclude(slug=PLATFORM_MASTER_STORE_SLUG).count(), 0)



        studio_res = self.platform_client.get(studio_url)

        self.assertEqual(studio_res.status_code, 200)

        boot = _extract_v4_boot_json(studio_res.content.decode("utf-8"))

        self.assertTrue(boot["platform_master"])

        self.assertEqual(boot["studio_scope"], "master")

        self.assertEqual(boot["urls"]["master"], master_api_url)

        self.assertEqual(len(boot["registered_presets"]), 69)



        # Internal platform master store must NOT appear in platform merchant store lists or counts.

        stores_list_res = self.platform_client.get("/stores/")

        self.assertEqual(stores_list_res.status_code, 200)

        self.assertNotContains(stores_list_res, PLATFORM_MASTER_STORE_SLUG)



        # 4. Recreate two isolated merchant stores and test full Master create -> edit -> publish -> install -> isolation.

        store_a = _create_tenant_store("iso-store-a", "فروشگاه ایزوله الف", "iso-a.rastisi.localhost", "iso-a-admin")

        store_b = _create_tenant_store("iso-store-b", "فروشگاه ایزوله ب", "iso-b.rastisi.localhost", "iso-b-admin")

        _attach_owner(store_a, self.merchant_a)

        _attach_owner(store_b, self.merchant_b)



        # Create QA Master template via independent platform endpoint.

        create_payload = {

            "action": "from_registered",

            "name": "QA Master Template One",

            "registered_preset": {"key": "warm_boutique", "version": "3"},

        }

        create_res = self.platform_client.post(

            master_api_url,

            data=json.dumps(create_payload),

            content_type="application/json",

        )

        self.assertEqual(create_res.status_code, 200, create_res.content.decode("utf-8"))

        created = create_res.json()

        tpl_id = created["id"]

        tpl_rev = created["revision"]



        # Edit Master template title and save.

        update_res = self.platform_client.post(

            master_api_url,

            data=json.dumps(

                {

                    "action": "metadata",

                    "id": tpl_id,

                    "revision": tpl_rev,

                    "name": "QA Master Template Edited",

                }

            ),

            content_type="application/json",

        )

        self.assertEqual(update_res.status_code, 200, update_res.content.decode("utf-8"))

        updated = update_res.json()

        self.assertEqual(updated["name"], "QA Master Template Edited")

        tpl_rev = updated["revision"]



        # Publish immutable release (gallery_visible=True).

        pub_res = self.platform_client.post(

            master_api_url,

            data=json.dumps(

                {"action": "publish", "id": tpl_id, "revision": tpl_rev, "note": "v1 QA", "gallery": True}

            ),

            content_type="application/json",

        )

        self.assertEqual(pub_res.status_code, 200, pub_res.content.decode("utf-8"))

        pub_data = pub_res.json()

        rel_created = MasterCompositionRelease.objects.filter(template_id=tpl_id).order_by("-number").first()

        self.assertIsNotNone(rel_created)

        self.assertTrue(rel_created.gallery_visible)

        release_id = rel_created.id



        # Verify release appears in Customer Gallery for Store A and Store B, and install on both.

        client_iso_a = Client(HTTP_HOST="iso-a-admin.rastisi.localhost")

        client_iso_a.force_login(self.merchant_a)

        client_iso_b = Client(HTTP_HOST="iso-b-admin.rastisi.localhost")

        client_iso_b.force_login(self.merchant_b)



        gallery_url = reverse("dashboard:storefront-builder-v4-gallery-catalogue")

        gal_a = client_iso_a.get(gallery_url)

        self.assertEqual(gal_a.status_code, 200)

        template_keys = [t["key"] for t in gal_a.json().get("templates", [])]

        self.assertIn(f"master-{release_id}", template_keys)



        from apps.storefront_builder.services import layout_service



        draft_a = layout_service.get_or_create_draft(store_a, user=self.merchant_a)

        draft_b = layout_service.get_or_create_draft(store_b, user=self.merchant_b)

        install_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release_id])

        ins_a = client_iso_a.post(

            install_url,

            data=json.dumps({"confirm_replace": True, "draft_id": draft_a.id, "base_revision": draft_a.edit_revision}),

            content_type="application/json",

        )

        ins_b = client_iso_b.post(

            install_url,

            data=json.dumps({"confirm_replace": True, "draft_id": draft_b.id, "base_revision": draft_b.edit_revision}),

            content_type="application/json",

        )

        self.assertEqual(ins_a.status_code, 200, ins_a.content.decode("utf-8"))

        self.assertEqual(ins_b.status_code, 200, ins_b.content.decode("utf-8"))



        # Mutate Store A's draft -> Store B, Master draft, and published release must remain unaffected.

        draft_a.refresh_from_db()

        draft_b.refresh_from_db()

        b_before = json.dumps(draft_b.composition, sort_keys=True)

        master_obj = MasterCompositionTemplate.objects.get(pk=tpl_id)

        master_before = json.dumps(master_obj.draft, sort_keys=True)

        rel_obj = MasterCompositionRelease.objects.get(pk=release_id)

        rel_before = json.dumps(rel_obj.document, sort_keys=True)



        draft_a.composition = {**(draft_a.composition or {}), "qa_mutation_marker": "only-store-a"}

        draft_a.save(update_fields=["composition"])



        draft_b.refresh_from_db()

        master_obj.refresh_from_db()

        rel_obj.refresh_from_db()

        self.assertEqual(json.dumps(draft_b.composition, sort_keys=True), b_before)

        self.assertEqual(json.dumps(master_obj.draft, sort_keys=True), master_before)

        self.assertEqual(json.dumps(rel_obj.document, sort_keys=True), rel_before)



    def test_a01_role_separation_merchant_blocked_from_platform_master(self):

        studio_url = "/template-factory/studio/"

        master_api_url = "/template-factory/studio/master/"



        merchant_plat_client = Client(HTTP_HOST=PLATFORM_HOST)

        merchant_plat_client.force_login(self.merchant_a)

        for url in (studio_url, master_api_url):

            res = merchant_plat_client.get(url)

            self.assertIn(res.status_code, (302, 403, 404), f"Merchant must not access {url}")

            if res.status_code == 302:

                self.assertNotEqual(res["Location"], studio_url)

        post_res = merchant_plat_client.post("/", {"action": "open-local-master-studio"})

        self.assertIn(post_res.status_code, (302, 403, 404))



        # Merchant trying ?env=master on tenant V4 must NOT receive master_allowed=True.

        v4_res = self.client_a.get(reverse("dashboard:storefront-builder-r4-v4") + "?env=master")

        self.assertEqual(v4_res.status_code, 200)

        boot = _extract_v4_boot_json(v4_res.content.decode("utf-8"))

        self.assertEqual(boot["studio_scope"], "customer")

        self.assertNotIn("master", boot["urls"])



    # ------------------------------------------------------------------

    # A01-04: Dynamic Master KPIs & 69 registered presets vs 19 customer-selectable

    # ------------------------------------------------------------------

    def test_a01_04_master_metrics_consistency_and_69_vs_19_policy(self):

        self.assertEqual(len(list_layout_presets()), 69)

        self.assertEqual(len(list_selectable_templates()), 19)



        master_api_url = "/template-factory/studio/master/"

        hub_url = "/template-factory/master-studio/"

        studio_url = "/template-factory/studio/"



        # State 0: Empty Master library -> (0, 0, 0, 69, 19)

        m0 = compute_master_metrics()

        self.assertEqual(m0["master_templates_count"], 0)

        self.assertEqual(m0["published_gallery_count"], 0)

        self.assertEqual(m0["unpublished_changes_count"], 0)

        self.assertEqual(m0["registered_presets_count"], 69)

        self.assertEqual(m0["selectable_presets_count"], 19)



        api0 = self.platform_client.get(master_api_url).json()

        self.assertEqual(api0["metrics"], m0)



        studio0 = _extract_v4_boot_json(self.platform_client.get(studio_url).content.decode("utf-8"))

        self.assertEqual(studio0["master_metrics"], m0)

        self.assertEqual(len(studio0["registered_presets"]), 69)



        # Customer V4 must stay strictly at 19 built-in templates.

        cust_boot = _extract_v4_boot_json(

            self.client_a.get(reverse("dashboard:storefront-builder-r4-v4")).content.decode("utf-8")

        )

        self.assertEqual(len(cust_boot["templates"]), 19)



        # State 1: Create 1 Master draft -> (1, 0, 1)

        c_res = self.platform_client.post(

            master_api_url,

            data=json.dumps({"action": "from_registered", "name": "KPI Draft", "registered_preset": {"key": "warm_boutique", "version": "3"}}),

            content_type="application/json",

        ).json()

        tpl_id, tpl_rev = c_res["id"], c_res["revision"]

        m1 = self.platform_client.get(master_api_url).json()["metrics"]

        self.assertEqual(

            (m1["master_templates_count"], m1["published_gallery_count"], m1["unpublished_changes_count"]),

            (1, 0, 1),

        )



        # State 2: Publish release -> (1, 1, 0)

        pub_kpi = self.platform_client.post(

            master_api_url,

            data=json.dumps({"action": "publish", "id": tpl_id, "revision": tpl_rev, "gallery": True}),

            content_type="application/json",

        ).json()

        tpl_rev = pub_kpi["revision"]

        m2 = self.platform_client.get(master_api_url).json()["metrics"]

        self.assertEqual(

            (m2["master_templates_count"], m2["published_gallery_count"], m2["unpublished_changes_count"]),

            (1, 1, 0),

        )



        # Verify Hub context agrees with API metrics.

        hub_ctx = self.platform_client.get(hub_url).context

        self.assertEqual(hub_ctx["total_public_templates"], m2["master_templates_count"])

        self.assertEqual(hub_ctx["published_gallery_count"], m2["published_gallery_count"])

        self.assertEqual(hub_ctx["unpublished_changes_count"], m2["unpublished_changes_count"])

        self.assertEqual(hub_ctx["registered_presets_count"], m2["registered_presets_count"])

        self.assertEqual(hub_ctx["selectable_presets_count"], m2["selectable_presets_count"])



        # State 3: Edit draft document post-publish -> (1, 1, 1)

        tpl_obj = MasterCompositionTemplate.objects.get(pk=tpl_id)

        edited_doc = {**(tpl_obj.draft or {}), "qa_post_publish_edit": True}

        tpl_obj.draft = edited_doc

        tpl_obj.save(update_fields=["draft"])

        m3 = self.platform_client.get(master_api_url).json()["metrics"]

        self.assertEqual(

            (m3["master_templates_count"], m3["published_gallery_count"], m3["unpublished_changes_count"]),

            (1, 1, 1),

        )



        # State 4: Archive -> (0, 0, 0)

        self.platform_client.post(

            master_api_url,

            data=json.dumps({"action": "archive", "id": tpl_id, "revision": tpl_rev}),

            content_type="application/json",

        )

        m4 = self.platform_client.get(master_api_url).json()["metrics"]

        self.assertEqual(

            (m4["master_templates_count"], m4["published_gallery_count"], m4["unpublished_changes_count"]),

            (0, 0, 0),

        )



    # ------------------------------------------------------------------

    # A03-01 & A05-03: Retire legacy UI, authz, and 10 reachable Store tabs

    # ------------------------------------------------------------------

    def test_a03_01_and_a05_03_store_navigation_14_tabs_and_legacy_retirement(self):

        v4_url = reverse("dashboard:storefront-builder-r4-v4")

        col_url = reverse("dashboard:collection-list")



        # 1. Sidebar "فروشگاه" points to management hub (/admin-portal/collections/), rendering all 14 tabs.

        dash_res = self.client_a.get("/admin-portal/")

        self.assertEqual(dash_res.status_code, 200)

        dash_html = dash_res.content.decode("utf-8")

        self.assertIn(f'data-section="store" data-page="store" data-palette-skip href="{col_url}"', dash_html)

        self.assertIn(f'data-section="studio" data-page="studio" data-palette-skip href="{v4_url}"', dash_html)



        col_res = self.client_a.get(col_url)

        self.assertEqual(col_res.status_code, 200)

        nav = col_res.context["nav"]

        self.assertEqual(nav.active_section.key, "store")

        tab_keys = [t.key for t in nav.active_section.tabs]

        expected_tabs = [

            "appearance",

            "builder",

            "templates",

            "sliders",

            "section-media",

            "design-history",

            "collections",

            "content",

            "journal",

            "homepage",

            "popups",

            "menus",

            "footer",

            "social",

        ]

        self.assertEqual(tab_keys, expected_tabs)



        # Every one of the 14 Store tabs must return 200 (or safe 302 -> 200) with zero legacy UI.

        for tab in nav.active_section.tabs:

            r = self.client_a.get(tab.href, follow=True)

            self.assertEqual(r.status_code, 200, f"Store tab {tab.key} ({tab.href}) failed")

            self.assertNotContains(r, 'data-r4-shell="true"')



        # 2. Direct legacy entry routes redirect cleanly to V4 with mapped params (stripping unauthorized env=master).

        legacy_checks = [

            (reverse("dashboard:storefront-builder-r4-editor"), v4_url),

            (reverse("dashboard:storefront-builder-r4-editor") + "?panel=appearance", f"{v4_url}?panel=appearance"),

            (reverse("dashboard:storefront-builder-r4-editor") + "?open=templates", f"{v4_url}?env=gallery"),

            (reverse("dashboard:storefront-builder-r4-editor") + "?env=master", v4_url),

            (reverse("dashboard:storefront-builder-editor"), v4_url),

            (reverse("dashboard:storefront-builder-templates"), f"{v4_url}?env=gallery"),

            (reverse("dashboard:settings") + "?section=appearance", f"{v4_url}?panel=appearance"),

        ]

        for legacy_path, expected_dest in legacy_checks:

            r = self.client_a.get(legacy_path)

            self.assertEqual(r.status_code, 302, f"{legacy_path} should redirect to V4")

            self.assertEqual(r["Location"], expected_dest, f"{legacy_path} redirected to {r['Location']}")



        # 3. Unauthenticated & unprivileged users are blocked on legacy and V4 routes.

        anon = Client(HTTP_HOST=STORE_A_ADMIN_HOST)

        for path in (v4_url, reverse("dashboard:storefront-builder-r4-editor")):

            r = anon.get(path)

            self.assertIn(r.status_code, (302, 403))

            if r.status_code == 302:

                self.assertNotEqual(r["Location"], v4_url)







    # ------------------------------------------------------------------

    # R01: Platform Master authoring strictly isolated to Platform Admin host

    # ------------------------------------------------------------------

    def test_r01_master_authoring_strictly_isolated_to_platform_admin_host(self):

        from apps.stores.models import StoreDomain



        real_host = "shop-real.example.test"

        StoreDomain.objects.create(

            store=self.store_a,

            hostname=real_host,

            verification_status="verified",

            verified_at=timezone.now(),

            is_primary=False,

        )

        staff_user = User.objects.create_user(

            username="plain_staff_r01",

            email="staffr01@rastisi.test",

            password="StrongPassword123!",

            is_staff=True,

        )

        StoreMembership.objects.create(

            store=self.store_a,

            user=staff_user,

            role=StoreMembership.Role.ADMINISTRATOR,

            status=StoreMembership.MembershipStatus.ACTIVE,

            accepted_at=timezone.now(),

        )

        StoreMembership.objects.create(

            store=self.store_a,

            user=self.superuser,

            role=StoreMembership.Role.ADMINISTRATOR,

            status=StoreMembership.MembershipStatus.ACTIVE,

            accepted_at=timezone.now(),

        )



        # Create one Platform Master template on the authorized Platform Admin host

        create_res = self.platform_client.post(

            "/template-factory/studio/master/",

            json.dumps({"action": "create", "name": "R01 Isolation Template", "industry": "عمومی", "style": "مدرن"}),

            content_type="application/json",

        )

        self.assertEqual(create_res.status_code, 200, create_res.content)

        master_id = create_res.json()["id"]

        initial_count = MasterCompositionTemplate.objects.count()



        v4_url = reverse("dashboard:storefront-builder-r4-v4")

        tenant_master_api = reverse("dashboard:storefront-builder-v4-master")

        tenant_master_inst = reverse("dashboard:storefront-builder-v4-master-instruction")

        tenant_private_api = reverse("dashboard:storefront-builder-v4-private")



        for host, debug_flag, admin_base in (

            (STORE_A_ADMIN_HOST, True, "rastisi.localhost"),

            ("a01-admin.rastisi.ir", False, "rastisi.ir"),

        ):

            with override_settings(

                DEBUG=debug_flag,

                RASTISI_R4_COMPOSITION_ENABLED=True,

                RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED=True,

                RASTISI_PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST],

                RASTISI_ADMIN_DOMAIN_SUFFIX=admin_base,

                ALLOWED_HOSTS=["*"],

            ):

                super_c = Client(HTTP_HOST=host)

                super_c.force_login(self.superuser)

                merchant_c = Client(HTTP_HOST=host)

                merchant_c.force_login(self.merchant_a)

                staff_c = Client(HTTP_HOST=host)

                staff_c.force_login(staff_user)

                anon_c = Client(HTTP_HOST=host)



                # Superuser on tenant V4 must NEVER get master_allowed=True

                r_v4 = super_c.get(v4_url)

                self.assertEqual(r_v4.status_code, 200)

                self.assertNotContains(r_v4, '"master_allowed": true')



                # Superuser hitting ?env=master or ?master=<id> on tenant host redirects safely to Platform Admin host

                r_env = super_c.get(f"{v4_url}?env=master")

                self.assertEqual(r_env.status_code, 302)

                self.assertIn(f"{PLATFORM_HOST}/template-factory/studio/", r_env["Location"])



                r_mid = super_c.get(f"{v4_url}?master={master_id}")

                self.assertEqual(r_mid.status_code, 302)

                self.assertIn(f"{PLATFORM_HOST}/template-factory/studio/", r_mid["Location"])

                self.assertIn(f"master={master_id}", r_mid["Location"])



                # Non-superusers hitting ?env=master or ?master=<id> stay in merchant Customer Studio (master_allowed=False)

                for non_super in (merchant_c, staff_c):

                    r_ns = non_super.get(f"{v4_url}?env=master")

                    self.assertEqual(r_ns.status_code, 200)

                    self.assertNotContains(r_ns, '"master_allowed": true')



                # Anonymous user is redirected to login

                r_anon = anon_c.get(f"{v4_url}?env=master")

                self.assertIn(r_anon.status_code, (302, 403))



                # Obsolete tenant Master API endpoints return 404 for ALL users (including superuser) with zero DB mutation

                for c in (super_c, merchant_c, staff_c):

                    self.assertEqual(c.get(tenant_master_api).status_code, 404)

                    self.assertEqual(

                        c.post(

                            tenant_master_api,

                            json.dumps({"action": "create", "name": "Blocked Tenant Master"}),

                            content_type="application/json",

                        ).status_code,

                        404,

                    )

                    self.assertEqual(

                        c.post(

                            tenant_master_inst,

                            json.dumps({"instruction": "add hero", "id": master_id}),

                            content_type="application/json",

                        ).status_code,

                        404,

                    )

                self.assertEqual(MasterCompositionTemplate.objects.count(), initial_count)



                # Tenant private=True library still works cleanly on tenant host

                r_priv = merchant_c.get(tenant_private_api)

                self.assertEqual(r_priv.status_code, 200)



    # ------------------------------------------------------------------

    # R02: Sealed internal platform store identity, collision fail-closed, isolation

    # ------------------------------------------------------------------

    def test_r02_sealed_internal_platform_store_collision_and_isolation(self):

        from django.core.exceptions import ValidationError



        from apps.subscriptions.models import StoreSubscription

        from apps.portal.services.provisioning_service import _unique_slug

        from apps.stores.hostnames import normalize_admin_subdomain

        from apps.stores.internal_store import (

            PLATFORM_MASTER_STORE_SLUG,

            PLATFORM_MASTER_STORE_SUBDOMAIN,

            PlatformMasterStoreCollisionError,

            get_or_create_platform_master_store,

            is_internal_platform_store,

            merchant_stores_queryset,

        )

        from apps.stores.models import StoreMembership

        from apps.stores.resolution import resolve_store_for_admin_host, resolve_store_for_hostname_or_none



        # 1. Reserved subdomain rejected by normalize_admin_subdomain

        with self.assertRaises(ValidationError):

            normalize_admin_subdomain(PLATFORM_MASTER_STORE_SUBDOMAIN)



        # 2. _unique_slug never allocates reserved platform master slug

        allocated = _unique_slug(PLATFORM_MASTER_STORE_SLUG)

        self.assertNotEqual(allocated, PLATFORM_MASTER_STORE_SLUG)



        # 3. Colliding active merchant store causes fail-closed PlatformMasterStoreCollisionError

        #    and is NOT absorbed or hidden by merchant_stores_queryset().

        Store.objects.filter(slug=PLATFORM_MASTER_STORE_SLUG).delete()

        colliding = Store.objects.create(

            name="Rogue Colliding Store",

            slug=PLATFORM_MASTER_STORE_SLUG,

            status=Store.Status.ACTIVE,

        )

        self.assertFalse(is_internal_platform_store(colliding))

        self.assertTrue(merchant_stores_queryset().filter(pk=colliding.pk).exists())

        with self.assertRaises(PlatformMasterStoreCollisionError):

            get_or_create_platform_master_store()

        colliding.delete()



        # 4. Clean creation produces sealed CLOSED internal store excluded from all merchant surfaces

        internal = get_or_create_platform_master_store()

        self.assertTrue(is_internal_platform_store(internal))

        self.assertEqual(internal.status, Store.Status.CLOSED)

        self.assertFalse(merchant_stores_queryset().filter(pk=internal.pk).exists())



        # Concurrent/repeated calls return the exact same sealed record

        self.assertEqual(get_or_create_platform_master_store().pk, internal.pk)



        # Zero memberships or subscriptions attached to internal store

        self.assertEqual(StoreMembership.objects.filter(store=internal).count(), 0)

        self.assertEqual(StoreSubscription.objects.filter(store=internal).count(), 0)



        # Admin & public host resolution refuse the internal store

        self.assertIsNone(resolve_store_for_admin_host(f"{PLATFORM_MASTER_STORE_SUBDOMAIN}.rastisi.localhost"))

        self.assertIsNone(resolve_store_for_hostname_or_none(f"{PLATFORM_MASTER_STORE_SUBDOMAIN}.rastisi.localhost"))



        # Platform Admin store detail/lifecycle endpoints return 404 for internal store

        self.assertEqual(self.platform_client.get(f"/stores/{internal.pk}/").status_code, 404)

        self.assertEqual(self.platform_client.post(f"/stores/{internal.pk}/suspend/", {"reason": "test"}).status_code, 404)

        self.assertEqual(self.platform_client.post(f"/stores/{internal.pk}/activate/").status_code, 404)



        # Platform Admin stores list excludes internal store

        list_res = self.platform_client.get("/stores/")

        self.assertEqual(list_res.status_code, 200)

        self.assertNotContains(list_res, PLATFORM_MASTER_STORE_SLUG)



    # ------------------------------------------------------------------

    # R03: Pre-upgrade platform Master media ownership + 2-store isolation

    # ------------------------------------------------------------------

    def test_r03_preupgrade_platform_master_media_and_two_store_isolation(self):

        from io import BytesIO

        from tempfile import TemporaryDirectory



        from django.core.files.uploadedfile import SimpleUploadedFile

        from PIL import Image



        from apps.content.models import MediaAsset

        from apps.storefront_builder.models import MasterCompositionRelease

        from apps.storefront_builder.services import layout_service

        from apps.stores.internal_store import get_or_create_platform_master_store



        def _png_bytes(color: str) -> bytes:

            buf = BytesIO()

            Image.new("RGB", (8, 8), color).save(buf, format="PNG")

            return buf.getvalue()



        with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):

            platform_store = get_or_create_platform_master_store()

            old_bytes = _png_bytes("blue")

            old_asset = MediaAsset.objects.create(

                store=self.store_a,

                original_filename="old.png",

                image=SimpleUploadedFile("old.png", old_bytes, content_type="image/png"),

            )



            private_merchant_asset = MediaAsset.objects.create(

                store=self.store_a,

                original_filename="private_merchant_secret.png",

                image=SimpleUploadedFile("private_merchant_secret.png", _png_bytes("red"), content_type="image/png"),

            )

            other_merchant_asset = MediaAsset.objects.create(

                store=self.store_b,

                original_filename="other_merchant_secret.png",

                image=SimpleUploadedFile("other_merchant_secret.png", _png_bytes("yellow"), content_type="image/png"),

            )



            # Build a schema-valid pre-upgrade PLATFORM template backed by self.store_a with historical asset + v1 release

            from apps.storefront_builder.services.composition_commands import transform_document



            doc_v1 = transform_document(

                store=self.store_a,

                source={},

                mutation={"type": "composition.create", "placement": "home_start"},

            )

            r1_id, r1_obj = next(iter(doc_v1["regions"].items()))

            c1_id = r1_obj["nodes"][r1_obj["root"]]["children"][0]

            doc_v1 = transform_document(

                store=self.store_a,

                source=doc_v1,

                mutation={

                    "type": "composition.insert",

                    "region_id": r1_id,

                    "parent_cell_id": c1_id,

                    "element_type": "image",

                    "props": {"asset_id": old_asset.pk, "alt": "Old Image"},

                },

            )

            tpl = MasterCompositionTemplate.objects.create(

                store=self.store_a,

                library=MasterCompositionTemplate.Library.PLATFORM,

                name="Pre-Upgrade Master",

                industry="عمومی",

                style="مدرن",

                draft=doc_v1,

                revision=1,

            )

            rel_v1 = MasterCompositionRelease.objects.create(

                template=tpl,

                number=1,

                document=doc_v1,

                gallery_visible=True,

                metadata={"note": "v1 historical"},

            )

            rel_v1_snapshot = json.dumps(rel_v1.document, sort_keys=True)



            # 1. Upload new PNG via Platform Admin media upload -> must be owned by platform_store

            new_bytes = _png_bytes("green")

            up_res = self.platform_client.post(

                "/template-factory/studio/media/upload/",

                {"image": SimpleUploadedFile("new.png", new_bytes, content_type="image/png")},

            )

            self.assertEqual(up_res.status_code, 200, up_res.content)

            new_asset_id = up_res.json()["id"]

            new_asset = MediaAsset.objects.get(pk=new_asset_id)

            self.assertEqual(new_asset.store_id, platform_store.pk)



            # 2a. Security check: historical media compatibility MUST NOT allow attaching

            #     unreferenced private merchant assets (even from template.store or another tenant)

            for forbidden_asset, expected_err in (

                (private_merchant_asset, "forbidden_merchant_asset"),

                (other_merchant_asset, "unknown_media_asset"),

            ):

                forb_res = self.platform_client.post(

                    "/template-factory/studio/master/",

                    json.dumps({

                        "action": "edit",

                        "id": tpl.pk,

                        "revision": tpl.revision,

                        "mutation": {

                            "type": "composition.insert",

                            "region_id": r1_id,

                            "parent_cell_id": c1_id,

                            "element_type": "image",

                            "props": {"asset_id": forbidden_asset.pk, "alt": "Forbidden Private Asset"},

                        },

                    }),

                    content_type="application/json",

                )

                self.assertEqual(forb_res.status_code, 400, f"Must reject merchant asset {forbidden_asset.pk}: {forb_res.content}")

                self.assertIn(

                    forb_res.json().get("error"),

                    {expected_err, "forbidden_merchant_asset", "unknown_asset", "invalid_asset", "unknown_media_asset"},

                    f"Unexpected error for forbidden asset: {forb_res.content}",

                )



            # 2b. Edit pre-upgrade Master adding new_asset (owned by platform_store) -> preview renders BOTH old & new assets

            add_res = self.platform_client.post(

                "/template-factory/studio/master/",

                json.dumps({

                    "action": "edit",

                    "id": tpl.pk,

                    "revision": tpl.revision,

                    "mutation": {

                        "type": "composition.insert",

                        "region_id": r1_id,

                        "parent_cell_id": c1_id,

                        "element_type": "image",

                        "props": {"asset_id": new_asset.pk, "alt": "New Platform Image"},

                    },

                }),

                content_type="application/json",

            )

            self.assertEqual(add_res.status_code, 200, add_res.content)

            rev_after_add = add_res.json()["revision"]



            prev_res = self.platform_client.get("/template-factory/studio/master/", {"preview": tpl.pk})

            self.assertEqual(prev_res.status_code, 200)

            self.assertContains(prev_res, old_asset.image.url)

            self.assertContains(prev_res, new_asset.image.url)

            self.assertNotContains(prev_res, private_merchant_asset.image.url)

            self.assertNotContains(prev_res, other_merchant_asset.image.url)



            # 3. Undo & Redo

            undo_res = self.platform_client.post(

                "/template-factory/studio/master/",

                json.dumps({"action": "undo", "id": tpl.pk, "revision": rev_after_add}),

                content_type="application/json",

            )

            self.assertEqual(undo_res.status_code, 200, undo_res.content)

            redo_res = self.platform_client.post(

                "/template-factory/studio/master/",

                json.dumps({"action": "redo", "id": tpl.pk, "revision": undo_res.json()["revision"]}),

                content_type="application/json",

            )

            self.assertEqual(redo_res.status_code, 200, redo_res.content)

            rev_after_redo = redo_res.json()["revision"]



            # 4. Duplicate -> owned by platform_store

            dup_res = self.platform_client.post(

                "/template-factory/studio/master/",

                json.dumps({"action": "duplicate", "id": tpl.pk, "revision": rev_after_redo}),

                content_type="application/json",

            )

            self.assertEqual(dup_res.status_code, 200, dup_res.content)

            dup_tpl = MasterCompositionTemplate.objects.get(pk=dup_res.json()["id"])

            self.assertEqual(dup_tpl.store_id, platform_store.pk)



            # 5. Publish v2 & Export -> v1 stays immutable

            pub_res = self.platform_client.post(

                "/template-factory/studio/master/",

                json.dumps({"action": "publish", "id": tpl.pk, "revision": rev_after_redo, "gallery": True}),

                content_type="application/json",

            )

            self.assertEqual(pub_res.status_code, 200, pub_res.content)

            rel_v2 = tpl.releases.get(number=2)

            rel_v1.refresh_from_db()

            self.assertEqual(json.dumps(rel_v1.document, sort_keys=True), rel_v1_snapshot)



            exp_res = self.platform_client.get("/template-factory/studio/master/", {"export": tpl.pk})

            self.assertEqual(exp_res.status_code, 200)



            # 6. Install v2 into 2 isolated stores (store_a & store_b) and mutate store_a via real Composition Mutation API

            draft_a = layout_service.get_or_create_draft(self.store_a, user=self.merchant_a)

            draft_b = layout_service.get_or_create_draft(self.store_b, user=self.merchant_b)

            gal_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel_v2.pk])



            for client_m, draft_m in ((self.client_a, draft_a), (self.client_b, draft_b)):

                inst = client_m.post(

                    gal_url,

                    json.dumps({

                        "draft_id": draft_m.pk,

                        "base_revision": draft_m.edit_revision,

                        "confirm_replace": True,

                    }),

                    content_type="application/json",

                )

                self.assertEqual(inst.status_code, 200, inst.content)



            draft_a.refresh_from_db()

            draft_b.refresh_from_db()

            tpl.refresh_from_db()

            draft_b_before = json.dumps(draft_b.composition, sort_keys=True)

            master_before = json.dumps(tpl.draft, sort_keys=True)

            rel_v2_before = json.dumps(rel_v2.document, sort_keys=True)



            # Real Composition Mutation API call on store_a

            region_id = next(iter(draft_a.composition["regions"].keys()))

            region_obj = draft_a.composition["regions"][region_id]

            cell_id = region_obj["nodes"][region_obj["root"]]["children"][0]

            mut_url = reverse("dashboard:storefront-builder-r4-mutation")

            from uuid import uuid4



            mut_res = self.client_a.post(

                mut_url,

                json.dumps({

                    "base_revision": draft_a.edit_revision,

                    "mutation": {

                        "type": "composition.insert",

                        "draft_id": draft_a.pk,

                        "operation_id": str(uuid4()),

                        "region_id": region_id,

                        "parent_cell_id": cell_id,

                        "element_type": "text",

                        "props": {"text": "Store A Only Change"},

                    },

                }),

                content_type="application/json",

            )

            self.assertEqual(mut_res.status_code, 200, mut_res.content)



            # Verify store_b, Master draft, v1/v2 releases, and original merchant asset are untouched

            draft_b.refresh_from_db()

            tpl.refresh_from_db()

            rel_v1.refresh_from_db()

            rel_v2.refresh_from_db()

            old_asset.refresh_from_db()

            self.assertEqual(json.dumps(draft_b.composition, sort_keys=True), draft_b_before)

            self.assertEqual(json.dumps(tpl.draft, sort_keys=True), master_before)

            self.assertEqual(json.dumps(rel_v1.document, sort_keys=True), rel_v1_snapshot)

            self.assertEqual(json.dumps(rel_v2.document, sort_keys=True), rel_v2_before)

            self.assertEqual(old_asset.store_id, self.store_a.pk)



    # ------------------------------------------------------------------

    # R04: Normalized dirty-state parity across Hub metrics and per-template summary

    # ------------------------------------------------------------------

    def test_r04_normalized_dirty_state_parity_across_hub_and_summary(self):



        def _hub_and_tpl(tid: int):

            r = self.platform_client.get("/template-factory/studio/master/")

            self.assertEqual(r.status_code, 200)

            data = r.json()

            item = next(t for t in data["templates"] if t["id"] == tid)

            return data["metrics"], item



        # Create & publish

        c_res = self.platform_client.post(

            "/template-factory/studio/master/",

            json.dumps({

                "action": "from_registered",

                "name": "Dirty Test",

                "registered_preset": {"key": "warm_boutique", "version": "3"},

            }),

            content_type="application/json",

        )

        self.assertEqual(c_res.status_code, 200, c_res.content)

        tid = c_res.json()["id"]

        rev = c_res.json()["revision"]



        p_res = self.platform_client.post(

            "/template-factory/studio/master/",

            json.dumps({"action": "publish", "id": tid, "revision": rev, "gallery": True}),

            content_type="application/json",

        )

        self.assertEqual(p_res.status_code, 200, p_res.content)

        stats, item = _hub_and_tpl(tid)

        self.assertEqual(stats["unpublished_changes_count"], 0)

        self.assertFalse(item["has_unpublished_changes"])



        # Equivalent no-op metadata save keeps dirty state clean (0 / False)

        noop = self.platform_client.post(

            "/template-factory/studio/master/",

            json.dumps({"action": "metadata", "id": tid, "revision": item["revision"], "name": item["name"], "industry": item["industry"], "style": item["style"]}),

            content_type="application/json",

        )

        self.assertEqual(noop.status_code, 200, noop.content)

        stats, item = _hub_and_tpl(tid)

        self.assertEqual(stats["unpublished_changes_count"], 0)

        self.assertFalse(item["has_unpublished_changes"])



        # Metadata-only edits (name, style, thumbnail_page) each mark dirty -> publish resets to clean

        alt_page = next((slug for slug, _ in item["pages"] if slug != item.get("thumbnail_page")), "home")

        for field_payload in (

            {"name": "Dirty Test Renamed"},

            {"style": "لوکس"},

            {"thumbnail_page": alt_page},

        ):

            m_res = self.platform_client.post(

                "/template-factory/studio/master/",

                json.dumps({"action": "metadata", "id": tid, "revision": item["revision"], "name": item["name"], **field_payload}),

                content_type="application/json",

            )

            self.assertEqual(m_res.status_code, 200, m_res.content)

            stats, item = _hub_and_tpl(tid)

            self.assertEqual(stats["unpublished_changes_count"], 1, f"Failed dirty check for {field_payload}")

            self.assertTrue(item["has_unpublished_changes"])



            pub = self.platform_client.post(

                "/template-factory/studio/master/",

                json.dumps({"action": "publish", "id": tid, "revision": item["revision"], "gallery": True}),

                content_type="application/json",

            )

            self.assertEqual(pub.status_code, 200, pub.content)

            stats, item = _hub_and_tpl(tid)

            self.assertEqual(stats["unpublished_changes_count"], 0)

            self.assertFalse(item["has_unpublished_changes"])



        # Archive & Restore parity + 69/19 preset policy intact

        m_dirty = self.platform_client.post(

            "/template-factory/studio/master/",

            json.dumps({"action": "metadata", "id": tid, "revision": item["revision"], "name": "Dirty Before Archive"}),

            content_type="application/json",

        )

        self.assertEqual(m_dirty.status_code, 200)

        arch = self.platform_client.post(

            "/template-factory/studio/master/",

            json.dumps({"action": "archive", "id": tid, "revision": m_dirty.json()["revision"]}),

            content_type="application/json",

        )

        self.assertEqual(arch.status_code, 200, arch.content)

        stats, item = _hub_and_tpl(tid)

        self.assertEqual(stats["unpublished_changes_count"], 0)



        rest = self.platform_client.post(

            "/template-factory/studio/master/",

            json.dumps({"action": "archive", "id": tid, "revision": arch.json()["revision"]}),

            content_type="application/json",

        )

        self.assertEqual(rest.status_code, 200)

        stats, item = _hub_and_tpl(tid)

        self.assertEqual(stats["unpublished_changes_count"], 1)

        self.assertTrue(item["has_unpublished_changes"])

        self.assertEqual(len(list_layout_presets()), 69)

        self.assertEqual(len(list_selectable_templates()), 19)

        self.assertEqual(stats["registered_presets_count"], 69)

        self.assertEqual(stats["selectable_presets_count"], 19)



    # ------------------------------------------------------------------

    # R07: Historical PLATFORM Master template deletion safety on store purge

    # ------------------------------------------------------------------

    def test_r07_historical_platform_master_deletion_safety(self):

        from io import BytesIO

        from tempfile import TemporaryDirectory

        from PIL import Image

        from django.core.files.uploadedfile import SimpleUploadedFile

        from django.db import transaction

        from django.db.models import ProtectedError

        from apps.content.models import MediaAsset

        from apps.stores.internal_store import get_or_create_platform_master_store

        from apps.storefront_builder.services import layout_service

        from apps.stores.services.deletion_service import DeletionError, purge_due_stores, request_deletion



        def _make_png(name: str, color: str) -> SimpleUploadedFile:

            buf = BytesIO()

            Image.new("RGB", (24, 24), color).save(buf, format="PNG")

            return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")



        with TemporaryDirectory() as tmp_media, override_settings(MEDIA_ROOT=tmp_media):

            # 1. Pre-upgrade PLATFORM template owned by store_a with real PNG media, history, and v1 release

            old_asset = MediaAsset.objects.create(store=self.store_a, image=_make_png("r07_hist.png", "#226688"))

            private_asset = MediaAsset.objects.create(store=self.store_a, image=_make_png("r07_priv.png", "#882244"))



            from apps.storefront_builder.services.composition_commands import transform_document



            doc_v1 = transform_document(

                store=self.store_a,

                source={},

                mutation={"type": "composition.create", "placement": "before_header"},

            )

            r07_rid, r07_reg = next(iter(doc_v1["regions"].items()))

            r07_cid = r07_reg["nodes"][r07_reg["root"]]["children"][0]

            doc_v1 = transform_document(

                store=self.store_a,

                source=doc_v1,

                mutation={

                    "type": "composition.insert",

                    "region_id": r07_rid,

                    "parent_cell_id": r07_cid,

                    "element_type": "image",

                    "props": {"asset_id": old_asset.pk, "alt": "Historical R07"},

                },

            )

            r07_img_id = next(

                nid for nid, n in doc_v1["regions"][r07_rid]["nodes"].items() if n["type"] == "image"

            )

            tpl = MasterCompositionTemplate.objects.create(

                store=self.store_a,

                library=MasterCompositionTemplate.Library.PLATFORM,

                name="Historical Pre-Upgrade R07",

                industry="Retail",

                style="Clean",

                draft=doc_v1,

                undo_documents=[doc_v1],

                redo_documents=[],

            )

            rel_v1 = MasterCompositionRelease.objects.create(

                template=tpl,

                number=1,

                document=doc_v1,

                gallery_visible=True,

                metadata={"name": tpl.name, "industry": tpl.industry, "style": tpl.style},

            )

            # Also create a PRIVATE template on store_a that SHOULD be deleted when store_a is purged

            private_tpl = MasterCompositionTemplate.objects.create(

                store=self.store_a,

                library=MasterCompositionTemplate.Library.PRIVATE,

                name="Merchant Private R07",

                draft={},

            )



            # 2. Direct store.delete() must FAIL CLOSED while PLATFORM templates still point at store_a

            with self.assertRaises(ProtectedError):

                with transaction.atomic():

                    self.store_a.delete()

            self.assertTrue(Store.objects.filter(pk=self.store_a.pk).exists())

            self.assertTrue(MasterCompositionTemplate.objects.filter(pk=tpl.pk).exists())

            self.assertTrue(MasterCompositionRelease.objects.filter(pk=rel_v1.pk).exists())



            # 3. Sealed internal platform store cannot be requested for deletion or directly deleted

            platform_store = get_or_create_platform_master_store()

            with self.assertRaises(DeletionError):

                request_deletion(store=platform_store, actor=self.superuser, typed_confirmation=platform_store.slug)

            with self.assertRaises(ProtectedError):

                with transaction.atomic():

                    platform_store.delete()



            # 4. Fail-closed purge when historical media file is missing on disk

            broken_asset = MediaAsset.objects.create(store=self.store_a, image=_make_png("r07_missing.png", "#111111"))

            broken_doc = {

                "schema_version": 1,

                "regions": {

                    "reg-brk": {

                        "id": "reg-brk",

                        "placement": "before_header",

                        "root": "root-brk",

                        "nodes": {

                            "root-brk": {

                                "id": "root-brk",

                                "type": "container",

                                "children": ["cell-brk"],

                                "layout": {"axis": "inline", "tracks": [{"kind": "fr", "weight": 10000}]},

                            },

                            "cell-brk": {"id": "cell-brk", "type": "cell", "children": ["img-brk"], "style": {}},

                            "img-brk": {

                                "id": "img-brk",

                                "type": "image",

                                "props": {"asset_id": broken_asset.pk, "alt": "Missing"},

                                "style": {},

                            },

                        },

                    }

                },

            }

            broken_tpl = MasterCompositionTemplate.objects.create(

                store=self.store_a,

                library=MasterCompositionTemplate.Library.PLATFORM,

                name="Broken Media R07",

                draft=broken_doc,

            )

            broken_asset.image.storage.delete(broken_asset.image.name)



            request_deletion(store=self.store_a, actor=self.superuser, typed_confirmation=self.store_a.slug)

            self.store_a.refresh_from_db()

            self.store_a.deletion_scheduled_purge_at = timezone.now() - timezone.timedelta(days=1)

            self.store_a.save(update_fields=["deletion_scheduled_purge_at"])



            fail_results = purge_due_stores(dry_run=False, actor=self.superuser)

            self.assertEqual(len(fail_results), 1)

            self.assertFalse(fail_results[0]["purged"])

            self.assertIsNotNone(fail_results[0]["error"])

            self.assertTrue(Store.objects.filter(pk=self.store_a.pk).exists())

            self.assertTrue(MasterCompositionTemplate.objects.filter(pk=tpl.pk, store=self.store_a).exists())

            broken_tpl.delete()

            broken_asset.delete()



            # 5. Real purge_due_stores(dry_run=False) transitions PLATFORM template + media and deletes store_a

            ok_results = purge_due_stores(dry_run=False, actor=self.superuser)

            self.assertEqual(len(ok_results), 1)

            self.assertTrue(ok_results[0]["purged"], ok_results)

            self.assertIsNone(ok_results[0]["error"])



            # Merchant store, its PRIVATE template, and its private media are permanently deleted

            self.assertFalse(Store.objects.filter(pk=self.store_a.pk).exists())

            self.assertFalse(MasterCompositionTemplate.objects.filter(pk=private_tpl.pk).exists())

            self.assertFalse(MediaAsset.objects.filter(pk=private_asset.pk).exists())



            # Historical PLATFORM template, undo history, and v1 release survive intact on platform_store

            tpl.refresh_from_db()

            rel_v1.refresh_from_db()

            self.assertEqual(tpl.store_id, platform_store.pk)

            new_asset_id = tpl.draft["regions"][r07_rid]["nodes"][r07_img_id]["props"]["asset_id"]

            self.assertNotEqual(new_asset_id, old_asset.pk)

            self.assertEqual(

                tpl.undo_documents[0]["regions"][r07_rid]["nodes"][r07_img_id]["props"]["asset_id"],

                new_asset_id,

            )

            self.assertEqual(

                rel_v1.document["regions"][r07_rid]["nodes"][r07_img_id]["props"]["asset_id"],

                new_asset_id,

            )

            copied_asset = MediaAsset.objects.get(pk=new_asset_id)

            self.assertEqual(copied_asset.store_id, platform_store.pk)

            with copied_asset.image.open("rb") as fh:

                self.assertGreater(len(fh.read()), 0)



            # Another merchant store (store_b) can still preview and install the preserved v1 release!

            draft_b = layout_service.get_or_create_draft(self.store_b, user=self.merchant_b)

            gal_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel_v1.pk])

            prev = self.client_b.get(gal_url)

            self.assertEqual(prev.status_code, 200)

            inst = self.client_b.post(

                gal_url,

                json.dumps({

                    "draft_id": draft_b.pk,

                    "base_revision": draft_b.edit_revision,

                    "confirm_replace": True,

                }),

                content_type="application/json",

            )

            self.assertEqual(inst.status_code, 200, inst.content)

            draft_b.refresh_from_db()

            installed_aid = draft_b.composition["regions"][r07_rid]["nodes"][r07_img_id]["props"]["asset_id"]

            self.assertEqual(MediaAsset.objects.get(pk=installed_aid).store_id, self.store_b.pk)



    # ------------------------------------------------------------------

    # R06: Safe real-domain fallback + deep-link parameter preservation

    # ------------------------------------------------------------------

    def test_r06_real_domain_fallback_and_deep_link_param_preservation(self):

        from apps.stores.models import StoreDomain



        real_host = "a01-admin.rastisi.ir"

        r4_legacy = reverse("dashboard:storefront-builder-r4-editor")

        v4_url = reverse("dashboard:storefront-builder-r4-v4")



        # 1. Non-DEBUG real domain with COMPOSITION=True and REAL_DOMAIN_AUTHORING=False -> safe 200 fallback (NOT 404)

        with override_settings(

            DEBUG=False,

            RASTISI_R4_COMPOSITION_ENABLED=True,

            RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED=False,

            RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir",

            ALLOWED_HOSTS=["*"],

        ):

            c_real = Client(HTTP_HOST=real_host)

            c_real.force_login(self.merchant_a)

            res = c_real.get(r4_legacy)

            self.assertEqual(res.status_code, 200, "Legacy /r4/ must fall back safely (200), not 404")



        # 2. Non-DEBUG real domain with REAL_DOMAIN_AUTHORING=True -> redirects cleanly preserving all deep-link params

        with override_settings(

            DEBUG=False,

            RASTISI_R4_COMPOSITION_ENABLED=True,

            RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED=True,

            RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir",

            ALLOWED_HOSTS=["*"],

        ):

            c_real = Client(HTTP_HOST=real_host)

            c_real.force_login(self.merchant_a)

            cases = [

                ("?panel=structure", f"{v4_url}?panel=structure"),

                ("?panel=appearance", f"{v4_url}?panel=appearance"),

                ("?panel=header", f"{v4_url}?panel=header"),

                ("?panel=footer", f"{v4_url}?panel=footer"),

                ("?open=templates", f"{v4_url}?env=gallery"),

                ("?page=catalog&resource=prod-1&panel=structure", f"{v4_url}?panel=structure&page=catalog&resource=prod-1"),

            ]

            for qs, expected_loc in cases:

                r = c_real.get(f"{r4_legacy}{qs}")

                self.assertEqual(r.status_code, 302, f"Expected redirect for {qs}")

                self.assertEqual(r["Location"], expected_loc)



        # 3. COMPOSITION=False -> /r4/v4/ returns 404 while /r4/ falls back to 200

        with override_settings(

            DEBUG=False,

            RASTISI_R4_COMPOSITION_ENABLED=False,

            RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir",

            ALLOWED_HOSTS=["*"],

        ):

            c_real = Client(HTTP_HOST=real_host)

            c_real.force_login(self.merchant_a)

            self.assertEqual(c_real.get(v4_url).status_code, 404)

            self.assertEqual(c_real.get(r4_legacy).status_code, 200)





@override_settings(

    DEBUG=True,

    RASTISI_R4_COMPOSITION_ENABLED=True,

    RASTISI_LOCAL_MASTER_PREVIEW=True,

    RASTISI_PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST],

    RASTISI_ADMIN_BASE_DOMAIN="rastisi.localhost",

    ALLOWED_HOSTS=["*"],

)

@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "browser test is opt-in: SFB_BROWSER_TESTS=1")
class PR40RepairBatchLiveBrowserTests(StaticLiveServerTestCase):

    """Real Playwright Chromium verification across Merchant Dashboard and Platform Master Studio."""



    def setUp(self):

        super().setUp()

        self.store = _create_tenant_store("live-shop", "فروشگاه زنده", STORE_A_PUBLIC_HOST, "a01-admin")

        self.superuser = User.objects.create_superuser(

            username="live_platform_super",

            email="livesuper@rastisi.test",

            password="StrongPassword123!",

        )

        self.merchant = User.objects.create_user(

            username="live_merchant",

            email="livemerchant@rastisi.test",

            password="StrongPassword123!",

            is_staff=True,

        )

        _attach_owner(self.store, self.merchant)



        cat = Category.objects.create(store=self.store, name="ساعت", slug="watches", is_active=True)

        vendor = Vendor.objects.create(store=self.store, name="فروشنده زنده", slug="vendor-live", owner=self.merchant)

        now = timezone.now()

        self.col = MerchantCollection.objects.create(

            store=self.store,

            name="کلکسیون بهاره",

            slug="spring-live",

            is_active=True,

        )

        Product.objects.create(

            store=self.store,

            vendor=vendor,

            category=cat,

            name="ساعت تخفیف منقضی",

            sku="WATCH-10",

            slug="watch-10",

            price=Decimal("1800000"),

            discount_percent=10,

            discount_starts_at=now - timedelta(days=10),

            discount_ends_at=now - timedelta(days=1),

        )

        Product.objects.create(

            store=self.store,

            vendor=vendor,

            category=cat,

            name="ساعت تخفیف فعال",

            sku="WATCH-20",

            slug="watch-20",

            price=Decimal("2000000"),

            discount_percent=20,

            discount_starts_at=now - timedelta(days=1),

            discount_ends_at=now + timedelta(days=5),

        )



    def _session_cookie(self, user, host: str) -> dict:

        c = Client(HTTP_HOST=host)

        c.force_login(user)

        return {

            "name": settings.SESSION_COOKIE_NAME,

            "value": c.cookies[settings.SESSION_COOKIE_NAME].value,

            "domain": host,

            "path": "/",

        }



    def test_live_chromium_all_repairs_end_to_end(self):

        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

        from playwright.sync_api import sync_playwright



        port = urlparse(self.live_server_url).port

        admin_base = f"http://{STORE_A_ADMIN_HOST}:{port}"

        platform_base = f"http://{PLATFORM_HOST}:{port}"



        merchant_cookie = self._session_cookie(self.merchant, STORE_A_ADMIN_HOST)

        super_cookie = self._session_cookie(self.superuser, PLATFORM_HOST)



        with sync_playwright() as p:

            browser = p.chromium.launch(headless=True)

            try:

                # --- Context 1: Merchant Dashboard (B01-01, A05-02, A05-01, A03-01, A05-03) ---

                m_ctx = browser.new_context(viewport={"width": 1440, "height": 900})

                m_ctx.add_cookies([merchant_cookie])

                m_page = m_ctx.new_page()

                m_errors = []

                m_page.on("pageerror", lambda e: m_errors.append(str(e)))



                # B01-01 & A05-02 & A05-03 on /admin-portal/collections/

                m_page.goto(f"{admin_base}/admin-portal/collections/", wait_until="networkidle")

                new_btn = m_page.locator('a.btn-primary[href="/admin-portal/collections/new/"]')

                self.assertEqual(new_btn.count(), 1)

                self.assertTrue(new_btn.is_visible())



                # Verify all 14 Store tabs and the new independent media routes in real DOM.

                self.assertEqual(m_page.locator(".admin-section-tablist .admin-section-tab").count(), 14)
                self.assertEqual(
                    set(m_page.locator(".admin-section-tablist .admin-section-tab").evaluate_all(
                        "(tabs) => tabs.map(tab => tab.dataset.tab)"
                    )),
                    {"appearance", "builder", "templates", "sliders", "section-media", "design-history",
                     "collections", "content", "journal", "homepage", "popups", "menus", "footer", "social"},
                )



                # Verify View link uses public storefront host + port.

                view_href = m_page.locator('a[target="_blank"]').first.get_attribute("href")

                self.assertIsNotNone(view_href)

                self.assertIn(f"{STORE_A_PUBLIC_HOST}:{port}", view_href)

                self.assertNotIn(STORE_A_ADMIN_HOST, view_href)



                # Click "+ New Collection" and verify create page loads cleanly.

                new_btn.click()

                m_page.wait_for_load_state("networkidle")

                self.assertIn("/admin-portal/collections/new/", m_page.url)



                # A05-01 on /admin-portal/products/

                m_page.goto(f"{admin_base}/admin-portal/products/", wait_until="networkidle")

                watch10_row = m_page.locator("tr", has_text="WATCH-10")

                watch20_row = m_page.locator("tr", has_text="WATCH-20")

                self.assertEqual(watch10_row.locator('[style*="line-through"]').count(), 0)

                self.assertEqual(watch20_row.locator('[style*="line-through"]').count(), 1)



                # A03-01: clicking "ظاهر و طراحی" tab lands on V4 with ?panel=appearance, zero Master tab.

                m_page.goto(f"{admin_base}/admin-portal/collections/", wait_until="networkidle")

                m_page.locator('a[data-tab="appearance"]').click()

                m_page.wait_for_load_state("networkidle")

                self.assertIn("/admin-portal/storefront-builder/r4/v4/", m_page.url)

                self.assertIn("panel=appearance", m_page.url)

                self.assertEqual(m_page.locator('[data-r4-shell="true"]').count(), 0)

                self.assertEqual(m_errors, [], f"Merchant page errors: {m_errors}")

                m_ctx.close()



                # --- Context 2: Platform Master Studio (A01-01, A01-02, A01-03, A01-04) ---

                p_ctx = browser.new_context(viewport={"width": 1440, "height": 900})

                p_ctx.add_cookies([super_cookie])

                p_page = p_ctx.new_page()

                p_errors = []

                p_page.on("pageerror", lambda e: p_errors.append(str(e)))



                p_page.goto(f"{platform_base}/template-factory/studio/", wait_until="networkidle")

                self.assertIn("/template-factory/studio/", p_page.url)



                # Wait for Master Studio stats to hydrate and verify dynamic KPIs (0 Master, 69 Presets).

                p_page.wait_for_selector("#masterStatsRow", state="visible", timeout=10000)

                stats_text = p_page.locator("#masterStatsRow").inner_text()

                self.assertNotIn("—", stats_text)

                self.assertIn("69", stats_text)

                self.assertIn("19", stats_text)

                self.assertEqual(p_errors, [], f"Platform Master page errors: {p_errors}")

                p_ctx.close()

            finally:

                browser.close()



    def test_live_chromium_r05_platform_gallery_readonly_and_idempotent_refresh(self):

        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

        from playwright.sync_api import sync_playwright



        # Publish a Platform Master release via authorized Platform Admin API

        p_client = Client(HTTP_HOST=PLATFORM_HOST)

        p_client.force_login(self.superuser)

        c_res = p_client.post(

            "/template-factory/studio/master/",

            json.dumps({

                "action": "from_registered",

                "name": "R05 Live Gallery Release",

                "registered_preset": {"key": "warm_boutique", "version": "3"},

            }),

            content_type="application/json",

        )

        self.assertEqual(c_res.status_code, 200, c_res.content)

        tid = c_res.json()["id"]

        rev = c_res.json()["revision"]

        pub_res = p_client.post(

            "/template-factory/studio/master/",

            json.dumps({"action": "publish", "id": tid, "revision": rev, "gallery": True}),

            content_type="application/json",

        )

        self.assertEqual(pub_res.status_code, 200, pub_res.content)



        port = urlparse(self.live_server_url).port

        admin_base = f"http://{STORE_A_ADMIN_HOST}:{port}"

        platform_base = f"http://{PLATFORM_HOST}:{port}"

        merchant_cookie = self._session_cookie(self.merchant, STORE_A_ADMIN_HOST)

        super_cookie = self._session_cookie(self.superuser, PLATFORM_HOST)



        with sync_playwright() as p:

            browser = p.chromium.launch(headless=True)

            try:

                # 1. Platform Master Studio Gallery: strictly read-only & idempotent refreshGallery()

                p_ctx = browser.new_context(viewport={"width": 1440, "height": 900})

                p_ctx.add_cookies([super_cookie])

                p_page = p_ctx.new_page()

                p_errors = []

                p_page.on("pageerror", lambda e: p_errors.append(str(e)))



                p_page.goto(f"{platform_base}/template-factory/studio/", wait_until="networkidle")

                p_page.locator("#envBtnGallery").click()

                p_page.locator("#galleryTemplateGrid .tpl-market-card").first.wait_for(timeout=10000)



                initial_cards = p_page.locator("#galleryTemplateGrid .tpl-market-card").count()

                self.assertEqual(initial_cards, 20, "Expected 19 registered presets + 1 published release")

                self.assertEqual(p_page.locator('#galleryTemplateGrid button:has-text("پیش‌نمایش")').count(), 20)

                self.assertEqual(p_page.locator('#galleryTemplateGrid button:has-text("استفاده مستقیم")').count(), 0)

                self.assertEqual(p_page.locator('#galleryTemplateGrid button:has-text("شخصی‌سازی")').count(), 0)



                # Repeated gallery switches (triggering refreshGallery()) must never duplicate or drop cards

                for _ in range(2):

                    p_page.locator("#envBtnMaster").click()

                    p_page.locator("#envBtnGallery").click()

                    p_page.wait_for_load_state("networkidle")

                self.assertEqual(p_page.locator("#galleryTemplateGrid .tpl-market-card").count(), 20)



                # Archive the published release -> refreshGallery() removes stale card cleanly leaving 19 presets

                arch_res = p_client.post(

                    "/template-factory/studio/master/",

                    json.dumps({"action": "archive", "id": tid, "revision": pub_res.json()["revision"]}),

                    content_type="application/json",

                )

                self.assertEqual(arch_res.status_code, 200)

                p_page.locator("#envBtnMaster").click()

                p_page.locator("#envBtnGallery").click()

                p_page.wait_for_function(

                    "() => document.querySelectorAll('#galleryTemplateGrid .tpl-market-card').length === 19",

                    timeout=10000,

                )

                self.assertEqual(p_page.locator("#galleryTemplateGrid .tpl-market-card").count(), 19)

                self.assertEqual(p_page.locator('#galleryTemplateGrid button:has-text("استفاده مستقیم")').count(), 0)

                self.assertEqual(p_errors, [], f"Platform Gallery page errors: {p_errors}")

                p_ctx.close()



                # 2. Merchant Customer Gallery still exposes install/personalize controls

                m_ctx = browser.new_context(viewport={"width": 1440, "height": 900})

                m_ctx.add_cookies([merchant_cookie])

                m_page = m_ctx.new_page()

                m_errors = []

                m_page.on("pageerror", lambda e: m_errors.append(str(e)))



                m_page.goto(f"{admin_base}/admin-portal/storefront-builder/r4/v4/?env=gallery", wait_until="networkidle")

                m_page.locator("#galleryTemplateGrid .tpl-market-card").first.wait_for(timeout=10000)

                self.assertGreaterEqual(m_page.locator('#galleryTemplateGrid button:has-text("استفاده مستقیم")').count(), 19)

                self.assertEqual(m_errors, [], f"Merchant Gallery page errors: {m_errors}")

                m_ctx.close()

            finally:

                browser.close()

    def test_popup_simple_authoring_responsive_dismissal_and_frequency(self):
        """Actual merchant form -> public storefront, without a Studio publish."""
        from io import BytesIO
        from pathlib import Path
        from PIL import Image
        from playwright.sync_api import sync_playwright

        port = urlparse(self.live_server_url).port
        admin_base = f"http://{STORE_A_ADMIN_HOST}:{port}"
        public_base = f"http://{STORE_A_PUBLIC_HOST}:{port}"
        merchant_cookie = self._session_cookie(self.merchant, STORE_A_ADMIN_HOST)
        screenshot_dir = os.environ.get("SFB_POPUP_SCREENSHOTS")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                admin_ctx = browser.new_context(viewport={"width":1440, "height":900})
                admin_ctx.add_cookies([merchant_cookie])
                page = admin_ctx.new_page()
                page.goto(f"{admin_base}/admin-portal/popups/add/", wait_until="networkidle")
                self.assertIsNone(page.locator("#popup-advanced").get_attribute("open"))
                page.locator("#id_body").fill("یلدا مبارک\nکد تخفیف یلدایی YALDA1405")
                image = BytesIO()
                Image.new("RGB",(800,400),"#982345").save(image,"PNG")
                page.locator("#id_image").set_input_files({"name":"yalda.png", "mimeType":"image/png", "buffer":image.getvalue()})
                self.assertTrue(page.locator("#popup-preview img").is_visible())
                page.locator('[data-popup-device="mobile"]').click()
                self.assertTrue(page.locator("#popup-preview img").is_visible())
                if screenshot_dir:
                    Path(screenshot_dir).mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(Path(screenshot_dir) / "01-popup-admin.png"), full_page=True)
                page.locator('#popup-form button[type="submit"]').click()
                page.wait_for_url("**/admin-portal/popups/")
                admin_ctx.close()
                for width, height in ((1440,900),(768,1024),(360,740)):
                    ctx = browser.new_context(viewport={"width":width,"height":height})
                    customer = ctx.new_page()
                    customer.goto(public_base, wait_until="domcontentloaded")
                    dialog = customer.locator("dialog[data-popup-key]")
                    dialog.wait_for(state="visible", timeout=10000)
                    self.assertIn("YALDA1405", dialog.inner_text())
                    box = dialog.bounding_box()
                    self.assertLessEqual(box["width"], width)
                    self.assertLessEqual(box["height"], height)
                    self.assertEqual(dialog.locator("img").evaluate("(el) => getComputedStyle(el).objectFit"), "contain")
                    if screenshot_dir:
                        customer.screenshot(path=str(Path(screenshot_dir)/f"02-popup-{width}.png"))
                    customer.keyboard.press("Escape")
                    self.assertFalse(dialog.is_visible())
                    customer.reload(wait_until="domcontentloaded")
                    customer.wait_for_timeout(1450)
                    self.assertFalse(dialog.is_visible())
                    customer.goto(public_base + "/cart/", wait_until="domcontentloaded")
                    self.assertEqual(customer.locator("dialog[data-popup-key]").count(), 0)
                    ctx.close()
            finally:
                browser.close()
