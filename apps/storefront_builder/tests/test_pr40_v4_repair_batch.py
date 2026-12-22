"""PR #40 V4 repair batch regression & live Chromium browser tests.

Covers all open mission IDs:
- R07: fail-closed media reconciliation & outer-transaction storage cleanup on purge
- A05-02: collection public view URL across *.localhost and *.rastisi.localhost + Persian slugs
- C08-01: product export discount columns & full round-trip with importer + fixture verification
- A01-05, A01-06, A01-07 / R05 / R08: platform Master create-from-existing & read-only gallery preview
- V4-01 & V4-02: real resize handles & native V4 #elementEditor for commercial/registered sections + zero legacy add-more chrome
"""

from __future__ import annotations

import json

import io
import os
import unittest
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import openpyxl
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import Category, MerchantCollection, Product, Vendor
from apps.content.models import MediaAsset
from apps.core.models import ExportJob, ImportJob
from apps.core.services.export_service import generate_export
from apps.dashboard.services.import_service import create_import_job, run_execution, run_preview
from apps.storefront_builder import master_factory
from apps.storefront_builder.models import (
    MasterCompositionRelease,
    MasterCompositionTemplate,
    StorefrontLayout,
    StorefrontSection,
)
from apps.storefront_builder.services import layout_service
from apps.stores.internal_store import get_or_create_platform_master_store
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.resolution import resolve_storefront_url_for_store
from apps.stores.services.deletion_service import purge_due_stores

User = get_user_model()

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _make_store(slug: str, *, admin_subdomain: str, due_for_purge: bool = False) -> Store:
    store = Store.objects.create(
        name=f"Store {slug}",
        slug=slug,
        admin_subdomain=admin_subdomain,
        status=Store.Status.CLOSED if due_for_purge else Store.Status.ACTIVE,
        deletion_requested_at=timezone.now() - timezone.timedelta(days=200) if due_for_purge else None,
        deletion_scheduled_purge_at=timezone.now() - timezone.timedelta(days=1) if due_for_purge else None,
    )
    return store


def _doc_with_asset(asset_id: int) -> dict:
    return {
        "version": 1,
        "regions": {
            "home_start": {
                "placement": "home_start",
                "root": "root",
                "nodes": {
                    "root": {"type": "container", "layout": {"axis": "block"}, "children": ["img1"]},
                    "img1": {"type": "image", "props": {"asset_id": asset_id, "alt": "hero"}},
                },
            }
        },
    }


class R07PurgeHardeningTests(TestCase):
    def setUp(self):
        media_root = self.enterContext(TemporaryDirectory())
        default_storage_cfg = dict(settings.STORAGES["default"])
        default_storage_opts = dict(default_storage_cfg.get("OPTIONS") or {})
        default_storage_opts["location"] = media_root
        default_storage_cfg["OPTIONS"] = default_storage_opts
        self.enterContext(
            override_settings(
                MEDIA_ROOT=media_root,
                STORAGES={**settings.STORAGES, "default": default_storage_cfg},
            )
        )
        self.platform_store = get_or_create_platform_master_store()
        self.merchant = _make_store("r07-merchant-a", admin_subdomain="r07-a", due_for_purge=True)
        self.other = _make_store("r07-merchant-b", admin_subdomain="r07-b")

    def _create_asset(self, store: Store, name: str = "pic.png") -> MediaAsset:
        return MediaAsset.objects.create(
            store=store,
            image=SimpleUploadedFile(name, PNG_1X1, content_type="image/png"),
        )

    def test_r07_fails_closed_on_missing_media_record(self):
        tpl = MasterCompositionTemplate.objects.create(
            store=self.merchant,
            library=MasterCompositionTemplate.Library.PLATFORM,
            name="Missing Media Master",
            draft=_doc_with_asset(999999),
        )
        results = purge_due_stores(dry_run=False)
        row = next(r for r in results if r["store_id"] == self.merchant.pk)
        self.assertFalse(row["purged"])
        self.assertIn("missing referenced media asset", row["error"])
        self.assertTrue(Store.objects.filter(pk=self.merchant.pk).exists())
        tpl.refresh_from_db()
        self.assertEqual(tpl.store_id, self.merchant.pk)

    def test_r07_fails_closed_on_foreign_owner_media(self):
        foreign_asset = self._create_asset(self.other, "foreign.png")
        tpl = MasterCompositionTemplate.objects.create(
            store=self.merchant,
            library=MasterCompositionTemplate.Library.PLATFORM,
            name="Foreign Media Master",
            draft=_doc_with_asset(foreign_asset.pk),
        )
        results = purge_due_stores(dry_run=False)
        row = next(r for r in results if r["store_id"] == self.merchant.pk)
        self.assertFalse(row["purged"])
        self.assertIn("foreign-owned media asset", row["error"])
        self.assertTrue(Store.objects.filter(pk=self.merchant.pk).exists())
        tpl.refresh_from_db()
        self.assertEqual(tpl.store_id, self.merchant.pk)

    def test_r07_fails_closed_on_unreadable_platform_media(self):
        p_asset = self._create_asset(self.platform_store, "platform_gone.png")
        storage = p_asset.image.storage
        storage.delete(p_asset.image.name)
        tpl = MasterCompositionTemplate.objects.create(
            store=self.merchant,
            library=MasterCompositionTemplate.Library.PLATFORM,
            name="Unreadable Platform Media Master",
            draft=_doc_with_asset(p_asset.pk),
        )
        results = purge_due_stores(dry_run=False)
        row = next(r for r in results if r["store_id"] == self.merchant.pk)
        self.assertFalse(row["purged"])
        self.assertIn("unreadable", row["error"])
        self.assertTrue(Store.objects.filter(pk=self.merchant.pk).exists())
        tpl.refresh_from_db()
        self.assertEqual(tpl.store_id, self.merchant.pk)

    def test_r07_late_audit_failure_rolls_back_db_and_deletes_newly_copied_files(self):
        m_asset = self._create_asset(self.merchant, "hist_late_fail.png")
        tpl = MasterCompositionTemplate.objects.create(
            store=self.merchant,
            library=MasterCompositionTemplate.Library.PLATFORM,
            name="Late Fail Master",
            draft=_doc_with_asset(m_asset.pk),
            revision=3,
        )
        MasterCompositionRelease.objects.create(
            template=tpl,
            number=1,
            metadata={"name": "Late Fail Master"},
            gallery_visible=True,
            document=_doc_with_asset(m_asset.pk),
        )
        media_root = Path(settings.MEDIA_ROOT)
        before_files = {p.relative_to(media_root) for p in media_root.rglob("*") if p.is_file()}

        with patch(
            "apps.stores.services.deletion_service.record_platform_audit_event",
            side_effect=RuntimeError("simulated late audit failure"),
        ):
            results = purge_due_stores(dry_run=False)

        row = next(r for r in results if r["store_id"] == self.merchant.pk)
        self.assertFalse(row["purged"])
        self.assertIn("simulated late audit failure", row["error"])
        self.assertTrue(Store.objects.filter(pk=self.merchant.pk).exists())
        tpl.refresh_from_db()
        self.assertEqual(tpl.store_id, self.merchant.pk)
        self.assertEqual(tpl.revision, 3)
        after_files = {p.relative_to(media_root) for p in media_root.rglob("*") if p.is_file()}
        self.assertEqual(after_files, before_files, "Newly copied storage files must be cleaned up on late failure")

    def test_r07_mixed_historical_and_platform_media_migrates_and_bumps_revision(self):
        m_asset = self._create_asset(self.merchant, "hist_ok.png")
        p_asset = self._create_asset(self.platform_store, "plat_ok.png")
        tpl = MasterCompositionTemplate.objects.create(
            store=self.merchant,
            library=MasterCompositionTemplate.Library.PLATFORM,
            name="Mixed Media Master",
            draft=_doc_with_asset(m_asset.pk),
            undo_documents=[_doc_with_asset(p_asset.pk)],
            revision=5,
        )
        rel = MasterCompositionRelease.objects.create(
            template=tpl,
            number=1,
            metadata={"name": "Mixed Media Master"},
            gallery_visible=True,
            document=_doc_with_asset(m_asset.pk),
        )
        results = purge_due_stores(dry_run=False)
        row = next(r for r in results if r["store_id"] == self.merchant.pk)
        self.assertTrue(row["purged"], row.get("error"))
        self.assertFalse(Store.objects.filter(pk=self.merchant.pk).exists())
        tpl.refresh_from_db()
        rel.refresh_from_db()
        self.assertEqual(tpl.store_id, self.platform_store.pk)
        self.assertEqual(tpl.revision, 6)
        new_draft_id = tpl.draft["regions"]["home_start"]["nodes"]["img1"]["props"]["asset_id"]
        new_rel_id = rel.document["regions"]["home_start"]["nodes"]["img1"]["props"]["asset_id"]
        self.assertEqual(new_draft_id, new_rel_id)
        self.assertNotEqual(new_draft_id, m_asset.pk)
        remapped = MediaAsset.objects.get(pk=new_draft_id)
        self.assertEqual(remapped.store_id, self.platform_store.pk)
        with remapped.image.open("rb") as fh:
            self.assertEqual(fh.read(), PNG_1X1)
        # Existing platform asset in undo_documents remains intact
        self.assertEqual(tpl.undo_documents[0]["regions"]["home_start"]["nodes"]["img1"]["props"]["asset_id"], p_asset.pk)


class A0502CollectionPublicUrlTests(TestCase):
    def setUp(self):
        self.store = _make_store("a05-store", admin_subdomain="a05-studio")
        self.owner = User.objects.create_user(
            username="a05-owner", email="a05@example.invalid", password="x" * 12, is_active=True,
        )
        StoreMembership.objects.create(
            user=self.owner, store=self.store,
            role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.collection = MerchantCollection.objects.create(
            store=self.store, name="کالکشن بهاری", slug="کالکشن-بهاری", is_active=True,
        )

    @override_settings(DEBUG=True, ALLOWED_HOSTS=["a05-studio.rastisi.localhost", "a05-shop.localhost", "a05-shop.rastisi.localhost"])
    def test_a05_02_supports_dot_localhost_and_rastisi_localhost_and_search_refresh(self):
        # 1. No public domain -> no view link (never guesses admin_subdomain)
        self.assertIsNone(resolve_storefront_url_for_store(self.store))
        client = Client(HTTP_HOST="a05-studio.rastisi.localhost:8000")
        client.force_login(self.owner)
        resp_no_domain = client.get(reverse("dashboard:collection-list"))
        self.assertEqual(resp_no_domain.status_code, 200)
        self.assertNotContains(resp_no_domain, 'target="_blank"')
        self.assertNotContains(resp_no_domain, "http://a05-")

        # 2. *.localhost shape (actual Windows A01 preview shape: a05-shop.localhost)
        dom = StoreDomain.objects.create(
            store=self.store,
            hostname="a05-shop.localhost",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
            is_primary=True,
        )
        url = resolve_storefront_url_for_store(self.store)
        self.assertEqual(url, "http://a05-shop.localhost:8000/")

        for endpoint in (reverse("dashboard:collection-list"), reverse("dashboard:collection-table") + "?q=بهاری"):
            resp = client.get(endpoint)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "http://a05-shop.localhost:8000/collections/")
            self.assertContains(resp, 'target="_blank" rel="noopener noreferrer"')
            self.assertNotContains(resp, "a05-studio.rastisi.localhost/collections/")

        # 3. *.rastisi.localhost shape also works
        dom.hostname = "a05-shop.rastisi.localhost"
        dom.save(update_fields=["hostname"])
        self.assertEqual(resolve_storefront_url_for_store(self.store), "http://a05-shop.rastisi.localhost:8000/")

    @override_settings(DEBUG=False)
    def test_a05_02_production_real_domain_uses_https(self):
        StoreDomain.objects.create(
            store=self.store,
            hostname="shop.example.ir",
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
            is_primary=True,
        )
        self.assertEqual(resolve_storefront_url_for_store(self.store), "https://shop.example.ir/")


class C0801ProductExportDiscountRoundTripTests(TestCase):
    def setUp(self):
        self.store = _make_store("c08-store", admin_subdomain="c08-studio")
        self.owner = User.objects.create_user(
            username="c08-owner", email="c08@example.invalid", password="x" * 12, is_active=True,
        )
        StoreMembership.objects.create(
            user=self.owner, store=self.store,
            role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.vendor = Vendor.objects.create(store=self.store, name="فروشنده تست")
        parent = Category.objects.create(store=self.store, name="ساعت", slug="watches")
        self.cat = Category.objects.create(store=self.store, name="ساعت مچی", slug="wristwatches", parent=parent)

        self.p_active = Product.objects.create(
            store=self.store, vendor=self.vendor, category=self.cat, name="ساعت فعال", slug="c08-01", sku="C08-01",
            price=Decimal("2000000"), stock=10, seo_title="سئو اول",
            discount_percent=20,
            discount_starts_at=datetime(2026, 12, 17, 0, 0, tzinfo=dt_timezone.utc),
            discount_ends_at=datetime(2027, 1, 15, 20, 29, tzinfo=dt_timezone.utc),
        )
        self.p_future = Product.objects.create(
            store=self.store, vendor=self.vendor, category=self.cat, name="ساعت آینده", slug="c08-02", sku="C08-02",
            price=Decimal("3000000"), stock=5, seo_title="سئو دوم",
            discount_percent=15,
            discount_starts_at=datetime(2027, 2, 1, 8, 0, tzinfo=dt_timezone.utc),
            discount_ends_at=None,
        )
        self.p_none = Product.objects.create(
            store=self.store, vendor=self.vendor, category=self.cat, name="ساعت بدون تخفیف", slug="c08-03", sku="C08-03",
            price=Decimal("1500000"), stock=7, seo_title="سئو سوم",
            discount_percent=0,
        )

    def test_c08_01_export_has_discount_columns_and_round_trips_cleanly(self):
        result = generate_export(self.store, ExportJob.ExportType.PRODUCTS, requested_by=self.owner)
        wb = openpyxl.load_workbook(io.BytesIO(result.content))
        ws = wb["کالاها"]
        headers = [cell.value for cell in ws[1]]
        self.assertIn("درصد تخفیف", headers)
        self.assertIn("شروع تخفیف", headers)
        self.assertIn("پایان تخفیف", headers)

        idx = {h: i + 1 for i, h in enumerate(headers)}
        by_sku = {}
        for r in range(2, ws.max_row + 1):
            sku = ws.cell(row=r, column=idx["SKU"]).value
            by_sku[sku] = r

        # Base price is exported (not discounted effective price)
        self.assertEqual(ws.cell(row=by_sku["C08-01"], column=idx["قیمت (تومان)"]).value, 2000000)
        self.assertEqual(ws.cell(row=by_sku["C08-01"], column=idx["درصد تخفیف"]).value, 20)
        start_val = ws.cell(row=by_sku["C08-01"], column=idx["شروع تخفیف"]).value
        end_val = ws.cell(row=by_sku["C08-01"], column=idx["پایان تخفیف"]).value
        self.assertIsInstance(start_val, str)
        self.assertIn("T", start_val)
        self.assertIsInstance(end_val, str)
        self.assertIn("T", end_val)
        self.assertEqual(ws.cell(row=by_sku["C08-02"], column=idx["پایان تخفیف"]).value, None)
        self.assertEqual(ws.cell(row=by_sku["C08-03"], column=idx["درصد تخفیف"]).value, 0)

        # Edit exported workbook:
        # - C08-01: change discount to Persian digits '۲۵', clear start date, keep end date
        # - C08-02: set discount to 0 (clears discount & start date)
        # - C08-03: leave blank discount to preserve (0)
        ws.cell(row=by_sku["C08-01"], column=idx["درصد تخفیف"]).value = "۲۵"
        ws.cell(row=by_sku["C08-01"], column=idx["شروع تخفیف"]).value = "clear"
        ws.cell(row=by_sku["C08-02"], column=idx["درصد تخفیف"]).value = 0
        ws.cell(row=by_sku["C08-02"], column=idx["شروع تخفیف"]).value = ""
        ws.cell(row=by_sku["C08-03"], column=idx["درصد تخفیف"]).value = ""

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        # Preview must not mutate DB
        job = create_import_job(
            self.store,
            import_type=ImportJob.ImportType.PRODUCTS,
            uploaded_file=SimpleUploadedFile("roundtrip.xlsx", buf.getvalue()),
            mode=ImportJob.Mode.UPDATE_ONLY,
            requested_by=self.owner,
        )
        run_preview(job, actor=self.owner)
        self.assertEqual(job.invalid_rows, 0, list(job.row_results.values("row_number", "status", "errors")))
        self.p_active.refresh_from_db()
        self.assertEqual(self.p_active.discount_percent, 20)

        # Apply job
        run_execution(job, actor=self.owner)
        self.p_active.refresh_from_db()
        self.p_future.refresh_from_db()
        self.p_none.refresh_from_db()

        self.assertEqual(self.p_active.discount_percent, 25)
        self.assertIsNone(self.p_active.discount_starts_at)
        self.assertEqual(self.p_active.discount_ends_at, datetime(2027, 1, 15, 20, 29, tzinfo=dt_timezone.utc))
        self.assertEqual(self.p_active.price, Decimal("2000000"))
        self.assertEqual(self.p_active.seo_title, "سئو اول")

        self.assertEqual(self.p_future.discount_percent, 0)
        self.assertIsNone(self.p_future.discount_starts_at)
        self.assertIsNone(self.p_future.discount_ends_at)

        self.assertEqual(self.p_none.discount_percent, 0)
        self.assertEqual(self.p_none.seo_title, "سئو سوم")


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run Chromium browser tests")
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_ADMIN_HOSTS=frozenset({"platformadmins.rastisi.localhost"}),
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=["platformadmins.rastisi.localhost", "v4qa-studio.rastisi.localhost", "rastisi.localhost", "127.0.0.1", "localhost"],
)
class V4StudioRepairBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        super().setUp()
        self.store = _make_store("v4qa-store", admin_subdomain="v4qa-studio")
        self.platform_admin = User.objects.create_superuser(
            username="v4qa-platform-admin", email="v4qa-admin@example.invalid", password="x" * 12,
        )
        self.merchant = User.objects.create_user(
            username="v4qa-merchant", email="v4qa-merchant@example.invalid", password="x" * 12, is_active=True,
        )
        StoreMembership.objects.create(
            user=self.merchant, store=self.store,
            role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.draft = layout_service.get_or_create_draft(self.store, user=self.merchant)
        # Ensure home page has a product_section inside a container
        home = self.draft.pages.get(page_type="home")
        if not home.sections.filter(section_key="product_section").exists():
            StorefrontSection.objects.create(
                page=home, section_key="product_section", order=1, is_active=True,
                settings={"title": "متن کالکشن بهاری"},
            )

    def _login_cookie(self, host: str, user):
        c = Client(HTTP_HOST=host)
        c.force_login(user)
        return c.cookies["sessionid"].value

    def test_v4_01_02_and_a01_05_06_07_in_real_chromium(self):
        from playwright.sync_api import sync_playwright

        port = self.live_server_url.rsplit(":", 1)[1]
        customer_host = f"v4qa-studio.rastisi.localhost:{port}"
        platform_host = f"platformadmins.rastisi.localhost:{port}"
        customer_cookie = self._login_cookie(customer_host, self.merchant)
        platform_cookie = self._login_cookie(platform_host, self.platform_admin)

        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # --- 1. Customer Studio: V4-01 (Resize) & V4-02 (Native #elementEditor + zero legacy chrome) ---
                ctx = browser.new_context(viewport={"width": 1280, "height": 860})
                ctx.add_cookies([{"name": "sessionid", "value": customer_cookie, "domain": "v4qa-studio.rastisi.localhost", "path": "/"}])
                page = ctx.new_page()
                page.goto(f"http://{customer_host}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
                page.wait_for_selector("#canvasRoot iframe")
                frame = page.frame_locator("#canvasRoot iframe")
                frame.locator(".rsec[data-section-id]").first.wait_for(state="visible", timeout=15000)

                # V4-02: Legacy "افزودن بخش به همین خانه" / .sfb-cell-add-more must NOT exist in V4 canvas DOM
                self.assertEqual(frame.locator(".sfb-cell-add-more").count(), 0)
                self.assertEqual(frame.locator(".sfb-empty-cell-add").count(), 0)
                canvas_text = frame.locator("body").inner_text()
                self.assertNotIn("افزودن بخش به همین خانه", canvas_text)
                self.assertNotIn("افزودن بخش به این خانه", canvas_text)

                # Select commercial section
                sec = frame.locator('.rsec[data-section-key="product_section"]').first
                sec_id = int(sec.get_attribute("data-section-id"))
                sec.click(position={"x": 40, "y": 24})
                page.wait_for_selector("#selectionHud.visible")

                # V4-01: All 3 resize handles must be visible for commercial section
                for h in ("e", "s", "se"):
                    handle = page.locator(f'#selectionHud [data-handle="{h}"]')
                    self.assertTrue(handle.is_visible(), f"Resize handle {h} must be visible on commercial section")

                # Live drag rh-s handle to resize height atomically
                rh_s = page.locator('#selectionHud [data-handle="s"]')
                rh_s.scroll_into_view_if_needed()
                box = rh_s.bounding_box()
                self.assertIsNotNone(box)
                with page.expect_response(lambda r: "r4/mutate" in r.url and r.status == 200):
                    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    page.mouse.down()
                    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 + 80, steps=6)
                    page.mouse.up()

                db_sec = StorefrontSection.objects.get(pk=sec_id)
                saved_min_h = (db_sec.settings or {}).get("design", {}).get("min_height")
                self.assertIsInstance(saved_min_h, int)
                self.assertGreaterEqual(saved_min_h, 40)

                # V4-01: Escape during resize drag cancels cleanly without mutation
                sec.click(position={"x": 40, "y": 24})
                page.wait_for_selector("#selectionHud.visible")
                rh_s2 = page.locator('#selectionHud [data-handle="s"]')
                rh_s2.scroll_into_view_if_needed()
                box2 = rh_s2.bounding_box()
                page.mouse.move(box2["x"] + box2["width"] / 2, box2["y"] + box2["height"] / 2)
                page.mouse.down()
                page.mouse.move(box2["x"] + box2["width"] / 2, box2["y"] + box2["height"] / 2 + 140, steps=4)
                page.keyboard.press("Escape")
                page.mouse.up()
                page.wait_for_timeout(300)
                db_sec.refresh_from_db()
                self.assertEqual((db_sec.settings or {}).get("design", {}).get("min_height"), saved_min_h)

                # V4-01: Reload persistence
                page.reload(wait_until="networkidle")
                page.wait_for_selector("#canvasRoot iframe")
                frame = page.frame_locator("#canvasRoot iframe")
                sec = frame.locator(f'.rsec[data-section-id="{sec_id}"]').first
                sec.wait_for(state="visible", timeout=15000)
                self.assertEqual(sec.get_attribute("data-section-min-height"), str(saved_min_h))

                # V4-01: Undo then Redo restores and re-applies resize cleanly
                with page.expect_response(lambda r: "r4/history" in r.url and r.status == 200):
                    page.click("#btnUndo")
                db_sec.refresh_from_db()
                self.assertNotEqual((db_sec.settings or {}).get("design", {}).get("min_height"), saved_min_h)
                with page.expect_response(lambda r: "r4/history" in r.url and r.status == 200):
                    page.click("#btnRedo")
                db_sec.refresh_from_db()
                self.assertEqual((db_sec.settings or {}).get("design", {}).get("min_height"), saved_min_h)

                # V4-02: Click Edit -> must open native #elementEditor (NOT #modalBackdrop) with spaced V4 tabs
                sec.click(position={"x": 40, "y": 24})
                page.click("#hudEdit")
                page.wait_for_selector("#elementEditor.open")
                self.assertFalse(page.locator("#modalBackdrop.open").count() > 0)
                tabs = page.locator('#elementEditorTabs [role="tab"]')
                self.assertGreaterEqual(tabs.count(), 2)
                tab_style = page.evaluate("""() => {
                    const el = document.getElementById('elementEditorTabs');
                    const cs = getComputedStyle(el);
                    return {display: cs.display, gap: cs.gap};
                }""")
                self.assertEqual(tab_style["display"], "flex")
                self.assertNotEqual(tab_style["gap"], "0px")
                page.click("#closeElementEditor")
                # Switch to Pro mode -> Native Pro numeric sizing tab ('چیدمان و ابعاد') appears
                page.click("#modeProBtn")
                sec.click(position={"x": 40, "y": 24})
                page.click("#hudEdit")
                page.wait_for_selector("#elementEditor.open")
                self.assertTrue(page.locator('#elementEditorTabs [role="tab"]', has_text="چیدمان و ابعاد").is_visible())
                page.click("#closeElementEditor")
                ctx.close()

                # --- 2. Platform Master Studio: A01-05, A01-06, A01-07 / R05 / R08 ---
                pctx = browser.new_context(viewport={"width": 1280, "height": 860})
                pctx.add_cookies([{"name": "sessionid", "value": platform_cookie, "domain": "platformadmins.rastisi.localhost", "path": "/"}])
                ppage = pctx.new_page()
                ppage.goto(f"http://{platform_host}/template-factory/studio/", wait_until="networkidle")

                # A01-05: "ساخت از طرح موجود" must NOT show "ترکیب پیش‌نویس همین فروشگاه"
                ppage.click("#btnNewTplFromExisting")
                ppage.wait_for_selector("#modalBackdrop.open")
                modal_text = ppage.locator("#modalBody").inner_text()
                self.assertNotIn("ترکیب پیش‌نویس همین فروشگاه", modal_text)
                options = ppage.locator("#modalBody select option").all_inner_texts()
                self.assertGreater(len(options), 0)
                self.assertFalse(any("ترکیب پیش‌نویس همین فروشگاه" in opt for opt in options))
                ppage.click("#modalClose")

                # A01-06 & A01-07 / R05 / R08: Gallery preview in Platform Master must be strictly read-only
                ppage.click("#envBtnGallery")
                ppage.locator("#viewGallery button", has_text="پیش‌نمایش").first.wait_for(state="visible", timeout=15000)
                ppage.locator("#viewGallery button", has_text="پیش‌نمایش").first.click()
                ppage.wait_for_selector("#previewOverlay.open", timeout=15000)

                # Purple "استفاده از این قالب" button MUST be hidden & disabled with no handler
                action_btn = ppage.locator("#btnPreviewAction")
                self.assertFalse(action_btn.is_visible())
                self.assertTrue(ppage.evaluate("() => document.getElementById('btnPreviewAction').onclick === null"))
                self.assertIn("فقط‌خواندنی", ppage.locator("#previewTitle").inner_text())

                # Preview iframe content must NOT show merchant edit/dashboard prompts
                pframe = ppage.frame_locator("#previewFrame iframe")
                pframe.locator("body").wait_for(state="visible", timeout=15000)
                prev_text = pframe.locator("body").inner_text()
                self.assertNotIn("برای فعال‌سازی و ویرایش کلیک کنید", prev_text)
                self.assertNotIn("مدیریت محصولات", prev_text)
                ppage.click("#btnExitPreview")
                pctx.close()
            finally:
                browser.close()


@override_settings(DEBUG=True, ALLOWED_HOSTS=["*"], RASTISI_R4_COMPOSITION_ENABLED=True)
class PR40V41PerBreakpointResizeAndAtomicSaveTests(TestCase):
    """V41-01: Per-breakpoint resize + atomic combined update_settings/resize + rollback."""

    def setUp(self):
        self.store = Store.objects.create(
            name="فروشگاه تست V4.1",
            slug="v41-resize-test-store",
            admin_subdomain="v41-resize-test",
        )
        self.user = User.objects.create_user(
            username="v41_merchant", password="pass", is_staff=True, is_superuser=True,
        )
        self.draft = layout_service.get_or_create_draft(self.store)
        self.section = StorefrontSection.objects.filter(
            page__version=self.draft, section_key="product_section",
        ).first() or StorefrontSection.objects.create(
            page=self.draft.pages.get(page_type="home"),
            section_key="product_section",
            order=50,
            settings={"data_source": "newest", "title": "محصولات ویژه", "item_limit": 8},
        )

    def test_customer_per_breakpoint_resize_is_independent_and_atomic_with_patch(self):
        from apps.storefront_builder.services import r4_mutation_service

        rev_before = self.draft.edit_revision
        r4_mutation_service.apply_mutation(
            store=self.store,
            actor=self.user,
            base_revision=rev_before,
            mutation={
                "type": "section.update_settings",
                "section_id": self.section.pk,
                "patch": {"item_limit": 6},
                "resize": {"height": 420, "width": 80, "align": "center", "breakpoint": "base"},
            },
        )
        self.draft.refresh_from_db()
        self.section.refresh_from_db()
        self.assertEqual(self.draft.edit_revision, rev_before + 1)
        self.assertEqual(self.section.settings["item_limit"], 6)
        self.assertEqual(self.section.settings["design"]["min_height"], 420)
        self.assertEqual(self.section.settings["design"]["width_pct"], 80)

        # Mobile resize does NOT overwrite desktop base dimensions
        r4_mutation_service.apply_mutation(
            store=self.store,
            actor=self.user,
            base_revision=self.draft.edit_revision,
            mutation={
                "type": "section.resize",
                "section_id": self.section.pk,
                "height": 580,
                "width": 70,
                "breakpoint": "mobile",
            },
        )
        self.draft.refresh_from_db()
        self.section.refresh_from_db()
        self.assertEqual(self.section.settings["design"]["min_height"], 420)
        self.assertEqual(self.section.settings["design"]["width_pct"], 80)
        self.assertEqual(self.section.settings["design"]["min_height_mobile"], 580)
        self.assertEqual(self.section.settings["design"]["width_pct_mobile"], 70)

        # Tablet resize is also independent
        r4_mutation_service.apply_mutation(
            store=self.store,
            actor=self.user,
            base_revision=self.draft.edit_revision,
            mutation={
                "type": "section.resize",
                "section_id": self.section.pk,
                "height": 490,
                "breakpoint": "tablet",
            },
        )
        self.draft.refresh_from_db()
        self.section.refresh_from_db()
        self.assertEqual(self.section.settings["design"]["min_height_tablet"], 490)
        self.assertEqual(self.section.settings["design"]["min_height_mobile"], 580)
        self.assertEqual(self.section.settings["design"]["min_height"], 420)

        # Invalid resize in combined save rolls back patch completely (zero partial save)
        with self.assertRaises(r4_mutation_service.R4MutationError):
            r4_mutation_service.apply_mutation(
                store=self.store,
                actor=self.user,
                base_revision=self.draft.edit_revision,
                mutation={
                    "type": "section.update_settings",
                    "section_id": self.section.pk,
                    "patch": {"item_limit": 3},
                    "resize": {"height": 99999, "breakpoint": "mobile"},
                },
            )
        self.section.refresh_from_db()
        self.assertEqual(self.section.settings["item_limit"], 6)
        self.assertEqual(self.section.settings["design"]["min_height_mobile"], 580)

    def test_master_registered_section_per_breakpoint_resize_and_atomic_save(self):
        from apps.storefront_builder import master_factory
        from apps.storefront_builder.models import MasterCompositionTemplate

        c = Client(HTTP_HOST="platformadmins.rastisi.localhost")
        c.force_login(self.user)
        resp = c.post(
            "/template-factory/studio/master/",
            data=json.dumps({
                "action": "from_registered",
                "registered_preset": {"key": "clean_minimal", "version": "1"},
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        tpl_id = resp.json()["id"]
        template = MasterCompositionTemplate.objects.get(pk=tpl_id)
        import re as _re
        preview_html = c.get("/template-factory/studio/master/", {"canvas": template.pk, "page": "home"}).content.decode("utf-8")
        m_slot = _re.search(r'data-master-section="([^"]+)"', preview_html)
        self.assertIsNotNone(m_slot, "No data-master-section found in registered preset preview")
        slot_key = m_slot.group(1)
        # Atomic patch + desktop base resize
        rev0 = template.revision
        r1 = c.post(
            "/template-factory/studio/master/",
            data=json.dumps({
                "action": "edit",
                "id": template.pk,
                "revision": rev0,
                "mutation": {
                    "type": "registered_section.update_settings",
                    "slot": slot_key,
                    "page": "home",
                    "patch": {"background": {"mode": "color", "color": "#112233"}},
                    "resize": {"height": 380, "width": 85, "breakpoint": "base"},
                },
            }),
            content_type="application/json",
        )
        self.assertEqual(r1.status_code, 200, r1.content)
        template.refresh_from_db()
        self.assertEqual(template.revision, rev0 + 1)
        ov = template.draft["registered_sections"][slot_key]
        self.assertEqual(ov["background"]["color"], "#112233")
        self.assertEqual(ov["design"]["min_height"], 380)
        self.assertEqual(ov["design"]["width_pct"], 85)

        # Mobile resize independent of desktop
        r2 = c.post(
            "/template-factory/studio/master/",
            data=json.dumps({
                "action": "edit",
                "id": template.pk,
                "revision": template.revision,
                "mutation": {
                    "type": "registered_section.resize",
                    "slot": slot_key,
                    "height": 520,
                    "width": 75,
                    "breakpoint": "mobile",
                },
            }),
            content_type="application/json",
        )
        self.assertEqual(r2.status_code, 200, r2.content)
        template.refresh_from_db()
        ov = template.draft["registered_sections"][slot_key]
        self.assertEqual(ov["design"]["min_height"], 380)
        self.assertEqual(ov["design"]["min_height_mobile"], 520)
        self.assertEqual(ov["design"]["width_pct_mobile"], 75)


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run Chromium browser tests")
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_ADMIN_HOSTS=frozenset({"platformadmins.rastisi.localhost"}),
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=["platformadmins.rastisi.localhost", "v41-browser.rastisi.localhost", "rastisi.localhost", "127.0.0.1", "localhost"],
)
class PR40V41BrowserFlowsTests(StaticLiveServerTestCase):
    """V41-01 & V41-02 real Chromium verification across Customer and Master Studio."""

    def setUp(self):
        super().setUp()
        self.store = _make_store("v41-browser-store", admin_subdomain="v41-browser")
        self.platform_admin = User.objects.create_superuser(
            username="v41_browser_platform", email="v41-admin@example.invalid", password="x" * 12,
        )
        self.merchant = User.objects.create_user(
            username="v41_browser_merchant", email="v41-merchant@example.invalid", password="x" * 12, is_active=True,
        )
        StoreMembership.objects.create(
            user=self.merchant, store=self.store,
            role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.draft = layout_service.get_or_create_draft(self.store, user=self.merchant)

    def _login_cookie(self, user, host):
        c = Client(HTTP_HOST=host)
        c.force_login(user)
        return c.cookies["sessionid"].value

    def test_v41_per_breakpoint_resize_atomic_save_editor_tabs_and_container_flows(self):
        try:
            from playwright.sync_api import sync_playwright, expect
        except Exception as exc:
            self.skipTest(f"Playwright unavailable: {exc}")

        from apps.storefront_builder import layout_preset_registry
        from apps.storefront_builder.models import MasterCompositionTemplate
        import re

        port = self.live_server_url.rsplit(":", 1)[1]
        merchant_host = f"{self.store.admin_subdomain}.rastisi.localhost:{port}"
        platform_host = f"platformadmins.rastisi.localhost:{port}"
        merchant_cookie = self._login_cookie(self.merchant, merchant_host)
        platform_cookie = self._login_cookie(self.platform_admin, platform_host)

        prod_section = StorefrontSection.objects.filter(
            page__version=self.draft, section_key="product_section",
        ).first() or StorefrontSection.objects.create(
            page=self.draft.pages.get(page_type="home"),
            section_key="product_section",
            order=30,
            settings={"data_source": "newest", "title": "پرفروش‌ها", "item_limit": 8},
        )
        hero_section = StorefrontSection.objects.filter(
            page__version=self.draft, section_key="hero_banner",
        ).first() or StorefrontSection.objects.create(
            page=self.draft.pages.get(page_type="home"),
            section_key="hero_banner",
            order=10,
            settings={"hero_style": "slider"},
        )
        # Create Master registered preset template via platform endpoint
        pc = Client(HTTP_HOST=platform_host)
        pc.force_login(self.platform_admin)
        m_resp = pc.post(
            "/template-factory/studio/master/",
            data=json.dumps({
                "action": "from_registered",
                "registered_preset": {"key": "clean_minimal", "version": "1"},
            }),
            content_type="application/json",
        )
        self.assertEqual(m_resp.status_code, 200, m_resp.content)
        master_tpl = MasterCompositionTemplate.objects.get(pk=m_resp.json()["id"])
        preview_html = pc.get("/template-factory/studio/master/", {"canvas": master_tpl.pk, "page": "home"}).content.decode("utf-8")
        m_slot = re.search(r'data-master-section="([^"]+)"', preview_html)
        self.assertIsNotNone(m_slot)
        master_slot = m_slot.group(1)

        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # === PART A: CUSTOMER STUDIO ===
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                ctx.add_cookies([{"name": "sessionid", "value": merchant_cookie, "domain": f"{self.store.admin_subdomain}.rastisi.localhost", "path": "/"}])
                page = ctx.new_page()
                page.goto(f"http://{merchant_host}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")

                # 1. Verify Simple mode hides Layout & Size tab, Pro mode shows it with accurate min-height wording (NO "Fixed")
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{prod_section.pk}"]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=15000)
                simple_tabs = page.locator('#elementEditorTabs [role="tab"]').all_inner_texts()
                self.assertNotIn("چیدمان و ابعاد", simple_tabs)
                page.click("#closeElementEditor")

                # Switch to Pro mode
                page.click("#modeProBtn")
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=15000)
                pro_tabs = page.locator('#elementEditorTabs [role="tab"]')
                tab_texts = pro_tabs.all_inner_texts()
                self.assertIn("محتوا", tab_texts)
                self.assertIn("چیدمان و ابعاد", tab_texts)

                # RTL keyboard navigation across tabs
                first_tab = pro_tabs.first
                first_tab.focus()
                page.keyboard.press("ArrowLeft")
                self.assertEqual(pro_tabs.nth(1).get_attribute("aria-selected"), "true")
                page.keyboard.press("ArrowRight")
                self.assertEqual(pro_tabs.first.get_attribute("aria-selected"), "true")

                # Click Layout & Size tab and verify accurate min-height labels (NO "Fixed")
                page.get_by_role("tab", name="چیدمان و ابعاد", exact=True).click()
                size_pane_text = page.locator("#inspectorBody").inner_text()
                self.assertNotIn("Fixed", size_pane_text)
                self.assertIn("حداقل ارتفاع (Min-Height px)", size_pane_text)
                self.assertIn("دسکتاپ", size_pane_text)

                # Validation check: out-of-range min-height does not submit
                page.get_by_label("حالت ارتفاع", exact=True).select_option("min")
                page.get_by_label("حداقل ارتفاع (۴۰ تا ۱۶۰۰ px)", exact=True).fill("5000")
                page.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
                self.assertTrue(page.locator("#elementEditor").evaluate("el => el.classList.contains('open')"))

                # 2. Atomic combined save: content (item_limit=6) + desktop resize (min_height=440, width_pct=80)
                page.get_by_label("حداقل ارتفاع (۴۰ تا ۱۶۰۰ px)", exact=True).fill("440")
                page.get_by_label("حالت عرض", exact=True).select_option("percent")
                page.get_by_label("عرض بخش (۳۰ تا ۱۰۰٪)", exact=True).fill("80")
                page.get_by_role("tab", name="محتوا", exact=True).click()
                page.get_by_label("عنوان بخش", exact=True).fill("کالکشن ویژه V4.1")
                rev_before = self.draft.edit_revision
                with page.expect_response(lambda r: r.request.method == "POST" and "/mutate/" in r.url) as atomic_res:
                    page.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
                self.assertTrue(atomic_res.value.ok, atomic_res.value.text())
                expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"), timeout=15000)

                self.draft.refresh_from_db()
                prod_section.refresh_from_db()
                self.assertEqual(self.draft.edit_revision, rev_before + 1)
                self.assertEqual(prod_section.settings["title"], "کالکشن ویژه V4.1")
                self.assertEqual(prod_section.settings["design"]["min_height"], 440)
                self.assertEqual(prod_section.settings["design"]["width_pct"], 80)

                # Single Undo reverts BOTH content and dimensions; Redo restores BOTH
                with page.expect_navigation():
                    page.click("#btnUndo")
                page.wait_for_load_state("networkidle")
                prod_section.refresh_from_db()
                self.assertNotEqual(prod_section.settings.get("title"), "کالکشن ویژه V4.1")
                self.assertNotEqual(prod_section.settings.get("design", {}).get("min_height"), 440)
                with page.expect_navigation():
                    page.click("#btnRedo")
                page.wait_for_load_state("networkidle")
                prod_section.refresh_from_db()
                self.assertEqual(prod_section.settings["title"], "کالکشن ویژه V4.1")
                self.assertEqual(prod_section.settings["design"]["min_height"], 440)
                self.assertEqual(prod_section.settings["design"]["width_pct"], 80)

                # 3. Switch to Mobile (390) and resize independently via Pro numeric controls
                page.locator("#deviceSelect").select_option("390")
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{prod_section.pk}"]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=15000)
                page.get_by_role("tab", name="چیدمان و ابعاد", exact=True).click()
                self.assertIn("موبایل", page.locator("#inspectorBody").inner_text())
                page.get_by_label("حالت ارتفاع", exact=True).select_option("min")
                page.get_by_label("حداقل ارتفاع (۴۰ تا ۱۶۰۰ px)", exact=True).fill("620")
                page.get_by_label("حالت عرض", exact=True).select_option("percent")
                page.get_by_label("عرض بخش (۳۰ تا ۱۰۰٪)", exact=True).fill("70")
                with page.expect_response(lambda r: r.request.method == "POST" and "/mutate/" in r.url) as mob_res:
                    page.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
                self.assertTrue(mob_res.value.ok, mob_res.value.text())
                expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"), timeout=15000)

                prod_section.refresh_from_db()
                self.assertEqual(prod_section.settings["design"]["min_height"], 440)
                self.assertEqual(prod_section.settings["design"]["width_pct"], 80)
                self.assertEqual(prod_section.settings["design"]["min_height_mobile"], 620)
                self.assertEqual(prod_section.settings["design"]["width_pct_mobile"], 70)

                # Verify real DOM getBoundingClientRect() on mobile vs desktop + reload persistence
                page.reload(wait_until="networkidle")
                page.locator("#deviceSelect").select_option("390")
                page.wait_for_function("() => { const f = document.querySelector('#canvasRoot iframe'); return f && f.contentWindow && f.contentWindow.innerWidth <= 767; }", timeout=10000)
                frame = page.frame_locator("#canvasRoot iframe")
                sec_loc = frame.locator(f'[data-section-id="{prod_section.pk}"]')
                sec_loc.wait_for(state="visible", timeout=15000)
                mob_rect = sec_loc.evaluate("el => { const r = el.getBoundingClientRect(); return {w: Math.round(r.width), h: Math.round(r.height)}; }")
                self.assertGreaterEqual(mob_rect["h"], 615)
                self.assertLessEqual(mob_rect["w"], 300)

                page.locator("#deviceSelect").select_option("1440")
                page.wait_for_function("() => { const f = document.querySelector('#canvasRoot iframe'); return f && f.contentWindow && f.contentWindow.innerWidth >= 1024; }", timeout=10000)
                desk_rect = sec_loc.evaluate("el => { const r = el.getBoundingClientRect(); return {w: Math.round(r.width), h: Math.round(r.height)}; }")
                self.assertGreaterEqual(desk_rect["h"], 435)
                self.assertGreater(desk_rect["w"], 750)
                self.assertGreater(desk_rect["w"], mob_rect["w"] * 2.5)

                # 4. Drag handle Escape cancel restores dimensions with zero mutation
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{prod_section.pk}"]').click()
                handle_s = page.locator('#selectionHud [data-handle="s"]')
                expect(handle_s).to_be_visible()
                hb = handle_s.bounding_box()
                page.mouse.move(hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2)
                page.mouse.down()
                page.mouse.move(hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2 + 120, steps=4)
                page.keyboard.press("Escape")
                page.mouse.up()
                prod_section.refresh_from_db()
                self.assertEqual(prod_section.settings["design"]["min_height"], 440)

                # 5. Second commercial section (hero_banner) in #elementEditor: tabs + save & reopen
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{hero_section.pk}"]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=15000)
                hero_tabs = page.locator('#elementEditorTabs [role="tab"]').all_inner_texts()
                self.assertGreaterEqual(len(hero_tabs), 3)
                page.get_by_role("tab", name="طراحی", exact=True).click()
                page.get_by_label("نوع پس‌زمینه", exact=True).select_option("color")
                page.get_by_label("رنگ پس‌زمینه", exact=True).fill("#223344")
                with page.expect_navigation():
                    page.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
                page.wait_for_load_state("networkidle")
                hero_section.refresh_from_db()
                self.assertEqual(hero_section.settings["background"]["color"], "#223344")

                # 6. V41-02: New add/cell/nested-container flow without .sfb-cell-add-more
                page.click("#modeProBtn")
                page.locator('[data-rail="elements"]').click()
                with page.expect_navigation():
                    page.locator("#leftPanelBody").get_by_role("button", name="کانتینر", exact=True).click()
                self.draft.refresh_from_db()
                region = next(iter(self.draft.composition["regions"].values()))
                root_id = region["root"]
                frame = page.frame_locator("#canvasRoot iframe")
                frame.locator(f'[data-composition-node="{root_id}"]').wait_for(state="visible", timeout=15000)
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{root_id}"]').click()
                page.locator("#hudLayout").click()
                with page.expect_response(lambda r: r.request.method == "POST" and "/mutate/" in r.url) as cols_res:
                    page.get_by_role("button", name="2 ستون", exact=True).click()
                self.assertTrue(cols_res.value.ok, cols_res.value.text())
                self.draft.refresh_from_db()
                region = next(iter(self.draft.composition["regions"].values()))
                first_cell = region["nodes"][root_id]["children"][-1]
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{first_cell}"]').click()
                expect(frame.locator(f'[data-composition-node="{first_cell}"]')).to_have_class(re.compile(r"\brs-selected\b"), timeout=10000)
                page.locator("#hudLayout").click()
                with page.expect_response(lambda r: r.request.method == "POST" and "/mutate/" in r.url) as split_res:
                    page.get_by_role("button", name="2 ردیف", exact=True).click()
                self.assertTrue(split_res.value.ok, split_res.value.text())
                page.wait_for_load_state("networkidle")
                self.draft.refresh_from_db()
                region = next(iter(self.draft.composition["regions"].values()))
                nested_id = region["nodes"][first_cell]["children"][0]
                self.assertEqual(region["nodes"][nested_id]["type"], "container")
                nested_cell = region["nodes"][nested_id]["children"][0]
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{nested_cell}"]').click()
                page.locator('[data-rail="elements"]').click()
                with page.expect_navigation():
                    page.locator("#leftPanelBody").get_by_role("button", name="دکمه", exact=True).click()
                self.draft.refresh_from_db()
                region = next(iter(self.draft.composition["regions"].values()))
                self.assertTrue(any(n.get("type") == "button" for n in region["nodes"].values()))
                self.assertEqual(frame.locator(".sfb-cell-add-more").count(), 0)
                self.assertNotIn("افزودن بخش به همین خانه", frame.locator("body").inner_text())
                ctx.close()

                # === PART B: MASTER STUDIO PER-BREAKPOINT RESIZE ===
                pctx = browser.new_context(viewport={"width": 1440, "height": 900})
                pctx.add_cookies([{"name": "sessionid", "value": platform_cookie, "domain": "platformadmins.rastisi.localhost", "path": "/"}])
                ppage = pctx.new_page()
                ppage.goto(f"http://{platform_host}/template-factory/studio/?master={master_tpl.pk}", wait_until="networkidle")
                pframe = ppage.frame_locator("#canvasRoot iframe")
                m_sec = pframe.locator(f'[data-master-section="{master_slot}"]')
                m_sec.wait_for(state="attached", timeout=15000)
                ppage.locator('[data-rail="layers"]').click()
                ppage.locator(f'#leftPanelBody [data-v4-layer="{master_slot}"]').click()
                ppage.locator("#hudEdit").click()
                ppage.wait_for_selector("#elementEditor.open", timeout=15000)
                ppage.get_by_role("tab", name="چیدمان و ابعاد", exact=True).click()
                ppage.get_by_label("حالت ارتفاع", exact=True).select_option("min")
                ppage.get_by_label("حداقل ارتفاع (۴۰ تا ۱۶۰۰ px)", exact=True).fill("400")
                with ppage.expect_response(lambda r: r.request.method == "POST" and "/master/" in r.url) as m_desk_res:
                    ppage.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
                self.assertTrue(m_desk_res.value.ok, m_desk_res.value.text())
                expect(ppage.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"), timeout=15000)

                # Switch Master Studio to mobile (390) and set mobile min_height=580
                ppage.locator("#deviceSelect").select_option("390")
                ppage.wait_for_function("() => { const f = document.querySelector('#canvasRoot iframe'); return f && f.contentWindow && f.contentWindow.innerWidth <= 767; }", timeout=10000)
                ppage.locator('[data-rail="layers"]').click()
                ppage.locator(f'#leftPanelBody [data-v4-layer="{master_slot}"]').click()
                ppage.locator("#hudEdit").click()
                ppage.wait_for_selector("#elementEditor.open", timeout=15000)
                ppage.get_by_role("tab", name="چیدمان و ابعاد", exact=True).click()
                ppage.get_by_label("حالت ارتفاع", exact=True).select_option("min")
                ppage.get_by_label("حداقل ارتفاع (۴۰ تا ۱۶۰۰ px)", exact=True).fill("580")
                with ppage.expect_response(lambda r: r.request.method == "POST" and "/master/" in r.url) as m_mob_res:
                    ppage.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
                self.assertTrue(m_mob_res.value.ok, m_mob_res.value.text())
                expect(ppage.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"), timeout=15000)

                master_tpl.refresh_from_db()
                ov = master_tpl.draft["registered_sections"][master_slot]
                self.assertEqual(ov["design"]["min_height"], 400)
                self.assertEqual(ov["design"]["min_height_mobile"], 580)
                m_mob_h = m_sec.evaluate("el => Math.round(el.getBoundingClientRect().height)")
                self.assertGreaterEqual(m_mob_h, 575)
                pctx.close()
            finally:
                browser.close()
