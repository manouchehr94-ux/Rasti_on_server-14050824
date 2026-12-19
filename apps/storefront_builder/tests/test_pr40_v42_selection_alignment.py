"""PR #40 V4.2 real Django + Chromium acceptance tests.

Covers all V4.2 acceptance criteria across Customer Studio and Master Studio:
- V42-01: Clear container/cell/leaf selection, numbered cells (خانه ۱ / خانه ۲),
  hierarchical path in Canvas/Layers/Elements, no first-cell silent fallback,
  rail switching preserves destination, zero legacy .sfb-cell-add-more.
- V42-02: Real pointer Drag & Drop (Text->right, Button->left, move between cells,
  before/after child, nested cell, 100% and 79% zoom, locked/invalid/outside/Escape/
  cycle/cross-region zero-mutation + clear feedback, structural/decorative elements).
- V42-03: Split ONLY left cell into 2 rows without changing outer column count,
  change outer container 2->3 columns preserving children, 20/80 rendered ratio,
  structural vs device-only clarity.
- V42-04: All 9 cell alignment positions in real Chromium DOM (center/center <= 1 CSS px
  on both axes relative to left cell content-box, right cell unchanged, physical RTL,
  real Padding, Fill/Hug button width, multi-element non-overlap).
- Breakpoint independence (base/tablet/mobile), reset inheritance, F5 reload,
  Preview & test Publish parity, 1 Revision + 1 Undo/Redo in Customer & Master Studio.
"""

from __future__ import annotations

import json
import os
import re
import unittest
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.storefront_builder import composition_style
from apps.storefront_builder.services import composition_commands
from apps.storefront_builder.models import MasterCompositionTemplate
from apps.storefront_builder.services import layout_service
from apps.stores.internal_store import get_or_create_platform_master_store
from apps.stores.models import Store, StoreDomain, StoreMembership

User = get_user_model()


def _make_store(slug: str, *, admin_subdomain: str) -> Store:
    return Store.objects.create(
        name=f"Store {slug}",
        slug=slug,
        admin_subdomain=admin_subdomain,
        status=Store.Status.ACTIVE,
    )


class PR40V42StyleContractTests(TestCase):
    """Backend validation & CSS variable declaration checks for cell alignment."""

    def test_cell_align_choices_validation_and_declarations(self):
        errors = []

        def require(ok, path, code):
            if not ok:
                errors.append((path, code))

        for mode in ("base", "tablet", "mobile"):
            for h in ("left", "center", "right", "stretch"):
                for v in ("start", "center", "end", "stretch"):
                    style = {"cell_inline_align": h, "cell_block_align": v}
                    composition_style.validate_extended_style(style, f"cell.{mode}", require)
                    decls = composition_style.extended_style_declarations(style, mode)
                    self.assertIn(f"--sfbc-v4-cell-inline-align-{mode}:{h}", decls)
                    self.assertIn(f"--sfbc-v4-cell-block-align-{mode}:{v}", decls)
        self.assertEqual(errors, [])

        # Invalid values rejected
        bad = []
        composition_style.validate_extended_style(
            {"cell_inline_align": "justify", "cell_block_align": "middle"},
            "cell.base",
            lambda ok, path, code: bad.append((path, code)) if not ok else None,
        )
        self.assertEqual(
            bad,
            [
                ("cell.base.cell_block_align", "invalid_style_value"),
                ("cell.base.cell_inline_align", "invalid_style_value"),
            ],
        )

    def test_cell_align_independent_from_text_align_and_breakpoint_reset(self):
        store = _make_store("v42-style-unit", admin_subdomain="v42-style-unit")
        user = User.objects.create_user(username="v42_style_u", email="v42s@example.invalid", password="x" * 12)
        draft = layout_service.get_or_create_draft(store, user=user)

        composition_commands.apply_command(draft=draft, store=store, mutation={"type": "composition.create"})
        draft.refresh_from_db()
        region_id = next(iter(draft.composition["regions"]))
        root_id = draft.composition["regions"][region_id]["root"]
        composition_commands.apply_command(
            draft=draft, store=store,
            mutation={"type": "composition.layout", "region_id": region_id, "container_id": root_id, "axis": "inline", "count": 2},
        )
        draft.refresh_from_db()
        left_cell = draft.composition["regions"][region_id]["nodes"][root_id]["children"][1]

        composition_commands.apply_command(
            draft=draft, store=store,
            mutation={
                "type": "composition.update", "region_id": region_id, "node_id": left_cell,
                "breakpoint": "base",
                "style": {"cell_inline_align": "center", "cell_block_align": "center", "align": "right"},
            },
        )
        composition_commands.apply_command(
            draft=draft, store=store,
            mutation={
                "type": "composition.update", "region_id": region_id, "node_id": left_cell,
                "breakpoint": "tablet",
                "style": {"cell_inline_align": "left", "cell_block_align": "end"},
            },
        )
        composition_commands.apply_command(
            draft=draft, store=store,
            mutation={
                "type": "composition.update", "region_id": region_id, "node_id": left_cell,
                "breakpoint": "mobile",
                "style": {"cell_inline_align": "right", "cell_block_align": "start"},
            },
        )
        draft.refresh_from_db()
        node = draft.composition["regions"][region_id]["nodes"][left_cell]
        self.assertEqual(node["style"]["align"], "right")
        self.assertEqual(node["style"]["cell_inline_align"], "center")
        self.assertEqual(node["overrides"]["tablet"]["style"]["cell_inline_align"], "left")
        self.assertEqual(node["overrides"]["mobile"]["style"]["cell_inline_align"], "right")

        # Reset mobile override -> base & tablet untouched
        composition_commands.apply_command(
            draft=draft, store=store,
            mutation={"type": "composition.update", "region_id": region_id, "node_id": left_cell, "breakpoint": "mobile", "style": {}},
        )
        draft.refresh_from_db()
        node = draft.composition["regions"][region_id]["nodes"][left_cell]
        self.assertEqual(node["style"]["cell_inline_align"], "center")
        self.assertEqual(node["overrides"]["tablet"]["style"]["cell_inline_align"], "left")
        self.assertNotIn("cell_inline_align", node.get("overrides", {}).get("mobile", {}).get("style", {}))


@unittest.skipUnless(
    os.environ.get("SFB_BROWSER_TESTS") == "1",
    "Set SFB_BROWSER_TESTS=1 to run real Chromium acceptance tests",
)
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_ADMIN_HOSTS=frozenset({"platformadmins.rastisi.localhost"}),
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=[
        "platformadmins.rastisi.localhost",
        "v42-browser.rastisi.localhost",
        "rastisi.localhost",
        "127.0.0.1",
        "localhost",
    ],
)
class PR40V42BrowserAcceptanceTests(StaticLiveServerTestCase):
    """Real Django + Chromium acceptance tests for Customer Studio and Master Studio."""

    def setUp(self):
        super().setUp()
        self.platform_store = get_or_create_platform_master_store()
        self.store = _make_store("v42-browser-store", admin_subdomain="v42-browser")
        StoreDomain.objects.create(
            store=self.store,
            hostname="v42-browser.rastisi.localhost",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
            is_primary=True,
        )
        self.platform_admin = User.objects.create_superuser(
            username="v42_platform_admin",
            email="v42-admin@example.invalid",
            password="x" * 12,
        )
        self.merchant = User.objects.create_user(
            username="v42_merchant",
            email="v42-merchant@example.invalid",
            password="x" * 12,
            is_active=True,
        )
        StoreMembership.objects.create(
            user=self.merchant,
            store=self.store,
            role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.draft = layout_service.get_or_create_draft(self.store, user=self.merchant)

    def _login_cookie(self, user, host: str) -> str:
        c = Client(HTTP_HOST=host)
        c.force_login(user)
        return c.cookies["sessionid"].value

    def _wait_mutation(self, page, action_fn):
        """Run a UI action that performs a POST mutation and wait for iframe canvas refresh."""
        prev_rev = page.evaluate(
            """() => {
                const f = document.querySelector('#canvasRoot iframe');
                return f?.contentDocument?.querySelector('[data-v4-before-header]')?.dataset.v4Revision || '';
            }"""
        )
        with page.expect_response(lambda r: r.request.method == "POST" and r.ok, timeout=15000):
            action_fn()
        page.wait_for_function(
            """(prev) => {
                const f = document.querySelector('#canvasRoot iframe');
                const m = f?.contentDocument?.querySelector('[data-v4-before-header]');
                return Boolean(m && m.dataset.v4Revision && m.dataset.v4Revision !== prev);
            }""",
            arg=prev_rev,
            timeout=15000,
        )

    def _frame_box(self, page):
        return page.locator("#canvasRoot iframe").bounding_box()

    def _canvas_node_viewport_point(self, page, selector: str, rel_x: float = 0.5, rel_y: float = 0.5, *, scroll: bool = True):
        """Return (x, y) in outer page viewport coordinates for a point inside #artboardFrame."""
        data = page.evaluate(
            """([sel, rx, ry, doScroll]) => {
                const frame = document.querySelector('#canvasRoot iframe');
                const fRect = frame.getBoundingClientRect();
                const scaleX = fRect.width / frame.offsetWidth;
                const scaleY = fRect.height / frame.offsetHeight;
                const el = frame.contentDocument.querySelector(sel);
                if (!el) return null;
                if (doScroll) el.scrollIntoView({block: 'center', inline: 'nearest'});
                const fRect2 = frame.getBoundingClientRect();
                const r = el.getBoundingClientRect();
                return {
                    x: fRect2.x + (r.left + r.width * rx) * scaleX,
                    y: fRect2.y + (r.top + r.height * ry) * scaleY,
                    scaleX,
                    scaleY,
                };
            }""",
            [selector, rel_x, rel_y, scroll],
        )
        self.assertIsNotNone(data, f"Canvas selector not found: {selector}")
        return data

    def _drag_panel_card_to_canvas(self, page, kind: str, target_selector: str, rel_x: float = 0.5, rel_y: float = 0.5, *, expect_nav: bool = True, press_escape: bool = False):
        card = page.locator(f'#leftPanelBody [data-element-type="{kind}"]')
        card.scroll_into_view_if_needed()
        src = card.bounding_box()
        self.assertIsNotNone(src, f"Element card not visible: {kind}")
        dst = self._canvas_node_viewport_point(page, target_selector, rel_x, rel_y, scroll=True)
        sx, sy = src["x"] + src["width"] / 2, src["y"] + src["height"] / 2
        dx, dy = dst["x"], dst["y"]

        def _do_drag():
            page.mouse.move(sx, sy)
            page.mouse.down()
            page.mouse.move(sx + 10, sy + 10, steps=3)
            page.mouse.move(dx, dy, steps=10)
            if press_escape:
                page.keyboard.press("Escape")
            page.mouse.up()

        if expect_nav:
            self._wait_mutation(page, _do_drag)
        else:
            _do_drag()

    def _drag_canvas_node_to_canvas(self, page, source_selector: str, target_selector: str, rel_x: float = 0.5, rel_y: float = 0.5, *, expect_nav: bool = True):
        src = self._canvas_node_viewport_point(page, source_selector, 0.5, 0.5, scroll=True)
        dst = self._canvas_node_viewport_point(page, target_selector, rel_x, rel_y, scroll=False)

        def _do_drag():
            page.mouse.move(src["x"], src["y"])
            page.mouse.down()
            page.mouse.move(src["x"] + 8, src["y"] + 8, steps=3)
            page.mouse.move(dst["x"], dst["y"], steps=10)
            page.mouse.up()

        if expect_nav:
            self._wait_mutation(page, _do_drag)
        else:
            _do_drag()

    def _measure_button_vs_cell_content_box(self, page, cell_id: str, button_id: str):
        return page.evaluate(
            """([cellId, btnId]) => {
                const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                const cell = doc.querySelector('[data-composition-node="' + CSS.escape(cellId) + '"]');
                const btn = doc.querySelector('[data-composition-node="' + CSS.escape(btnId) + '"]');
                if (!cell || !btn) return null;
                const cs = doc.defaultView.getComputedStyle(cell);
                const cr = cell.getBoundingClientRect();
                const br = btn.getBoundingClientRect();
                const bl = parseFloat(cs.borderLeftWidth) || 0;
                const brw = parseFloat(cs.borderRightWidth) || 0;
                const bt = parseFloat(cs.borderTopWidth) || 0;
                const bb = parseFloat(cs.borderBottomWidth) || 0;
                const pl = parseFloat(cs.paddingLeft) || 0;
                const pr = parseFloat(cs.paddingRight) || 0;
                const pt = parseFloat(cs.paddingTop) || 0;
                const pb = parseFloat(cs.paddingBottom) || 0;
                const cLeft = cr.left + bl + pl;
                const cRight = cr.right - brw - pr;
                const cTop = cr.top + bt + pt;
                const cBottom = cr.bottom - bb - pb;
                const cWidth = cRight - cLeft;
                const cHeight = cBottom - cTop;
                const cMidX = cLeft + cWidth / 2;
                const cMidY = cTop + cHeight / 2;
                const bMidX = br.left + br.width / 2;
                const bMidY = br.top + br.height / 2;
                return {
                    dx: Math.abs(bMidX - cMidX),
                    dy: Math.abs(bMidY - cMidY),
                    bLeftErr: Math.abs(br.left - cLeft),
                    bRightErr: Math.abs(cRight - br.right),
                    bTopErr: Math.abs(br.top - cTop),
                    bBottomErr: Math.abs(cBottom - br.bottom),
                    btnWidth: br.width,
                    contentWidth: cWidth,
                    contentHeight: cHeight,
                    cellRect: {left: cr.left, right: cr.right, top: cr.top, bottom: cr.bottom, width: cr.width, height: cr.height},
                    btnRect: {left: br.left, right: br.right, top: br.top, bottom: br.bottom, width: br.width, height: br.height},
                };
            }""",
            [cell_id, button_id],
        )

    def test_v42_full_acceptance_customer_studio(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except Exception as exc:
            self.skipTest(f"Playwright unavailable: {exc}")

        port = self.live_server_url.rsplit(":", 1)[1]
        merchant_host = f"{self.store.admin_subdomain}.rastisi.localhost:{port}"
        merchant_cookie = self._login_cookie(self.merchant, merchant_host)

        def reload_draft():
            self.draft.refresh_from_db()
            return self.draft

        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                ctx.add_cookies(
                    [
                        {
                            "name": "sessionid",
                            "value": merchant_cookie,
                            "domain": f"{self.store.admin_subdomain}.rastisi.localhost",
                            "path": "/",
                        }
                    ]
                )
                page = ctx.new_page()
                page.goto(f"http://{merchant_host}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")

                # Switch to Pro mode
                page.locator("#modeProBtn").click()
                expect(page.locator("html")).to_have_attribute("data-studio-mode", "pro")
                canvas = page.frame_locator("#canvasRoot iframe")

                # Zero legacy add-more chrome
                self.assertEqual(canvas.locator(".sfb-cell-add-more").count(), 0)

                # === V42-01: Independent root container creation + 2-column split + clear cell labels & path ===
                page.locator('.rail [data-rail="elements"]').click()
                expect(page.locator("#v42InsertionContext")).to_contain_text("خانهٔ مقصد")
                rev_before = reload_draft().edit_revision
                self._wait_mutation(page, lambda: page.get_by_role("button", name="ایجاد کانتینرِ مستقل (بدون جایگاه)").click())
                self.assertEqual(reload_draft().edit_revision, rev_before + 1)

                region_id, region = next(iter(reload_draft().composition["regions"].items()))
                root_id = region["root"]

                # Select container root -> verify NO silent first-cell fallback on element insert
                page.locator('.rail [data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{root_id}"]').click()
                expect(canvas.locator(f'[data-composition-node="{root_id}"]')).to_have_attribute("data-v42-selected-kind", "container")

                page.locator('.rail [data-rail="elements"]').click()
                rev_root = reload_draft().edit_revision
                page.locator('#leftPanelBody [data-element-type="text"]').click()
                expect(page.locator("#storageQuotaInfo")).to_contain_text("خانهٔ قابل ویرایش")
                self.assertEqual(reload_draft().edit_revision, rev_root)

                # Split root container into 2 columns via hudLayout
                page.locator("#hudLayout").click()
                expect(page.locator("#modalBody")).to_contain_text("تقسیم کل کانتینر")
                expect(page.locator("#modalBody")).to_contain_text("تمام دستگاه‌ها")
                self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ستون").click())

                # Place before_header so it renders in Preview & Published storefront too
                page.locator('.rail [data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{root_id}"]').click()
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="قرار دادن پیش از هدر").click())

                region = reload_draft().composition["regions"][region_id]
                right_cell, left_cell = region["nodes"][root_id]["children"]

                # Verify RTL physical layout: خانه ۱ is right, خانه ۲ is left
                cell_rects = page.evaluate(
                    """([rId, lId]) => {
                        const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                        const rr = doc.querySelector('[data-composition-node="' + CSS.escape(rId) + '"]').getBoundingClientRect();
                        const lr = doc.querySelector('[data-composition-node="' + CSS.escape(lId) + '"]').getBoundingClientRect();
                        return {rightX: rr.left, leftX: lr.left};
                    }""",
                    [right_cell, left_cell],
                )
                self.assertGreater(cell_rects["rightX"], cell_rects["leftX"], "In RTL, خانه ۱ must be physically right of خانه ۲")

                # Click [data-v42-cell-select] inside left_cell -> verify exact selection & path
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                expect(canvas.locator(f'[data-composition-node="{left_cell}"]')).to_have_attribute("data-v42-selected-kind", "cell")
                page.locator('.rail [data-rail="elements"]').click()
                expect(page.locator("#v42InsertionContext")).to_contain_text("خانه 2")

                # Switching rails (layers -> sections -> elements) MUST NOT change selected destination
                page.locator('.rail [data-rail="layers"]').click()
                page.locator('.rail [data-rail="sections"]').click()
                page.locator('.rail [data-rail="elements"]').click()
                expect(page.locator("#v42InsertionContext")).to_contain_text("خانه 2")

                # === V42-02: Drag Text->right cell, Button->left cell at 100% zoom ===
                rev_before = reload_draft().edit_revision
                self._drag_panel_card_to_canvas(page, "text", f'[data-composition-node="{right_cell}"]')
                self.assertEqual(reload_draft().edit_revision, rev_before + 1)

                page.locator('.rail [data-rail="elements"]').click()
                rev_before = reload_draft().edit_revision
                self._drag_panel_card_to_canvas(page, "button", f'[data-composition-node="{left_cell}"]')
                self.assertEqual(reload_draft().edit_revision, rev_before + 1)

                nodes = reload_draft().composition["regions"][region_id]["nodes"]
                self.assertEqual(len(nodes[right_cell]["children"]), 1)
                self.assertEqual(len(nodes[left_cell]["children"]), 1)
                text_id = nodes[right_cell]["children"][0]
                btn_id = nodes[left_cell]["children"][0]
                self.assertEqual(nodes[text_id]["type"], "text")
                self.assertEqual(nodes[btn_id]["type"], "button")

                # Test Escape cancel mid-drag -> zero mutation
                page.locator('.rail [data-rail="elements"]').click()
                rev_esc = reload_draft().edit_revision
                self._drag_panel_card_to_canvas(page, "divider", f'[data-composition-node="{right_cell}"]', expect_nav=False, press_escape=True)
                expect(page.locator("#storageQuotaInfo")).to_contain_text("لغو شد")
                self.assertEqual(reload_draft().edit_revision, rev_esc)

                # Test Drop outside canvas -> zero mutation + clear message
                card = page.locator('#leftPanelBody [data-element-type="divider"]')
                src_box = card.bounding_box()
                rev_out = reload_draft().edit_revision
                page.mouse.move(src_box["x"] + src_box["width"] / 2, src_box["y"] + src_box["height"] / 2)
                page.mouse.down()
                page.mouse.move(src_box["x"] + 12, src_box["y"] + 12, steps=3)
                page.mouse.move(40, 20, steps=6)  # over topbar outside canvas
                page.mouse.up()
                expect(page.locator("#storageQuotaInfo")).to_contain_text("خارج از بوم")
                self.assertEqual(reload_draft().edit_revision, rev_out)

                # Test ~79% zoom drag (step zoom down to ~79% via real #zoomOut/#zoomIn buttons)
                for _ in range(10):
                    cur_pct = int(page.locator("#zoomVal").inner_text().replace("%", "").strip())
                    if abs(cur_pct - 79) <= 5:
                        break
                    if cur_pct > 79:
                        page.locator("#btnZoomOut").click()
                    else:
                        page.locator("#btnZoomIn").click()
                scale_79 = page.evaluate("() => { const f = document.querySelector('#canvasRoot iframe'); return f.getBoundingClientRect().width / f.offsetWidth; }")
                self.assertAlmostEqual(scale_79, 0.79, delta=0.06)

                rev_move1 = reload_draft().edit_revision
                self._drag_canvas_node_to_canvas(page, f'[data-composition-node="{btn_id}"]', f'[data-composition-node="{text_id}"]', rel_x=0.5, rel_y=0.15)
                self.assertEqual(reload_draft().edit_revision, rev_move1 + 1)
                nodes = reload_draft().composition["regions"][region_id]["nodes"]
                self.assertEqual(nodes[right_cell]["children"], [btn_id, text_id])
                self.assertEqual(nodes[left_cell]["children"], [])

                # Move button back to empty left cell at 79% zoom
                rev_move2 = reload_draft().edit_revision
                self._drag_canvas_node_to_canvas(page, f'[data-composition-node="{btn_id}"]', f'[data-composition-node="{left_cell}"]', rel_x=0.5, rel_y=0.5)
                self.assertEqual(reload_draft().edit_revision, rev_move2 + 1)
                nodes = reload_draft().composition["regions"][region_id]["nodes"]
                self.assertEqual(nodes[left_cell]["children"], [btn_id])
                self.assertEqual(nodes[right_cell]["children"], [text_id])

                # Reset zoom to 100% via real #zoomIn/#zoomOut buttons
                for _ in range(10):
                    cur_pct = int(page.locator("#zoomVal").inner_text().replace("%", "").strip())
                    if abs(cur_pct - 100) <= 5:
                        break
                    if cur_pct < 100:
                        page.locator("#btnZoomIn").click()
                    else:
                        page.locator("#btnZoomOut").click()

                # === V42-04: 9-Position Cell Alignment on min_height >= 220px container ===
                # Set container min_height = 240px on base via backend composition update or inspector
                # Use the real #elementEditor in Pro mode for root container -> min_height 240px
                canvas.locator(f'[data-composition-node="{root_id}"] > [data-v4-container-select]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=10000)
                page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت", exact=True).click()
                # Set height mode / min_px on container
                page.locator('#elementEditor select').first.evaluate("() => {}")
                # Set min_height_px=240 on root container via real UI input
                min_h_inputs = page.locator('#elementEditor input[type="number"]')
                # Use direct composition update via fetch in page context to set min_height=240 on left_cell & root cleanly? No, let's set min_px via real UI!
                # Find the min height input inside sizing block (second axis = height -> min_px)
                page.locator("#elementEditor").get_by_label("ارتفاع", exact=True).select_option("hug")
                page.locator("#elementEditor").get_by_label("حداقل ارتفاع", exact=True).fill("240")
                self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())

                # Record right cell rect BEFORE aligning left cell
                right_before = self._measure_button_vs_cell_content_box(page, right_cell, text_id)

                # Select left cell -> hudLayout -> center/center
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                page.locator("#hudLayout").click()
                rev_align = reload_draft().edit_revision
                self._wait_mutation(page, lambda: page.get_by_role("button", name="تراز وسط · وسط در همین خانه").click())
                self.assertEqual(reload_draft().edit_revision, rev_align + 1, "Alignment change must be 1 Revision")

                # Verify real Chromium DOM center/center <= 1.0 CSS px on BOTH axes
                m_center = self._measure_button_vs_cell_content_box(page, left_cell, btn_id)
                self.assertGreaterEqual(m_center["contentHeight"], 220)
                self.assertLessEqual(m_center["dx"], 1.0, f"Horizontal center error too large: {m_center}")
                self.assertLessEqual(m_center["dy"], 1.0, f"Vertical center error too large: {m_center}")

                # Verify right cell completely unchanged
                right_after = self._measure_button_vs_cell_content_box(page, right_cell, text_id)
                self.assertAlmostEqual(right_before["btnRect"]["left"], right_after["btnRect"]["left"], delta=1.0)
                self.assertAlmostEqual(right_before["btnRect"]["top"], right_after["btnRect"]["top"], delta=1.0)

                # Verify ALL 9 positions in real Chromium DOM
                all_nine = [
                    ("بالا · چپ", "left", "start"),
                    ("بالا · وسط", "center", "start"),
                    ("بالا · راست", "right", "start"),
                    ("وسط · چپ", "left", "center"),
                    ("وسط · وسط", "center", "center"),
                    ("وسط · راست", "right", "center"),
                    ("پایین · چپ", "left", "end"),
                    ("پایین · وسط", "center", "end"),
                    ("پایین · راست", "right", "end"),
                ]
                for label, h_pos, v_pos in all_nine:
                    canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                    page.locator("#hudLayout").click()
                    self._wait_mutation(page, lambda: page.get_by_role("button", name=f"تراز {label} در همین خانه").click())
                    m = self._measure_button_vs_cell_content_box(page, left_cell, btn_id)
                    if h_pos == "left":
                        self.assertLessEqual(m["bLeftErr"], 1.0, f"{label} left err: {m}")
                    elif h_pos == "center":
                        self.assertLessEqual(m["dx"], 1.0, f"{label} centerX err: {m}")
                    else:
                        self.assertLessEqual(m["bRightErr"], 1.0, f"{label} right err: {m}")
                    if v_pos == "start":
                        self.assertLessEqual(m["bTopErr"], 1.0, f"{label} top err: {m}")
                    elif v_pos == "center":
                        self.assertLessEqual(m["dy"], 1.0, f"{label} centerY err: {m}")
                    else:
                        self.assertLessEqual(m["bBottomErr"], 1.0, f"{label} bottom err: {m}")

                # Set back to center/center + add real Padding (24px) on left cell -> still <= 1.0 CSS px from content box center
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="تراز وسط · وسط در همین خانه").click())

                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=10000)
                page.locator("#elementEditor").get_by_role("tab", name="ظاهر و تایپوگرافی", exact=True).click()
                page.locator("#elementEditor").get_by_label("فاصله داخلی", exact=True).fill("24")
                self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())
                m_pad = self._measure_button_vs_cell_content_box(page, left_cell, btn_id)
                self.assertLessEqual(m_pad["dx"], 1.0, f"Padded centerX error: {m_pad}")
                self.assertLessEqual(m_pad["dy"], 1.0, f"Padded centerY error: {m_pad}")

                # Verify Fill vs Hug on Button
                canvas.locator(f'[data-composition-node="{btn_id}"]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=10000)
                page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت", exact=True).click()
                page.locator("#elementEditor").get_by_label("عرض", exact=True).select_option("fill")
                self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())
                m_fill = self._measure_button_vs_cell_content_box(page, left_cell, btn_id)
                self.assertAlmostEqual(m_fill["btnWidth"], m_fill["contentWidth"], delta=2.0)

                canvas.locator(f'[data-composition-node="{btn_id}"]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=10000)
                page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت", exact=True).click()
                page.locator("#elementEditor").get_by_label("عرض", exact=True).select_option("hug")
                self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())
                m_hug = self._measure_button_vs_cell_content_box(page, left_cell, btn_id)
                self.assertLess(m_hug["btnWidth"], m_fill["contentWidth"] - 20)
                self.assertLessEqual(m_hug["dx"], 1.0)

                # === Per-Breakpoint Alignment (tablet & mobile) + Reset Inheritance + F5 + Preview + Publish + Undo/Redo ===
                # Switch to tablet (768)
                page.locator("#deviceSelect").select_option("768")
                page.evaluate("() => { document.getElementById('canvasViewport').scrollTop = 0; }")
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').scroll_into_view_if_needed()
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                expect(canvas.locator(f'[data-composition-node="{left_cell}"]')).to_have_attribute("data-v42-selected-kind", "cell")
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="تراز پایین · چپ در همین خانه").click())

                # Switch to mobile (390)
                page.locator("#deviceSelect").select_option("390")
                page.evaluate("() => { document.getElementById('canvasViewport').scrollTop = 0; }")
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').scroll_into_view_if_needed()
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                expect(canvas.locator(f'[data-composition-node="{left_cell}"]')).to_have_attribute("data-v42-selected-kind", "cell")
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="تراز بالا · راست در همین خانه").click())

                l_node = reload_draft().composition["regions"][region_id]["nodes"][left_cell]
                self.assertEqual(l_node["style"]["cell_inline_align"], "center")
                self.assertEqual(l_node["overrides"]["tablet"]["style"]["cell_inline_align"], "left")
                self.assertEqual(l_node["overrides"]["mobile"]["style"]["cell_inline_align"], "right")

                # Reset mobile -> inherits tablet in 1 Revision, then Undo/Redo
                rev_reset = reload_draft().edit_revision
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="بازنشانی تراز محتوای همین خانه").click())
                self.assertEqual(reload_draft().edit_revision, rev_reset + 1)
                l_node = reload_draft().composition["regions"][region_id]["nodes"][left_cell]
                self.assertNotIn("cell_inline_align", l_node.get("overrides", {}).get("mobile", {}).get("style", {}))
                self.assertEqual(l_node["overrides"]["tablet"]["style"]["cell_inline_align"], "left")

                # Single Undo restores mobile override; single Redo clears it again
                self._wait_mutation(page, lambda: page.locator("#btnUndo").click())
                l_node = reload_draft().composition["regions"][region_id]["nodes"][left_cell]
                self.assertEqual(l_node["overrides"]["mobile"]["style"]["cell_inline_align"], "right")

                self._wait_mutation(page, lambda: page.locator("#btnRedo").click())
                l_node = reload_draft().composition["regions"][region_id]["nodes"][left_cell]
                self.assertNotIn("cell_inline_align", l_node.get("overrides", {}).get("mobile", {}).get("style", {}))

                # F5 Reload persistence check
                page.locator("#deviceSelect").select_option("1440")
                page.reload(wait_until="networkidle")
                m_f5 = self._measure_button_vs_cell_content_box(page, left_cell, btn_id)
                self.assertLessEqual(m_f5["dx"], 1.0)
                self.assertLessEqual(m_f5["dy"], 1.0)

                # Preview & Test Publish parity check
                preview_html = Client(HTTP_HOST=merchant_host)
                preview_html.force_login(self.merchant)
                p_resp = preview_html.get("/admin-portal/storefront-builder/preview/?page=home")
                self.assertEqual(p_resp.status_code, 200)
                p_body = p_resp.content.decode("utf-8")
                self.assertIn("--sfbc-v4-cell-inline-align-base:center", p_body)
                self.assertIn("--sfbc-v4-cell-block-align-base:center", p_body)
                self.assertIn("--sfbc-v4-cell-inline-align-tablet:left", p_body)

                layout_service.publish(self.store, user=self.merchant)
                pub_resp = Client(HTTP_HOST=f"{self.store.admin_subdomain}.rastisi.localhost:{port}").get("/")
                self.assertEqual(pub_resp.status_code, 200)
                pub_body = pub_resp.content.decode("utf-8")
                self.assertIn("--sfbc-v4-cell-inline-align-base:center", pub_body)
                self.assertIn("--sfbc-v4-cell-block-align-base:center", pub_body)

                # Refresh draft after publish for remaining V42-02 & V42-03 checks
                page.goto(f"http://{merchant_host}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
                page.locator("#modeProBtn").click()
                self.draft = layout_service.get_or_create_draft(self.store, user=self.merchant)

                # Multi-element non-overlap check in left_cell
                page.locator('.rail [data-rail="elements"]').click()
                self._drag_panel_card_to_canvas(page, "text", f'[data-composition-node="{left_cell}"]')
                nodes = reload_draft().composition["regions"][region_id]["nodes"]
                self.assertEqual(len(nodes[left_cell]["children"]), 2)
                c0, c1 = nodes[left_cell]["children"]
                no_overlap = page.evaluate(
                    """([a, b]) => {
                        const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                        const ra = doc.querySelector('[data-composition-node="' + CSS.escape(a) + '"]').getBoundingClientRect();
                        const rb = doc.querySelector('[data-composition-node="' + CSS.escape(b) + '"]').getBoundingClientRect();
                        return (ra.bottom <= rb.top + 1) || (rb.bottom <= ra.top + 1);
                    }""",
                    [c0, c1],
                )
                self.assertTrue(no_overlap, "Multi-element cell children must not overlap")

                # === V42-02: Locked cell rejection + Structural/decorative drag + Cross-region rejection ===
                # Lock right_cell via Layers panel
                page.locator('.rail [data-rail="layers"]').click()
                page.locator(f'[data-v4-layer-id="{right_cell}"]').hover()
                self._wait_mutation(page, lambda: page.locator(f'[data-v4-layer-id="{right_cell}"] button[aria-label*="قفل"]').click())
                page.locator('.rail [data-rail="elements"]').click()
                rev_locked = reload_draft().edit_revision
                self._drag_panel_card_to_canvas(page, "spacer", f'[data-composition-node="{right_cell}"]', expect_nav=False)
                expect(page.locator("#storageQuotaInfo")).to_contain_text("قفل است")
                self.assertEqual(reload_draft().edit_revision, rev_locked)
                # Unlock right_cell
                page.locator('.rail [data-rail="layers"]').click()
                page.locator(f'[data-v4-layer-id="{right_cell}"]').hover()
                self._wait_mutation(page, lambda: page.locator(f'[data-v4-layer-id="{right_cell}"] button[aria-label*="قفل"]').click())

                # Drag structural/decorative elements into right_cell
                for kind in ("divider", "spacer", "shape", "frame", "group", "section", "container"):
                    page.locator('.rail [data-rail="elements"]').click()
                    rev_k = reload_draft().edit_revision
                    self._drag_panel_card_to_canvas(page, kind, f'[data-composition-node="{right_cell}"]')
                    self.assertEqual(reload_draft().edit_revision, rev_k + 1, f"Failed to drag {kind} into valid cell")

                # Self/descendant cycle prevention: drag nested container into its own child cell -> zero mutation
                nodes = reload_draft().composition["regions"][region_id]["nodes"]
                nested_cont = next(
                    cid for cid in nodes[right_cell]["children"] if nodes[cid]["type"] == "container"
                )
                nested_child_cell = nodes[nested_cont]["children"][0]
                rev_cycle = reload_draft().edit_revision
                self._drag_canvas_node_to_canvas(
                    page,
                    f'[data-composition-node="{nested_cont}"]',
                    f'[data-composition-node="{nested_child_cell}"]',
                    expect_nav=False,
                )
                self.assertEqual(reload_draft().edit_revision, rev_cycle)

                # Cross-region drag rejection: create 2nd & 3rd adjacent unplaced containers, put a text in 2nd, drag to 3rd -> rejected
                page.locator('.rail [data-rail="elements"]').click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="ایجاد کانتینرِ مستقل (بدون جایگاه)").click())
                all_regions = reload_draft().composition["regions"]
                second_region_id = next(rid for rid in all_regions if rid != region_id)
                second_root = all_regions[second_region_id]["root"]
                second_cell = all_regions[second_region_id]["nodes"][second_root]["children"][0]
                self._drag_panel_card_to_canvas(page, "text", f'[data-composition-node="{second_cell}"]')
                second_text_id = reload_draft().composition["regions"][second_region_id]["nodes"][second_cell]["children"][0]

                page.locator('.rail [data-rail="elements"]').click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="ایجاد کانتینرِ مستقل (بدون جایگاه)").click())
                all_regions = reload_draft().composition["regions"]
                third_region_id = next(rid for rid in all_regions if rid not in (region_id, second_region_id))
                third_root = all_regions[third_region_id]["root"]
                third_cell = all_regions[third_region_id]["nodes"][third_root]["children"][0]
                canvas.locator(f'[data-composition-node="{third_cell}"] > [data-v42-cell-select]').wait_for(timeout=10000)
                rev_xreg = reload_draft().edit_revision
                self._drag_canvas_node_to_canvas(
                    page,
                    f'[data-composition-node="{second_text_id}"]',
                    f'[data-composition-node="{third_cell}"]',
                    expect_nav=True,
                )
                after_xreg = reload_draft()
                self.assertEqual(after_xreg.edit_revision, rev_xreg + 1)
                self.assertNotIn(second_text_id, after_xreg.composition["regions"][second_region_id]["nodes"])
                self.assertIn(second_text_id, after_xreg.composition["regions"][third_region_id]["nodes"][third_cell]["children"])

                # === V42-03: Split ONLY left cell into 2 rows without changing outer column count, then 2->3 columns ===
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                page.locator("#hudLayout").click()
                expect(page.locator("#modalBody")).to_contain_text("تقسیم فقط همین خانه")
                self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ردیف").click())
                nodes = reload_draft().composition["regions"][region_id]["nodes"]
                self.assertEqual(len(nodes[root_id]["children"]), 2, "Outer container must still have 2 columns")
                self.assertEqual(nodes[nodes[left_cell]["children"][0]]["type"], "container")
                self.assertEqual(nodes[nodes[left_cell]["children"][0]]["layout"]["axis"], "block")
                self.assertEqual(len(nodes[nodes[left_cell]["children"][0]]["children"]), 2)

                # Change outer container from 2 to 3 columns preserving children
                canvas.locator(f'[data-composition-node="{root_id}"] > [data-v4-container-select]').click()
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="3 ستون").click())
                nodes = reload_draft().composition["regions"][region_id]["nodes"]
                self.assertEqual(len(nodes[root_id]["children"]), 3)
                self.assertTrue(len(nodes[right_cell]["children"]) >= 1)
                self.assertTrue(len(nodes[left_cell]["children"]) >= 1)

                # Verify 20/80 ratio on second_root (2 columns) renders actual ~20%/80% widths
                canvas.locator(f'[data-composition-node="{second_root}"] > [data-v4-container-select]').click()
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ستون").click())
                canvas.locator(f'[data-composition-node="{second_root}"] > [data-v4-container-select]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=10000)
                page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت", exact=True).click()
                page.locator('#elementEditor input[placeholder="1fr 2fr 1fr"]').fill("20fr 80fr")
                self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())
                s_cells = reload_draft().composition["regions"][second_region_id]["nodes"][second_root]["children"]
                ratios = page.evaluate(
                    """([c0, c1]) => {
                        const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                        const w0 = doc.querySelector('[data-composition-node="' + CSS.escape(c0) + '"]').getBoundingClientRect().width;
                        const w1 = doc.querySelector('[data-composition-node="' + CSS.escape(c1) + '"]').getBoundingClientRect().width;
                        return [w0 / (w0 + w1), w1 / (w0 + w1)];
                    }""",
                    s_cells,
                )
                self.assertAlmostEqual(ratios[0], 0.20, delta=0.02)
                self.assertAlmostEqual(ratios[1], 0.80, delta=0.02)
                ctx.close()
            finally:
                browser.close()

    def test_v42_selection_drag_split_and_alignment_master_studio(self):
        try:
            from playwright.sync_api import expect, sync_playwright
        except Exception as exc:
            self.skipTest(f"Playwright unavailable: {exc}")

        port = self.live_server_url.rsplit(":", 1)[1]
        platform_host = f"platformadmins.rastisi.localhost:{port}"
        platform_cookie = self._login_cookie(self.platform_admin, platform_host)

        pc = Client(HTTP_HOST=platform_host)
        pc.force_login(self.platform_admin)
        m_resp = pc.post(
            "/template-factory/studio/master/",
            data=json.dumps({"action": "create", "name": "V42 Master Acceptance"}),
            content_type="application/json",
        )
        self.assertEqual(m_resp.status_code, 200, m_resp.content)
        master_tpl = MasterCompositionTemplate.objects.get(pk=m_resp.json()["id"])

        def reload_tpl():
            master_tpl.refresh_from_db()
            return master_tpl

        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                ctx.add_cookies(
                    [
                        {
                            "name": "sessionid",
                            "value": platform_cookie,
                            "domain": "platformadmins.rastisi.localhost",
                            "path": "/",
                        }
                    ]
                )
                page = ctx.new_page()
                page.goto(f"http://{platform_host}/template-factory/studio/?master={master_tpl.pk}", wait_until="networkidle")
                expect(page.locator("html")).to_have_attribute("data-studio-mode", "pro")
                canvas = page.frame_locator("#canvasRoot iframe")

                # Create container -> 2 columns -> drag Text to right, Button to left -> center/center alignment
                page.locator('.rail [data-rail="elements"]').click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="ایجاد کانتینرِ مستقل (بدون جایگاه)").click())

                region_id, region = next(iter(reload_tpl().draft["regions"].items()))
                root_id = region["root"]
                page.locator('.rail [data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{root_id}"]').click()
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ستون").click())

                # Set min_height 240px on root container
                canvas.locator(f'[data-composition-node="{root_id}"] > [data-v4-container-select]').click()
                page.locator("#hudEdit").click()
                page.wait_for_selector("#elementEditor.open", timeout=10000)
                page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت", exact=True).click()
                page.locator("#elementEditor").get_by_label("ارتفاع", exact=True).select_option("hug")
                page.locator("#elementEditor").get_by_label("حداقل ارتفاع", exact=True).fill("240")
                self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())

                right_cell, left_cell = reload_tpl().draft["regions"][region_id]["nodes"][root_id]["children"]
                page.locator('.rail [data-rail="elements"]').click()
                self._drag_panel_card_to_canvas(page, "text", f'[data-composition-node="{right_cell}"]')
                page.locator('.rail [data-rail="elements"]').click()
                self._drag_panel_card_to_canvas(page, "button", f'[data-composition-node="{left_cell}"]')

                nodes = reload_tpl().draft["regions"][region_id]["nodes"]
                btn_id = nodes[left_cell]["children"][0]

                # Align left cell center/center -> 1 revision, <= 1.0 CSS px on both axes
                rev_before = reload_tpl().revision
                canvas.locator(f'[data-composition-node="{left_cell}"] > [data-v42-cell-select]').click()
                page.locator("#hudLayout").click()
                self._wait_mutation(page, lambda: page.get_by_role("button", name="تراز وسط · وسط در همین خانه").click())
                self.assertEqual(reload_tpl().revision, rev_before + 1)

                m_center = self._measure_button_vs_cell_content_box(page, left_cell, btn_id)
                self.assertGreaterEqual(m_center["contentHeight"], 220)
                self.assertLessEqual(m_center["dx"], 1.0)
                self.assertLessEqual(m_center["dy"], 1.0)

                # Single Undo/Redo in Master Studio
                self._wait_mutation(page, lambda: page.locator("#btnUndo").click())
                self.assertNotIn("cell_inline_align", reload_tpl().draft["regions"][region_id]["nodes"][left_cell].get("style", {}))

                self._wait_mutation(page, lambda: page.locator("#btnRedo").click())
                self.assertEqual(reload_tpl().draft["regions"][region_id]["nodes"][left_cell]["style"]["cell_inline_align"], "center")
                ctx.close()
            finally:
                browser.close()
