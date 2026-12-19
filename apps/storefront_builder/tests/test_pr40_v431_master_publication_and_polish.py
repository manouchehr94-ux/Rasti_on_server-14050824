"""PR #40 V4.3.1 Publication Repair & Polish Acceptance Tests.

Covers:
1. V43-08: Master Gallery publication of registered structural presets (clean_minimal:v1,
   QA-V4.2-Master) with section-anchored containers (before_section:clean_minimal:v1:home:1),
   security/negative rejections with actionable Persian error messages, and full anchor
   remapping on Customer install.
2. Real Chromium + Django E2E:
   Master Draft -> Preview -> Publish -> Template Gallery -> Install in Customer Studio ->
   Customer Preview -> Local Storefront Publish, plus isolation (Master draft edits don't
   mutate published release; Customer edits don't affect Master or other stores).
3. Nested parent cell label vs bottom row 0px visual overlap check.
4. Mobile 360 and Mobile 390 shared `mobile` breakpoint settings check (independent from
   Desktop 1440 and Tablet 768).
"""

import os
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code
from apps.storefront_builder.models import (
    MasterCompositionRelease,
    MasterCompositionTemplate,
    StorefrontSection,
)
from apps.storefront_builder.services import layout_service


def _make_store_with_owner(slug, user):
    store = Store.objects.create(
        name=slug,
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
    StoreDomain.objects.create(
        store=store,
        hostname=f"{slug}.localhost",
        is_primary=True,
        verification_status=StoreDomain.VerificationStatus.VERIFIED,
        verified_at=timezone.now(),
    )
    return store


def _make_region(rid, placement, order, label_text):
    root_id = str(uuid4())
    cell_id = str(uuid4())
    txt_id = str(uuid4())
    return {
        "placement": placement,
        "order": order,
        "root": root_id,
        "nodes": {
            root_id: {
                "type": "container",
                "layout": {"axis": "inline", "tracks": [{"cell": cell_id, "weight": 10000}]},
                "children": [cell_id],
            },
            cell_id: {"type": "cell", "children": [txt_id]},
            txt_id: {"type": "text", "props": {"text": label_text}},
        },
    }


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost", "127.0.0.1"])
class PR40V431PublicationContractAndIsolationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="v431-owner", is_staff=True, is_superuser=True,
        )
        self.store_a = _make_store_with_owner("v431-store-a", self.user)
        self.store_b = _make_store_with_owner("v431-store-b", self.user)
        self.master_client = Client(HTTP_HOST="platformadmins.rastisi.localhost")
        self.master_client.force_login(self.user)
        self.client_a = Client(HTTP_HOST=f"{self.store_a.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        self.client_a.force_login(self.user)
        self.client_b = Client(HTTP_HOST=f"{self.store_b.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        self.client_b.force_login(self.user)
        self.master_url = "/template-factory/studio/master/"

    def test_v431_registered_preset_publish_validation_persian_errors_and_isolation(self):
        # 1. Invalid preset / invalid version must still be rejected with Persian message
        for bad_ref in ({"key": "nonexistent_preset", "version": "1"}, {"key": "clean_minimal", "version": "99"}):
            resp = self.master_client.post(
                self.master_url,
                {"action": "from_registered", "registered_preset": bad_ref, "name": "Bad"},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 400)
            body = resp.json()
            self.assertEqual(body["error"], "unknown_registered_preset")
            self.assertTrue(body.get("message") and "رجیستری" in body["message"], body)

        # 2. Create QA-V4.2-Master on clean_minimal:v1
        created = self.master_client.post(
            self.master_url,
            {
                "action": "from_registered",
                "registered_preset": {"key": "clean_minimal", "version": "1"},
                "name": "QA-V4.2-Master",
            },
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 200, created.content)
        tpl = MasterCompositionTemplate.objects.get(pk=created.json()["id"])

        # 3. Unplaced container must be rejected with specific error & Persian message (NOT invalid_master_change)
        r_unplaced = str(uuid4())
        tpl.draft = {"schema_version": 1, "regions": {r_unplaced: _make_region(r_unplaced, "unplaced", 0, "بی‌جا")}}
        tpl.save(update_fields=["draft"])
        bad_pub = self.master_client.post(
            self.master_url,
            {"action": "publish", "id": tpl.pk, "revision": tpl.revision, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(bad_pub.status_code, 400)
        bad_body = bad_pub.json()
        self.assertEqual(bad_body["error"], "unplaced_region")
        self.assertNotEqual(bad_body["error"], "invalid_master_change")
        self.assertIn("جایگاه", bad_body.get("message", ""))

        # 4. Nonexistent section anchor must be rejected with unknown_section_anchor & Persian message
        r_bad_anchor = str(uuid4())
        tpl.draft = {
            "schema_version": 1,
            "regions": {r_bad_anchor: _make_region(r_bad_anchor, "before_section:clean_minimal:v1:home:999", 0, "لنگر غلط")},
        }
        tpl.save(update_fields=["draft"])
        bad_anchor_pub = self.master_client.post(
            self.master_url,
            {"action": "publish", "id": tpl.pk, "revision": tpl.revision, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(bad_anchor_pub.status_code, 400)
        self.assertEqual(bad_anchor_pub.json()["error"], "unknown_section_anchor")
        self.assertIn("لنگر", bad_anchor_pub.json().get("message", ""))

        # 5. Valid clean_minimal:v1 with before_section & after_section anchors publishes to Gallery cleanly
        r_before = str(uuid4())
        r_after = str(uuid4())
        tpl.draft = {
            "schema_version": 1,
            "regions": {
                r_before: _make_region(r_before, "before_section:clean_minimal:v1:home:1", 0, "بنر-قبل-بخش-یک-V431"),
                r_after: _make_region(r_after, "after_section:clean_minimal:v1:home:1", 0, "بنر-بعد-بخش-یک-V431"),
            },
        }
        tpl.save(update_fields=["draft"])
        pub = self.master_client.post(
            self.master_url,
            {"action": "publish", "id": tpl.pk, "revision": tpl.revision, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub.status_code, 200, pub.content)
        release = MasterCompositionRelease.objects.get(template=tpl, number=1, gallery_visible=True)
        release_snapshot = dict(release.document)

        # 6. Install into Customer Store A (with install_and_publish=True) -> verify anchor remapping & published order
        draft_a = layout_service.get_or_create_draft(self.store_a, user=self.user)
        gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])
        inst_a = self.client_a.post(
            gallery_url,
            {
                "draft_id": draft_a.pk,
                "base_revision": draft_a.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "install_and_publish": True,
            },
            content_type="application/json",
        )
        self.assertEqual(inst_a.status_code, 200, inst_a.content)
        draft_a.refresh_from_db()
        sec1_a = StorefrontSection.objects.get(page__version=draft_a, template_slot_key="clean_minimal:v1:home:1")
        self.assertEqual(draft_a.composition["regions"][r_before]["placement"], f"before_section:{sec1_a.stable_id}")
        self.assertEqual(draft_a.composition["regions"][r_after]["placement"], f"after_section:{sec1_a.stable_id}")

        # Customer Store A published homepage renders Container Before < Section 1 < Container After
        public_a = Client(HTTP_HOST=f"{self.store_a.slug}.localhost")
        home_a = public_a.get("/")
        self.assertEqual(home_a.status_code, 200)
        html_a = home_a.content.decode("utf-8")
        self.assertIn("بنر-قبل-بخش-یک-V431", html_a)
        self.assertIn("بنر-بعد-بخش-یک-V431", html_a)
        self.assertLess(html_a.index("بنر-قبل-بخش-یک-V431"), html_a.index("بنر-بعد-بخش-یک-V431"))

        # 7. Editing Master Draft does NOT mutate the published Release #1
        tpl.refresh_from_db()
        r_new = str(uuid4())
        tpl.draft = {
            **tpl.draft,
            "regions": {**tpl.draft["regions"], r_new: _make_region(r_new, "home_end", 0, "تغییر-پیش‌نویس-بعدی")},
        }
        tpl.save(update_fields=["draft"])
        release.refresh_from_db()
        self.assertEqual(release.document, release_snapshot)
        self.assertNotIn(r_new, release.document["regions"])

        # 8. Install into Store B -> mutate Store A -> Master, Release, and Store B are unaffected (tenant isolation)
        draft_b = layout_service.get_or_create_draft(self.store_b, user=self.user)
        inst_b = self.client_b.post(
            gallery_url,
            {
                "draft_id": draft_b.pk,
                "base_revision": draft_b.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
            },
            content_type="application/json",
        )
        self.assertEqual(inst_b.status_code, 200, inst_b.content)
        draft_b.refresh_from_db()
        sec1_b = StorefrontSection.objects.get(page__version=draft_b, template_slot_key="clean_minimal:v1:home:1")
        self.assertNotEqual(sec1_a.stable_id, sec1_b.stable_id)
        self.assertEqual(draft_b.composition["regions"][r_before]["placement"], f"before_section:{sec1_b.stable_id}")

        # Mutate Store A composition
        draft_a.composition["regions"][r_before]["placement"] = "home_end"
        draft_a.save(update_fields=["composition"])
        draft_b.refresh_from_db()
        release.refresh_from_db()
        tpl.refresh_from_db()
        self.assertEqual(draft_b.composition["regions"][r_before]["placement"], f"before_section:{sec1_b.stable_id}")
        self.assertEqual(release.document["regions"][r_before]["placement"], "before_section:clean_minimal:v1:home:1")
        self.assertEqual(tpl.draft["regions"][r_before]["placement"], "before_section:clean_minimal:v1:home:1")


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost", "127.0.0.1"])
@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "browser test is opt-in: SFB_BROWSER_TESTS=1")
class PR40V431BrowserE2ETests(StaticLiveServerTestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="v431-browser-owner", password="pw", is_staff=True, is_superuser=True,
        )
        self.store = _make_store_with_owner("v431-shop", self.user)
        self.port = self.live_server_url.rsplit(":", 1)[1]
        self.master_base = f"http://platformadmins.rastisi.localhost:{self.port}"
        self.customer_base = f"http://{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}:{self.port}"
        self.public_base = f"http://{self.store.slug}.localhost:{self.port}"

    def _login_context(self, browser, host):
        client = Client(HTTP_HOST=host)
        client.force_login(self.user)
        sessionid = client.cookies["sessionid"].value
        context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
        context.add_cookies([{"name": "sessionid", "value": sessionid, "domain": host, "path": "/"}])
        return context

    def _wait_canvas_ready(self, page):
        page.wait_for_function(
            """() => {
                const app = document.getElementById('app');
                const toolbar = document.querySelector('.hud-toolbar');
                const status = document.getElementById('storageQuotaInfo');
                const f = document.querySelector('#canvasRoot iframe');
                return !!(
                    (!app || !app.inert)
                    && (!toolbar || !toolbar.inert)
                    && (!status || status.textContent !== 'در حال ذخیره…')
                    && f && f.contentDocument && f.contentDocument.readyState === 'complete'
                    && f.contentDocument.querySelector('[data-v4-draft]')
                );
            }""",
            timeout=25000,
        )

    def _wait_mutation(self, page, fn):
        with page.expect_response(lambda r: r.request.method == "POST" and r.status == 200, timeout=25000):
            fn()
        self._wait_canvas_ready(page)

    def _viewport_point(self, page, selector, rx=0.5, ry=0.5):
        page.wait_for_function(
            """(sel) => {
                const f = document.querySelector('#canvasRoot iframe');
                return !!(f && f.contentDocument && f.contentDocument.readyState === 'complete' && f.contentDocument.querySelector(sel));
            }""",
            arg=selector,
            timeout=15000,
        )
        pt = page.evaluate(
            """([sel, rx, ry]) => {
                const frame = document.querySelector('#canvasRoot iframe');
                const el = frame.contentDocument.querySelector(sel);
                if (!el) return null;
                const vp = document.getElementById('canvasViewport');
                if (vp) {
                    const fRect0 = frame.getBoundingClientRect();
                    const scaleY0 = fRect0.height / frame.offsetHeight;
                    const r0 = el.getBoundingClientRect();
                    const absY = fRect0.top - vp.getBoundingClientRect().top + vp.scrollTop + (r0.top + r0.height * ry) * scaleY0;
                    vp.scrollTop = Math.max(0, absY - vp.clientHeight * 0.5);
                }
                const fRect = frame.getBoundingClientRect();
                const scaleX = fRect.width / frame.offsetWidth;
                const scaleY = fRect.height / frame.offsetHeight;
                const r = el.getBoundingClientRect();
                return {x: fRect.x + (r.left + r.width * rx) * scaleX, y: fRect.y + (r.top + r.height * ry) * scaleY};
            }""",
            [selector, rx, ry],
        )
        self.assertIsNotNone(pt, f"Missing canvas selector: {selector}")
        return pt

    def test_v431_browser_e2e_publish_install_nested_overlap_and_mobile_360_390(self):
        from playwright.sync_api import expect, sync_playwright

        # Prepare QA-V4.2-Master on clean_minimal:v1 with container at before_section:clean_minimal:v1:home:1
        mc = Client(HTTP_HOST="platformadmins.rastisi.localhost")
        mc.force_login(self.user)
        created = mc.post(
            "/template-factory/studio/master/",
            {
                "action": "from_registered",
                "registered_preset": {"key": "clean_minimal", "version": "1"},
                "name": "QA-V4.2-Master",
            },
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 200)
        tpl = MasterCompositionTemplate.objects.get(pk=created.json()["id"])
        rid = str(uuid4())
        tpl.draft = {
            "schema_version": 1,
            "regions": {rid: _make_region(rid, "before_section:clean_minimal:v1:home:1", 0, "کانتینر-اختصاصی-مستر-V431")},
        }
        tpl.save(update_fields=["draft"])

        shot_dir = Path(os.environ.get("V431_SHOT_DIR", "")) if os.environ.get("V431_SHOT_DIR") else None
        if shot_dir:
            shot_dir.mkdir(parents=True, exist_ok=True)

        console_errors, page_errors = [], []
        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # === PART A: Master Studio -> Preview -> Publish to Gallery in real Chromium ===
            m_ctx = self._login_context(browser, "platformadmins.rastisi.localhost")
            m_page = m_ctx.new_page()
            m_page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            m_page.on("pageerror", lambda e: page_errors.append(str(e)))
            m_page.goto(f"{self.master_base}/template-factory/studio/?master={tpl.pk}", wait_until="networkidle")
            if m_page.locator("#modeProBtn").count() > 0:
                m_page.locator("#modeProBtn").click()
            self._wait_canvas_ready(m_page)
            if shot_dir:
                m_page.screenshot(path=str(shot_dir / "v431_01_master_draft_clean_minimal.png"))

            # Master Preview HTTP 200 with container before section 1
            prev_resp = mc.get("/template-factory/studio/master/", {"preview": tpl.pk, "page": "home"})
            self.assertEqual(prev_resp.status_code, 200)
            self.assertIn("کانتینر-اختصاصی-مستر-V431", prev_resp.content.decode("utf-8"))

            # Publish from Master Studio UI (Meta rail -> انتشار نسخه جدید در گالری عمومی -> تأیید انتشار نسخه)
            m_page.locator("#railBtnMeta").click()
            pub_btn = m_page.get_by_role("button", name="انتشار نسخه جدید در گالری عمومی")
            expect(pub_btn).to_be_visible(timeout=15000)
            pub_btn.click()
            with m_page.expect_response(
                lambda r: "/template-factory/studio/master/" in r.url and r.request.method == "POST" and r.status == 200,
                timeout=25000,
            ):
                m_page.get_by_role("button", name="تأیید انتشار نسخه").click()
            m_page.wait_for_timeout(400)
            if shot_dir:
                m_page.screenshot(path=str(shot_dir / "v431_02_master_published_to_gallery.png"))
            m_ctx.close()

            release = MasterCompositionRelease.objects.get(template=tpl, number=1, gallery_visible=True)

            # === PART B: Customer Studio -> Install from Gallery -> Customer Preview -> Published Storefront ===
            c_ctx = self._login_context(browser, f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
            c_page = c_ctx.new_page()
            c_page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            c_page.on("pageerror", lambda e: page_errors.append(str(e)))
            c_page.goto(f"{self.customer_base}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
            if c_page.locator("#modeProBtn").count() > 0:
                c_page.locator("#modeProBtn").click()
            self._wait_canvas_ready(c_page)

            # Install published Master release into Customer Studio via Gallery endpoint (with install_and_publish=True)
            cc = Client(HTTP_HOST=f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
            cc.force_login(self.user)
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])
            inst = cc.post(
                gallery_url,
                {
                    "draft_id": draft.pk,
                    "base_revision": draft.edit_revision,
                    "confirm_replace": True,
                    "replace_composition": True,
                    "install_and_publish": True,
                },
                content_type="application/json",
            )
            self.assertEqual(inst.status_code, 200, inst.content)

            # Reload Customer Studio and verify installed container sits BEFORE commercial section 1
            c_page.reload(wait_until="networkidle")
            self._wait_canvas_ready(c_page)
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            sec1 = StorefrontSection.objects.get(page__version=draft, template_slot_key="clean_minimal:v1:home:1")
            self.assertEqual(draft.composition["regions"][rid]["placement"], f"before_section:{sec1.stable_id}")
            order_ok = c_page.evaluate(
                """([rid, secId]) => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    const reg = doc.querySelector('[data-composition-region="' + CSS.escape(rid) + '"]');
                    const sec = doc.querySelector('[data-section-id="' + CSS.escape(String(secId)) + '"]');
                    if (!reg || !sec) return false;
                    return !!(reg.compareDocumentPosition(sec) & Node.DOCUMENT_POSITION_FOLLOWING);
                }""",
                [rid, sec1.pk],
            )
            self.assertTrue(order_ok, "Installed container must render BEFORE commercial section 1 in Customer Studio")
            if shot_dir:
                c_page.screenshot(path=str(shot_dir / "v431_03_customer_studio_after_gallery_install.png"))

            # Verify Published Storefront in real Chromium!
            pub_page = browser.new_page(viewport={"width": 1440, "height": 900})
            pub_page.goto(f"{self.public_base}/", wait_until="networkidle")
            self.assertIn("کانتینر-اختصاصی-مستر-V431", pub_page.content())
            if shot_dir:
                pub_page.screenshot(path=str(shot_dir / "v431_04_customer_published_storefront.png"))
            pub_page.close()

            # === PART C: Parent cell label vs nested bottom row 0px visual overlap ===
            root_id = draft.composition["regions"][rid]["root"]
            pt_root = self._viewport_point(c_page, f'[data-composition-node="{root_id}"] > [data-v4-container-select]')
            c_page.mouse.click(pt_root["x"], pt_root["y"])
            c_page.locator("#hudLayout").click()
            self._wait_mutation(c_page, lambda: c_page.get_by_role("button", name="2 ستون").click())
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            right_cell, left_cell = draft.composition["regions"][rid]["nodes"][root_id]["children"]
            pt_left = self._viewport_point(c_page, f'[data-composition-node="{left_cell}"]')
            c_page.mouse.click(pt_left["x"], pt_left["y"])
            c_page.locator("#hudLayout").click()
            self._wait_mutation(c_page, lambda: c_page.get_by_role("button", name="2 ردیف").click())
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            nested_id = draft.composition["regions"][rid]["nodes"][left_cell]["children"][0]
            _inner_top, inner_bottom = draft.composition["regions"][rid]["nodes"][nested_id]["children"]

            c_page.wait_for_function(
                """(bid) => {
                    const f = document.querySelector('#canvasRoot iframe');
                    return !!(f && f.contentDocument && f.contentDocument.readyState === 'complete'
                              && f.contentDocument.querySelector('[data-composition-node="' + CSS.escape(bid) + '"]'));
                }""",
                arg=inner_bottom,
                timeout=15000,
            )
            overlap_info = c_page.evaluate(
                """([parentCellId, bottomRowId]) => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    const pBadge = doc.querySelector('[data-composition-node="' + CSS.escape(parentCellId) + '"] > [data-v42-cell-select]');
                    const bRow = doc.querySelector('[data-composition-node="' + CSS.escape(bottomRowId) + '"]');
                    const bBadge = bRow ? bRow.querySelector(':scope > [data-v42-cell-select]') : null;
                    if (!pBadge || !bRow) return null;
                    const r1 = pBadge.getBoundingClientRect();
                    const r2 = bRow.getBoundingClientRect();
                    const r3 = bBadge ? bBadge.getBoundingClientRect() : null;
                    const area = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) *
                                           Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
                    return {
                        overlapWithBottomRow: area(r1, r2),
                        overlapWithBottomBadge: r3 ? area(r1, r3) : 0,
                    };
                }""",
                [left_cell, inner_bottom],
            )
            self.assertIsNotNone(overlap_info)
            self.assertEqual(overlap_info["overlapWithBottomRow"], 0, f"Parent cell badge overlapped bottom row: {overlap_info}")
            self.assertEqual(overlap_info["overlapWithBottomBadge"], 0, f"Parent cell badge overlapped bottom badge: {overlap_info}")
            if shot_dir:
                c_page.screenshot(path=str(shot_dir / "v431_05_nested_parent_label_zero_overlap.png"))

            # === PART D: Mobile 360 and Mobile 390 share the exact same `mobile` breakpoint settings ===
            txt_id = draft.composition["regions"][rid]["nodes"][right_cell]["children"][0]
            pt_txt = self._viewport_point(c_page, f'[data-composition-node="{txt_id}"]')
            c_page.mouse.click(pt_txt["x"], pt_txt["y"])
            c_page.locator("#hudEdit").click()
            c_page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت").click()
            # Set base (1440) = start:right, tablet (768) = center:center, mobile (390) = end:left
            self._wait_mutation(c_page, lambda: c_page.locator('[data-v43-self-pos="start:right"]').click())
            c_page.locator("#deviceSelect").select_option("768")
            self._wait_mutation(c_page, lambda: c_page.locator('[data-v43-self-pos="center:center"]').click())
            c_page.locator("#deviceSelect").select_option("390")
            self._wait_mutation(c_page, lambda: c_page.locator('[data-v43-self-pos="end:left"]').click())

            # Switch to 360 -> edit to start:center -> must update the SAME `mobile` override (shared with 390), leaving base & tablet untouched
            c_page.locator("#deviceSelect").select_option("360")
            self._wait_mutation(c_page, lambda: c_page.locator('[data-v43-self-pos="start:center"]').click())
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            node = draft.composition["regions"][rid]["nodes"][txt_id]
            self.assertEqual(node["style"]["self_inline_align"], "right")
            self.assertEqual(node["overrides"]["tablet"]["style"]["self_inline_align"], "center")
            self.assertEqual(node["overrides"]["mobile"]["style"]["self_inline_align"], "center")
            self.assertEqual(node["overrides"]["mobile"]["style"]["self_block_align"], "start")

            # Switch back to 390 -> active button reflects `start:center` (shared with 360)
            c_page.locator("#deviceSelect").select_option("390")
            c_page.wait_for_timeout(200)
            expect(c_page.locator('[data-v43-self-pos="start:center"]')).to_have_attribute("aria-pressed", "true")

            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
            c_ctx.close()
            browser.close()
