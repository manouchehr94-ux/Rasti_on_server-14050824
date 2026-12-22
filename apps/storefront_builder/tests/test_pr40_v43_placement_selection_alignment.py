"""PR #40 V4.3 acceptance, regression & security tests for V42-05, V42-06, V42-07.

Covers both Customer Studio and Master Studio (native + registered preset `clean_minimal`)
with real Django ORM/views and real Chromium browser tests (when SFB_BROWSER_TESTS=1).
"""
import os
import unittest
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from unittest.mock import patch
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.storefront_builder.composition_schema import (
    CompositionError,
    is_section_placement,
    parse_section_placement,
    section_placement,
    validate_composition,
)
from apps.storefront_builder.composition_style import (
    extended_style_declarations,
    validate_extended_style,
)
from apps.storefront_builder.models import MasterCompositionTemplate, StorefrontEditHistoryEntry, StorefrontSection
from apps.storefront_builder import layout_preset_registry
from apps.storefront_builder.services import layout_service, master_registered_template
from apps.storefront_builder.services.composition_commands import (
    apply_command,
    apply_r4_mutation,
    transform_document,
)
from apps.stores.internal_store import get_or_create_platform_master_store
from apps.stores.models import Store, StoreDomain, StoreMembership

User = get_user_model()
BROWSER_TESTS_ENABLED = os.environ.get("SFB_BROWSER_TESTS") == "1"


def _make_store_with_owner(slug, username):
    user, _ = User.objects.get_or_create(
        username=username,
        defaults={"email": f"{username}@example.com", "is_staff": True, "is_superuser": True},
    )
    user.set_password("pass123456")
    user.save()
    store = Store.objects.create(
        name=f"Store {slug}",
        slug=slug,
        admin_subdomain=slug,
        status=Store.Status.ACTIVE,
        onboarding_completed_at=timezone.now(),
    )
    StoreMembership.objects.create(
        store=store,
        user=user,
        role=StoreMembership.Role.ADMINISTRATOR,
        status=StoreMembership.MembershipStatus.ACTIVE,
        accepted_at=timezone.now(),
    )
    StoreDomain.objects.get_or_create(
        store=store,
        hostname=f"{slug}.rastisi.localhost",
        defaults={"is_primary": True, "domain_type": StoreDomain.DomainType.PLATFORM_SUBDOMAIN, "verification_status": StoreDomain.VerificationStatus.VERIFIED, "verified_at": timezone.now()},
    )
    return store, user


@override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
class PR40V43ContractAndSecurityTests(TestCase):
    """Schema, command, cross-region, section-anchor security, and self-align unit tests."""

    def setUp(self):
        self.store_a, self.user_a = _make_store_with_owner("v43-unit-a", "v43_unit_a")
        self.store_b, self.user_b = _make_store_with_owner("v43-unit-b", "v43_unit_b")
        self.draft_a = layout_service.get_or_create_draft(self.store_a, user=self.user_a)
        self.draft_b = layout_service.get_or_create_draft(self.store_b, user=self.user_b)

    def test_v42_05_section_placement_schema_and_ordering(self):
        anchor = str(uuid4())
        pl_before = section_placement("before_section", anchor)
        pl_after = section_placement("after_section", anchor)
        self.assertTrue(is_section_placement(pl_before))
        self.assertEqual(parse_section_placement(pl_before), ("before_section", anchor))
        self.assertEqual(parse_section_placement(pl_after), ("after_section", anchor))
        self.assertFalse(is_section_placement("before_section:bad space"))
        self.assertFalse(is_section_placement("header_section:abc"))

        # Multiple compositions allowed on the same section anchor with explicit order
        r1, c1, cell1 = str(uuid4()), str(uuid4()), str(uuid4())
        r2, c2, cell2 = str(uuid4()), str(uuid4()), str(uuid4())
        doc = {
            "schema_version": 1,
            "regions": {
                r1: {
                    "placement": pl_after,
                    "order": 10,
                    "root": c1,
                    "nodes": {
                        c1: {"type": "container", "children": [cell1], "layout": {"axis": "inline", "tracks": [{"cell": cell1, "weight": 10000}]}},
                        cell1: {"type": "cell", "children": []},
                    },
                },
                r2: {
                    "placement": pl_after,
                    "order": -5,
                    "root": c2,
                    "nodes": {
                        c2: {"type": "container", "children": [cell2], "layout": {"axis": "inline", "tracks": [{"cell": cell2, "weight": 10000}]}},
                        cell2: {"type": "cell", "children": []},
                    },
                },
            },
        }
        validate_composition(doc)

        # Out-of-range order rejected
        doc["regions"][r1]["order"] = 99999
        with self.assertRaises(CompositionError) as ctx:
            validate_composition(doc)
        self.assertEqual(ctx.exception.code, "invalid_order")

    def test_v42_05_section_anchor_tenant_isolation_and_master_validation(self):
        sec_a = self.draft_a.sections.first()
        sec_b = self.draft_b.sections.first()
        self.assertIsNotNone(sec_a)
        self.assertIsNotNone(sec_b)

        # Valid own-store anchor succeeds
        apply_command(
            draft=self.draft_a,
            store=self.store_a,
            mutation={"type": "composition.create", "placement": f"after_section:{sec_a.stable_id}", "order": 0},
        )
        self.draft_a.refresh_from_db()
        self.assertEqual(len(self.draft_a.composition["regions"]), 1)

        # Cross-tenant anchor (Store B section on Store A draft) MUST be rejected
        with self.assertRaises(CompositionError) as ctx:
            apply_command(
                draft=self.draft_a,
                store=self.store_a,
                mutation={"type": "composition.create", "placement": f"after_section:{sec_b.stable_id}"},
            )
        self.assertEqual(ctx.exception.code, "unknown_section_anchor")

        # Unknown/fabricated anchor MUST be rejected
        with self.assertRaises(CompositionError) as ctx:
            apply_command(
                draft=self.draft_a,
                store=self.store_a,
                mutation={"type": "composition.create", "placement": f"before_section:{uuid4()}"},
            )
        self.assertEqual(ctx.exception.code, "unknown_section_anchor")

        # Master registered preset (`clean_minimal`) valid vs invalid slot anchors
        valid_slots = master_registered_template.valid_section_anchors("clean_minimal")
        self.assertTrue(len(valid_slots) >= 2)
        valid_slot = next(iter(valid_slots))
        doc = transform_document(
            store=self.store_a,
            source={},
            mutation={"type": "composition.create", "placement": f"after_section:{valid_slot}", "order": 0},
            valid_section_anchors=valid_slots,
        )
        self.assertEqual(len(doc["regions"]), 1)
        with self.assertRaises(CompositionError) as ctx:
            transform_document(
                store=self.store_a,
                source={},
                mutation={"type": "composition.create", "placement": "after_section:nonexistent_slot_key"},
                valid_section_anchors=valid_slots,
            )
        self.assertEqual(ctx.exception.code, "unknown_section_anchor")

    def test_v42_05_cross_region_atomic_move_preserves_ids_and_rejects_locked_or_root(self):
        # Create two regions in the same draft
        rev = self.draft_a.edit_revision
        apply_command(
            draft=self.draft_a,
            store=self.store_a,
            mutation={"type": "composition.create", "draft_id": self.draft_a.pk, "operation_id": str(uuid4()), "placement": "home_start"},
        )
        apply_command(
            draft=self.draft_a,
            store=self.store_a,
            mutation={"type": "composition.create", "draft_id": self.draft_a.pk, "operation_id": str(uuid4()), "placement": "home_end"},
        )
        self.draft_a.refresh_from_db()
        rids = list(self.draft_a.composition["regions"].keys())
        r1, r2 = rids[0], rids[1]
        c1 = self.draft_a.composition["regions"][r1]["nodes"][self.draft_a.composition["regions"][r1]["root"]]["children"][0]
        c2 = self.draft_a.composition["regions"][r2]["nodes"][self.draft_a.composition["regions"][r2]["root"]]["children"][0]

        # Insert button with custom style in r1/c1
        apply_command(
            draft=self.draft_a,
            store=self.store_a,
            mutation={
                "type": "composition.insert", "draft_id": self.draft_a.pk, "operation_id": str(uuid4()),
                "region_id": r1, "parent_cell_id": c1, "element_type": "button",
                "props": {"text": "خرید فوری", "link": {"kind": "internal_path", "value": "/products/"}},
            },
        )
        self.draft_a.refresh_from_db()
        btn_id = self.draft_a.composition["regions"][r1]["nodes"][c1]["children"][0]
        history_before_move = StorefrontEditHistoryEntry.objects.filter(draft_version=self.draft_a).count()
        apply_command(
            draft=self.draft_a,
            store=self.store_a,
            mutation={
                "type": "composition.update", "draft_id": self.draft_a.pk, "operation_id": str(uuid4()),
                "region_id": r1, "node_id": btn_id,
                "style": {"self_inline_align": "center", "self_block_align": "end"},
            },
        )

        # Atomic cross-region move from r1/c1 -> r2/c2 through the real apply_r4_mutation path (1 revision + 1 history entry + 1-step Undo/Redo)
        from django.db import transaction
        from apps.storefront_builder.services import edit_history_service
        from apps.storefront_builder.services.composition_commands import apply_r4_mutation

        self.draft_a.refresh_from_db()
        rev_before_move = self.draft_a.edit_revision
        history_before_move = StorefrontEditHistoryEntry.objects.filter(draft_version=self.draft_a).count()
        with transaction.atomic():
            new_rev = apply_r4_mutation(
                store=self.store_a,
                actor=self.user_a,
                base_revision=rev_before_move,
                mutation={
                    "type": "composition.move",
                    "draft_id": self.draft_a.pk,
                    "operation_id": str(uuid4()),
                    "region_id": r1,
                    "target_region_id": r2,
                    "node_id": btn_id,
                    "parent_cell_id": c2,
                },
            )
        self.draft_a.refresh_from_db()
        self.assertEqual(new_rev, rev_before_move + 1)
        self.assertEqual(self.draft_a.edit_revision, rev_before_move + 1)
        self.assertEqual(StorefrontEditHistoryEntry.objects.filter(draft_version=self.draft_a).count(), history_before_move + 1)
        self.assertNotIn(btn_id, self.draft_a.composition["regions"][r1]["nodes"])
        self.assertIn(btn_id, self.draft_a.composition["regions"][r2]["nodes"][c2]["children"])
        moved_btn = self.draft_a.composition["regions"][r2]["nodes"][btn_id]
        self.assertEqual(moved_btn["props"]["text"], "خرید فوری")
        self.assertEqual(moved_btn["style"]["self_inline_align"], "center")
        self.assertEqual(moved_btn["style"]["self_block_align"], "end")

        # 1-step Undo restores the element atomically to r1/c1 with identical ID, props, and style
        undone = edit_history_service.undo(self.draft_a)
        self.assertIsNotNone(undone)
        self.draft_a.refresh_from_db()
        self.assertIn(btn_id, self.draft_a.composition["regions"][r1]["nodes"][c1]["children"])
        self.assertNotIn(btn_id, self.draft_a.composition["regions"][r2]["nodes"])
        restored_btn = self.draft_a.composition["regions"][r1]["nodes"][btn_id]
        self.assertEqual(restored_btn["props"]["text"], "خرید فوری")
        self.assertEqual(restored_btn["style"]["self_inline_align"], "center")
        self.assertEqual(restored_btn["style"]["self_block_align"], "end")

        # 1-step Redo moves the element back atomically to r2/c2
        redone = edit_history_service.redo(self.draft_a)
        self.assertIsNotNone(redone)
        self.draft_a.refresh_from_db()
        self.assertNotIn(btn_id, self.draft_a.composition["regions"][r1]["nodes"])
        self.assertIn(btn_id, self.draft_a.composition["regions"][r2]["nodes"][c2]["children"])

        # Root-into-cell cross-region MUST be rejected
        r1_root = self.draft_a.composition["regions"][r1]["root"]
        with self.assertRaises(CompositionError) as ctx:
            apply_command(
                draft=self.draft_a, store=self.store_a,
                mutation={"type": "composition.move", "region_id": r1, "target_region_id": r2, "node_id": r1_root, "parent_cell_id": c2},
            )
        self.assertEqual(ctx.exception.code, "invalid_target_type")

        # Locked destination cell MUST be rejected
        apply_command(
            draft=self.draft_a, store=self.store_a,
            mutation={"type": "composition.metadata", "region_id": r1, "node_id": c1, "locked": True},
        )
        with self.assertRaises(CompositionError) as ctx:
            apply_command(
                draft=self.draft_a, store=self.store_a,
                mutation={"type": "composition.move", "region_id": r2, "target_region_id": r1, "node_id": btn_id, "parent_cell_id": c1},
            )
        self.assertEqual(ctx.exception.code, "locked_layer")

    def test_v42_07_self_align_style_validation_and_declarations(self):
        for h in ("left", "center", "right", "stretch"):
            for v in ("start", "center", "end", "stretch"):
                style = {"self_inline_align": h, "self_block_align": v}
                validate_extended_style(style, "style", lambda ok, p, c: None if ok else (_ for _ in ()).throw(CompositionError(p, c)))
                decls = extended_style_declarations(style, "base")
                self.assertIn(f"--sfbc-v4-self-inline-align-base:{h}", decls)
                self.assertIn(f"--sfbc-v4-self-block-align-base:{v}", decls)
                mobile_decls = extended_style_declarations(style, "mobile")
                self.assertIn(f"--sfbc-v4-self-inline-align-mobile:{h}", mobile_decls)
                self.assertIn(f"--sfbc-v4-self-block-align-mobile:{v}", mobile_decls)

        with self.assertRaises(CompositionError):
            validate_extended_style({"self_inline_align": "top"}, "style", lambda ok, p, c: None if ok else (_ for _ in ()).throw(CompositionError(p, c)))
        with self.assertRaises(CompositionError):
            validate_extended_style({"self_block_align": "left"}, "style", lambda ok, p, c: None if ok else (_ for _ in ()).throw(CompositionError(p, c)))

    def test_v42_05_region_placements_atomic_swap_undo_redo(self):
        """Atomic region_placements + region_orders swap via apply_r4_mutation in 1 revision & 1 Undo/Redo."""
        from django.db import transaction
        from apps.storefront_builder.services import edit_history_service
        from apps.storefront_builder.services.composition_commands import apply_r4_mutation

        first_sec_id = self.draft_a.sections.order_by("order").first().stable_id
        apply_command(
            draft=self.draft_a, store=self.store_a,
            mutation={"type": "composition.create", "draft_id": self.draft_a.pk, "operation_id": str(uuid4()), "placement": "home_start"},
        )
        apply_command(
            draft=self.draft_a, store=self.store_a,
            mutation={"type": "composition.create", "draft_id": self.draft_a.pk, "operation_id": str(uuid4()), "placement": f"before_section:{first_sec_id}"},
        )
        self.draft_a.refresh_from_db()
        rids = list(self.draft_a.composition["regions"].keys())
        r1 = next(rid for rid in rids if self.draft_a.composition["regions"][rid]["placement"] == "home_start")
        r2 = next(rid for rid in rids if self.draft_a.composition["regions"][rid]["placement"] == f"before_section:{first_sec_id}")
        rev_before = self.draft_a.edit_revision
        hist_before = StorefrontEditHistoryEntry.objects.filter(draft_version=self.draft_a).count()
        with transaction.atomic():
            apply_r4_mutation(
                store=self.store_a,
                actor=self.user_a,
                base_revision=rev_before,
                mutation={
                    "type": "composition.place",
                    "draft_id": self.draft_a.pk,
                    "operation_id": str(uuid4()),
                    "region_id": r2,
                    "placement": "home_start",
                    "order": 0,
                    "region_placements": {r1: f"before_section:{first_sec_id}"},
                    "region_orders": {r2: 0, r1: 0},
                },
            )
        self.draft_a.refresh_from_db()
        self.assertEqual(self.draft_a.edit_revision, rev_before + 1)
        self.assertEqual(StorefrontEditHistoryEntry.objects.filter(draft_version=self.draft_a).count(), hist_before + 1)
        self.assertEqual(self.draft_a.composition["regions"][r2]["placement"], "home_start")
        self.assertEqual(self.draft_a.composition["regions"][r1]["placement"], f"before_section:{self.draft_a.sections.order_by('order').first().stable_id}")

        # 1-step Undo & Redo
        self.assertIsNotNone(edit_history_service.undo(self.draft_a))
        self.draft_a.refresh_from_db()
        self.assertEqual(self.draft_a.composition["regions"][r1]["placement"], "home_start")
        self.assertEqual(self.draft_a.composition["regions"][r2]["placement"], f"before_section:{self.draft_a.sections.order_by('order').first().stable_id}")
        self.assertIsNotNone(edit_history_service.redo(self.draft_a))
        self.draft_a.refresh_from_db()
        self.assertEqual(self.draft_a.composition["regions"][r2]["placement"], "home_start")
        self.assertEqual(self.draft_a.composition["regions"][r1]["placement"], f"before_section:{self.draft_a.sections.order_by('order').first().stable_id}")



@unittest.skipUnless(BROWSER_TESTS_ENABLED, "Set SFB_BROWSER_TESTS=1 to run Chromium browser acceptance tests.")
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_ADMIN_HOSTS=frozenset({"platformadmins.rastisi.localhost"}),
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=[
        "platformadmins.rastisi.localhost",
        "v43-e2e.rastisi.localhost",
        "rastisi.localhost",
        "127.0.0.1",
        "localhost",
    ],
)
class PR40V43BrowserAcceptanceTests(StaticLiveServerTestCase):
    """Real Chromium acceptance tests for V42-05, V42-06, V42-07 in Customer & Master Studio."""

    def setUp(self):
        super().setUp()
        self.store, self.user = _make_store_with_owner("v43-e2e", "v43_e2e_owner")
        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)
        self.port = self.live_server_url.rsplit(":", 1)[-1]
        self.host = f"{self.store.admin_subdomain}.rastisi.localhost:{self.port}"
        self.base_url = f"http://{self.host}"

    def _login_context(self, browser):
        context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
        c = Client(HTTP_HOST=self.host)
        c.force_login(self.user)
        session_cookie = c.cookies["sessionid"].value
        context.add_cookies([{"name": "sessionid", "value": session_cookie, "domain": self.host.split(":")[0], "path": "/"}])
        return context

    def _wait_canvas_ready(self, page):
        page.wait_for_selector("#canvasRoot iframe", timeout=15000)
        page.wait_for_function(
            """() => {
                const f = document.querySelector('#canvasRoot iframe');
                const doc = f?.contentDocument;
                return Boolean(doc && doc.readyState === 'complete' && doc.querySelector('[data-v4-before-header]'));
            }""",
            timeout=15000,
        )

    def _wait_mutation(self, page, action_fn):
        prev_rev = page.evaluate(
            "() => document.querySelector('#canvasRoot iframe')?.contentDocument?.querySelector('[data-v4-before-header]')?.dataset.v4Revision || ''"
        )
        with page.expect_response(lambda r: r.request.method == "POST" and r.ok, timeout=15000):
            action_fn()
        page.wait_for_function(
            """(prev) => {
                const f = document.querySelector('#canvasRoot iframe');
                const doc = f?.contentDocument;
                const m = doc?.querySelector('[data-v4-before-header]');
                return Boolean(doc && doc.readyState === 'complete' && m && m.dataset.v4Revision && m.dataset.v4Revision !== prev);
            }""",
            arg=prev_rev,
            timeout=20000,
        )

    def _viewport_point(self, page, selector, rx=0.5, ry=0.5, scroll=True):
        pt = page.evaluate(
            """([sel, rx, ry, doScroll]) => {
                const frame = document.querySelector('#canvasRoot iframe');
                const el = frame.contentDocument.querySelector(sel);
                if (!el) return null;
                const vp = document.getElementById('canvasViewport');
                if (doScroll && vp) {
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
                return {
                    x: fRect.x + (r.left + r.width * rx) * scaleX,
                    y: fRect.y + (r.top + r.height * ry) * scaleY,
                    rect: {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height},
                };
            }""",
            [selector, rx, ry, scroll],
        )
        self.assertIsNotNone(pt, f"Selector not found in canvas: {selector}")
        return pt

    def _drag_panel_to_canvas(self, page, kind, target_selector, rx=0.5, ry=0.8, expect_nav=True):
        page.locator('.rail [data-rail="elements"]').click()
        card = page.locator(f'#leftPanelBody [data-element-type="{kind}"]')
        card.scroll_into_view_if_needed()
        src = card.bounding_box()
        dst = self._viewport_point(page, target_selector, rx, ry, scroll=True)
        sx, sy = src["x"] + src["width"] / 2, src["y"] + src["height"] / 2

        def _run():
            page.mouse.move(sx, sy)
            page.mouse.down()
            page.mouse.move(sx + 10, sy + 10, steps=3)
            page.mouse.move(dst["x"], dst["y"], steps=12)
            page.mouse.up()

        if expect_nav:
            self._wait_mutation(page, _run)
        else:
            _run()

    def _measure_element_in_cell(self, page, cell_id, node_id):
        return page.evaluate(
            """([cellId, nodeId]) => {
                const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                const cell = doc.querySelector('[data-composition-node="' + CSS.escape(cellId) + '"]');
                const node = doc.querySelector('[data-composition-node="' + CSS.escape(nodeId) + '"]');
                const cs = doc.defaultView.getComputedStyle(cell);
                const cr = cell.getBoundingClientRect();
                const nr = node.getBoundingClientRect();
                const cLeft = cr.left + parseFloat(cs.borderLeftWidth) + parseFloat(cs.paddingLeft);
                const cRight = cr.right - parseFloat(cs.borderRightWidth) - parseFloat(cs.paddingRight);
                const cTop = cr.top + parseFloat(cs.borderTopWidth) + parseFloat(cs.paddingTop);
                const cBottom = cr.bottom - parseFloat(cs.borderBottomWidth) - parseFloat(cs.paddingBottom);
                return {
                    contentLeft: cLeft, contentRight: cRight, contentTop: cTop, contentBottom: cBottom,
                    contentWidth: cRight - cLeft, contentHeight: cBottom - cTop,
                    nodeLeft: nr.left, nodeRight: nr.right, nodeTop: nr.top, nodeBottom: nr.bottom,
                    nodeWidth: nr.width, nodeHeight: nr.height,
                    nodePosition: doc.defaultView.getComputedStyle(node).position,
                };
            }""",
            [cell_id, node_id],
        )

    def test_v43_customer_studio_v42_05_06_07(self):
        from playwright.sync_api import expect, sync_playwright

        def reload_draft():
            return layout_service.get_or_create_draft(self.store, user=self.user)

        console_errors = []
        page_errors = []

        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = self._login_context(browser)
            page = context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"{self.base_url}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
            if page.locator("#modeProBtn").count() > 0:
                page.locator("#modeProBtn").click()
            self._wait_canvas_ready(page)
            canvas = page.frame_locator("#canvasRoot iframe")

            # === V42-05: Drag Container directly after first commercial section ===
            sections = list(reload_draft().sections.order_by("order"))
            self.assertGreaterEqual(len(sections), 2)
            first_sec = sections[0]
            first_anchor = str(first_sec.stable_id)
            self._drag_panel_to_canvas(page, "container", f'[data-section-anchor="{first_anchor}"]', rx=0.5, ry=0.82, expect_nav=True)
            draft = reload_draft()
            self.assertEqual(len(draft.composition["regions"]), 1)
            region_id = next(iter(draft.composition["regions"]))
            region = draft.composition["regions"][region_id]
            self.assertEqual(region["placement"], f"after_section:{first_anchor}", "Must be placed after section, NOT unplaced!")
            root_id = region["root"]
            cell0 = region["nodes"][root_id]["children"][0]

            # Verify unified HUD Up/Down arrows are ENABLED on root container and move it BEFORE first section
            canvas.locator(f'[data-composition-node="{root_id}"] > [data-v4-container-select]').wait_for(timeout=10000)
            canvas.locator(f'[data-composition-node="{root_id}"] > [data-v4-container-select]').click()
            self.assertFalse(page.locator("#hudMoveUp").is_disabled(), "#hudMoveUp must be enabled on placed root container")
            self.assertFalse(page.locator("#hudMoveDown").is_disabled(), "#hudMoveDown must be enabled on placed root container")
            rev_before_up = reload_draft().edit_revision
            self._wait_mutation(page, lambda: page.locator("#hudMoveUp").click())
            draft = reload_draft()
            self.assertEqual(draft.edit_revision, rev_before_up + 1)
            self.assertEqual(draft.composition["regions"][region_id]["placement"], f"before_section:{first_anchor}")

            # Verify Footer drop rejected cleanly with zero revision change
            rev_footer = reload_draft().edit_revision
            has_footer = page.evaluate("() => Boolean(document.querySelector('#canvasRoot iframe').contentDocument.querySelector('footer'))")
            if has_footer:
                self._drag_panel_to_canvas(page, "container", "footer", rx=0.5, ry=0.5, expect_nav=False)
                self.assertEqual(reload_draft().edit_revision, rev_footer)
                expect(page.locator("#storageQuotaInfo")).to_contain_text("پاورقی")

            # Verify F5 reload preserves placement & DOM order
            page.reload(wait_until="networkidle")
            self._wait_canvas_ready(page)
            self.assertEqual(reload_draft().composition["regions"][region_id]["placement"], f"before_section:{first_anchor}")

            # === V42-06: Split into 2 columns, check 0px overlap of container button, click empty space of left cell (NO Layers!) ===
            canvas.locator(f'[data-composition-node="{root_id}"] > [data-v4-container-select]').click()
            page.locator("#hudLayout").click()
            self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ستون").click())
            draft = reload_draft()
            right_cell, left_cell = draft.composition["regions"][region_id]["nodes"][root_id]["children"]

            # Insert Text into right cell, Button into left cell
            self._drag_panel_to_canvas(page, "text", f'[data-composition-node="{right_cell}"]', rx=0.5, ry=0.5)
            self._drag_panel_to_canvas(page, "button", f'[data-composition-node="{left_cell}"]', rx=0.5, ry=0.5)
            draft = reload_draft()
            nodes = draft.composition["regions"][region_id]["nodes"]
            text_id = nodes[right_cell]["children"][0]
            btn_id = nodes[left_cell]["children"][0]

            # Measure zero overlap between [data-v4-container-select] and left_cell / right_cell
            overlap_check = page.evaluate(
                """([rootId, leftId, rightId]) => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    const cb = doc.querySelector('[data-composition-node="' + rootId + '"] > [data-v4-container-select]').getBoundingClientRect();
                    const lc = doc.querySelector('[data-composition-node="' + leftId + '"]').getBoundingClientRect();
                    const rc = doc.querySelector('[data-composition-node="' + rightId + '"]').getBoundingClientRect();
                    const overlap = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
                    return {leftOverlap: overlap(cb, lc), rightOverlap: overlap(cb, rc), cbBottom: cb.bottom, lcTop: lc.top};
                }""",
                [root_id, left_cell, right_cell],
            )
            self.assertEqual(overlap_check["leftOverlap"], 0, f"Container select button overlaps left cell! {overlap_check}")
            self.assertEqual(overlap_check["rightOverlap"], 0, f"Container select button overlaps right cell! {overlap_check}")

            # Click EMPTY space in left cell (far left side, away from right-aligned button in RTL) with real mouse coordinates!
            empty_pt = self._viewport_point(page, f'[data-composition-node="{left_cell}"]', rx=0.18, ry=0.45, scroll=True)
            page.mouse.click(empty_pt["x"], empty_pt["y"])
            expect(page.locator("#hudTag")).to_contain_text("خانه 2 (چپ)")

            # Open Layout modal -> verify says "تقسیم فقط همین خانه" -> split into 2 rows
            page.locator("#hudLayout").click()
            expect(page.locator("#modalBody")).to_contain_text("تقسیم فقط همین خانه")
            self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ردیف").click())
            draft = reload_draft()
            nodes = draft.composition["regions"][region_id]["nodes"]
            self.assertEqual(len(nodes[root_id]["children"]), 2, "Outer container must remain 2 columns")
            self.assertEqual(nodes[right_cell]["children"], [text_id], "Right cell must remain untouched")
            nested_container_id = nodes[left_cell]["children"][0]
            self.assertEqual(nodes[nested_container_id]["type"], "container")
            inner_top, inner_bottom = nodes[nested_container_id]["children"]

            # Select inner bottom cell via empty space click & verify unambiguous label + 1-click Parent button
            bot_pt = self._viewport_point(page, f'[data-composition-node="{inner_bottom}"]', rx=0.5, ry=0.5, scroll=True)
            page.mouse.click(bot_pt["x"], bot_pt["y"])
            expect(page.locator("#hudTag")).to_contain_text("ردیف 2 (پایین)")
            expect(page.locator("#hudSelectParent")).to_be_visible()
            page.locator("#hudSelectParent").click()
            expect(page.locator("#hudTag")).to_contain_text("کانتینر تودرتو")

            # === V42-07: Independent 9-position element alignment on Button (NOT cell!) ===
            # Give inner_top min-height 240px and padding 16px
            canvas.locator(f'[data-composition-node="{inner_top}"] > [data-v42-cell-select]').click()
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_label("ارتفاع", exact=True).select_option("hug")
            page.locator("#elementEditor").get_by_label("حداقل ارتفاع", exact=True).fill("240")
            page.locator("#elementEditor").get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.locator("#elementEditor").get_by_label("فاصله داخلی بالا", exact=True).fill("16")
            page.locator("#elementEditor").get_by_label("فاصله داخلی راست", exact=True).fill("16")
            page.locator("#elementEditor").get_by_label("فاصله داخلی پایین", exact=True).fill("16")
            page.locator("#elementEditor").get_by_label("فاصله داخلی چپ", exact=True).fill("16")
            self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())

            # Select the Button itself -> Inspector -> verify «جایگاه همین عنصر» section
            btn_pt = self._viewport_point(page, f'[data-composition-node="{btn_id}"]', rx=0.5, ry=0.5, scroll=True)
            page.mouse.click(btn_pt["x"], btn_pt["y"])
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت").click()
            expect(page.locator('[data-v43-self-align-heading="1"]')).to_contain_text("جایگاه همین عنصر")

            # Test all 9 positions and measure <= 1.0 CSS px error relative to cell content-box
            positions = [
                ("start", "left"), ("start", "center"), ("start", "right"),
                ("center", "left"), ("center", "center"), ("center", "right"),
                ("end", "left"), ("end", "center"), ("end", "right"),
            ]
            for v_pos, h_pos in positions:
                rev_pos = reload_draft().edit_revision
                self._wait_mutation(page, lambda vp=v_pos, hp=h_pos: page.locator(f'[data-v43-self-pos="{vp}:{hp}"]').click())
                self.assertEqual(reload_draft().edit_revision, rev_pos + 1)
                m = self._measure_element_in_cell(page, inner_top, btn_id)
                self.assertGreaterEqual(m["contentHeight"], 200)
                self.assertNotEqual(m["nodePosition"], "absolute")
                if h_pos == "left":
                    dx = abs(m["nodeLeft"] - m["contentLeft"])
                elif h_pos == "right":
                    dx = abs(m["nodeRight"] - m["contentRight"])
                else:
                    dx = abs(((m["nodeLeft"] + m["nodeRight"]) / 2) - ((m["contentLeft"] + m["contentRight"]) / 2))
                if v_pos == "start":
                    dy = abs(m["nodeTop"] - m["contentTop"])
                elif v_pos == "end":
                    dy = abs(m["nodeBottom"] - m["contentBottom"])
                else:
                    dy = abs(((m["nodeTop"] + m["nodeBottom"]) / 2) - ((m["contentTop"] + m["contentBottom"]) / 2))
                self.assertLessEqual(dx, 1.0, f"Horizontal error > 1px at {v_pos}:{h_pos}: {m}")
                self.assertLessEqual(dy, 1.0, f"Vertical error > 1px at {v_pos}:{h_pos}: {m}")

                # Verify parent cell alignment was NOT modified
                cell_style = reload_draft().composition["regions"][region_id]["nodes"][inner_top].get("style", {})
                self.assertNotIn("cell_inline_align", cell_style)
                self.assertNotIn("cell_block_align", cell_style)


            # Reset self alignment -> inherits parent cell cleanly
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-align-reset="1"]').click())
            btn_style_after_reset = reload_draft().composition["regions"][region_id]["nodes"][btn_id].get("style", {})
            self.assertNotIn("self_inline_align", btn_style_after_reset)
            self.assertNotIn("self_block_align", btn_style_after_reset)

            # Verify Draft Preview & Published Storefront render the placed composition cleanly
            layout_service.publish(self.store, user=self.user)
            pub_resp = self.client.get("/", HTTP_HOST=self.host)
            self.assertEqual(pub_resp.status_code, 200)
            pub_html = pub_resp.content.decode("utf-8")
            self.assertIn("sfb-composition", pub_html)
            self.assertNotIn("data-section-anchor", pub_html)
            self.assertNotIn("data-composition-region", pub_html)

            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
            browser.close()

    def test_v43_master_studio_registered_preset(self):
        from playwright.sync_api import expect, sync_playwright

        master_store = get_or_create_platform_master_store()
        preset_def = layout_preset_registry.get_layout_preset("clean_minimal")
        self.assertIsNotNone(preset_def)
        template = MasterCompositionTemplate.objects.create(
            store=master_store,
            name="قالب تست V4.3 مینیمال",
            registered_preset={"key": preset_def.key, "version": preset_def.version},
            draft={"schema_version": 1, "regions": {}},
        )
        platform_host = f"platformadmins.rastisi.localhost:{self.port}"
        master_url = f"http://{platform_host}/template-factory/studio/?master={template.pk}"
        console_errors = []
        page_errors = []

        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
            pc = Client(HTTP_HOST=platform_host)
            pc.force_login(self.user)
            context.add_cookies([{"name": "sessionid", "value": pc.cookies["sessionid"].value, "domain": "platformadmins.rastisi.localhost", "path": "/"}])
            page = context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(master_url, wait_until="networkidle")
            self._wait_canvas_ready(page)
            canvas = page.frame_locator("#canvasRoot iframe")

            # Find first visible registered commercial section anchor on canvas
            first_anchor = page.evaluate(
                """() => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    const secs = [...doc.querySelectorAll('[data-section-anchor]')];
                    const visible = secs.find(el => el.getBoundingClientRect().height > 10);
                    return (visible || secs[0])?.dataset.sectionAnchor || null;
                }"""
            )
            self.assertTrue(first_anchor, "Registered preset clean_minimal must emit data-section-anchor on commercial sections")

            # V42-05: Drag Container directly after first commercial section in Master Studio
            self._drag_panel_to_canvas(page, "container", f'[data-section-anchor="{first_anchor}"]', rx=0.5, ry=0.82, expect_nav=True)
            template.refresh_from_db()
            regions = template.draft["regions"]
            self.assertEqual(len(regions), 1)
            rid = next(iter(regions))
            self.assertEqual(regions[rid]["placement"], f"after_section:{first_anchor}")
            root_id = regions[rid]["root"]
            cell0 = regions[rid]["nodes"][root_id]["children"][0]

            # HUD Up arrow moves root container before first section
            btn_pt_root = self._viewport_point(page, f'[data-composition-node="{root_id}"] > [data-v4-container-select]', rx=0.5, ry=0.5, scroll=True)
            page.mouse.click(btn_pt_root["x"], btn_pt_root["y"])
            self.assertFalse(page.locator("#hudMoveUp").is_disabled())
            self._wait_mutation(page, lambda: page.locator("#hudMoveUp").click())
            template.refresh_from_db()
            self.assertEqual(template.draft["regions"][rid]["placement"], f"before_section:{first_anchor}")

            # V42-07: Insert button and apply independent self-alignment in Master Studio
            self._drag_panel_to_canvas(page, "button", f'[data-composition-node="{cell0}"]', rx=0.5, ry=0.5, expect_nav=True)
            template.refresh_from_db()
            btn_id = template.draft["regions"][rid]["nodes"][cell0]["children"][0]
            btn_pt = self._viewport_point(page, f'[data-composition-node="{btn_id}"]', rx=0.5, ry=0.5, scroll=True)
            page.mouse.click(btn_pt["x"], btn_pt["y"])
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت").click()
            expect(page.locator('[data-v43-self-align-heading="1"]')).to_contain_text("جایگاه همین عنصر")
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="end:left"]').click())
            template.refresh_from_db()
            btn_style = template.draft["regions"][rid]["nodes"][btn_id]["style"]
            self.assertEqual(btn_style["self_inline_align"], "left")
            self.assertEqual(btn_style["self_block_align"], "end")

            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
            browser.close()

    def test_v43_unified_ordering_consecutive_containers_and_breakpoints_customer_studio(self):
        """QA V4.3 Final: C1(after_section:A) + C2(before_section:B) 1-step swap, boundaries, Undo/Redo, F5, Preview/Published, 2-element no-overlap & Desktop/Tablet/Mobile independence."""
        from playwright.sync_api import expect, sync_playwright

        def reload_draft():
            self.draft.refresh_from_db()
            return self.draft

        def dom_page_order(page):
            return page.evaluate(
                """() => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    const els = [...doc.querySelectorAll('[data-section-anchor], [data-composition-region]')];
                    return els
                        .filter(el => !el.closest('[data-composition-region]') || el.hasAttribute('data-composition-region'))
                        .map(el => el.hasAttribute('data-composition-region')
                            ? ('R:' + el.dataset.compositionRegion)
                            : ('S:' + el.dataset.sectionAnchor));
                }"""
            )

        console_errors = []
        page_errors = []
        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = self._login_context(browser)
            page = context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"{self.base_url}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
            if page.locator("#modeProBtn").count() > 0:
                page.locator("#modeProBtn").click()
            self._wait_canvas_ready(page)

            canvas_anchors = page.evaluate(
                """() => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    return [...doc.querySelectorAll('[data-section-anchor]')]
                        .filter(el => !el.closest('[data-composition-region]'))
                        .map(el => ({anchor: el.dataset.sectionAnchor, h: el.getBoundingClientRect().height}));
                }"""
            )
            self.assertGreaterEqual(len(canvas_anchors), 2)
            vis_idx = next((i for i, a in enumerate(canvas_anchors) if a["h"] > 10 and i + 1 < len(canvas_anchors) and canvas_anchors[i + 1]["h"] > 10), 0)
            anchor_a = canvas_anchors[vis_idx]["anchor"]
            anchor_b = canvas_anchors[vis_idx + 1]["anchor"]

            # Place Container 1 at after_section:A and Container 2 at before_section:B
            self._drag_panel_to_canvas(page, "container", f'[data-section-anchor="{anchor_a}"]', rx=0.5, ry=0.82, expect_nav=True)
            draft = reload_draft()
            r1 = next(iter(draft.composition["regions"]))
            root1 = draft.composition["regions"][r1]["root"]
            self.assertEqual(draft.composition["regions"][r1]["placement"], f"after_section:{anchor_a}")

            self._drag_panel_to_canvas(page, "container", f'[data-section-anchor="{anchor_b}"]', rx=0.5, ry=0.35, expect_nav=True)
            draft = reload_draft()
            r2 = next(rid for rid in draft.composition["regions"] if rid != r1)
            root2 = draft.composition["regions"][r2]["root"]
            self.assertEqual(draft.composition["regions"][r2]["placement"], f"before_section:{anchor_b}")

            # Verify initial unified visual order: A -> R1 -> R2 -> B
            order0 = dom_page_order(page)
            self.assertLess(order0.index(f"S:{anchor_a}"), order0.index(f"R:{r1}"))
            self.assertLess(order0.index(f"R:{r1}"), order0.index(f"R:{r2}"))
            self.assertLess(order0.index(f"R:{r2}"), order0.index(f"S:{anchor_b}"))

            # EXACT QA REGRESSION: Pressing Down on R1 MUST swap ONLY with R2 (NOT jump to after_section:B!)
            pt1 = self._viewport_point(page, f'[data-composition-node="{root1}"] > [data-v4-container-select]', 0.5, 0.5, True)
            page.mouse.click(pt1["x"], pt1["y"])
            self.assertFalse(page.locator("#hudMoveDown").is_disabled())
            self._wait_mutation(page, lambda: page.locator("#hudMoveDown").click())
            draft = reload_draft()
            self.assertEqual(
                draft.composition["regions"][r1]["placement"],
                f"before_section:{anchor_b}",
                "R1 must swap ONLY with R2 in before_section:B, NEVER jump directly to after_section:B!",
            )
            self.assertLess(
                draft.composition["regions"][r2].get("order", 0),
                draft.composition["regions"][r1].get("order", 0),
                "R2 must now precede R1!",
            )
            order1 = dom_page_order(page)
            self.assertLess(order1.index(f"S:{anchor_a}"), order1.index(f"R:{r2}"))
            self.assertLess(order1.index(f"R:{r2}"), order1.index(f"R:{r1}"))
            self.assertLess(order1.index(f"R:{r1}"), order1.index(f"S:{anchor_b}"))

            # Second Down on R1 crosses ONLY section B -> after_section:B
            pt1 = self._viewport_point(page, f'[data-composition-node="{root1}"] > [data-v4-container-select]', 0.5, 0.5, True)
            page.mouse.click(pt1["x"], pt1["y"])
            self._wait_mutation(page, lambda: page.locator("#hudMoveDown").click())
            draft = reload_draft()
            self.assertEqual(draft.composition["regions"][r1]["placement"], f"after_section:{anchor_b}")

            # 1-step Undo restores [A, R2, R1, B]; 1-step Redo restores [A, R2, B, R1]
            self._wait_mutation(page, lambda: page.locator("#btnUndo").click())
            draft = reload_draft()
            self.assertEqual(draft.composition["regions"][r1]["placement"], f"before_section:{anchor_b}")
            order_undo = dom_page_order(page)
            self.assertLess(order_undo.index(f"R:{r2}"), order_undo.index(f"R:{r1}"))
            self.assertLess(order_undo.index(f"R:{r1}"), order_undo.index(f"S:{anchor_b}"))

            self._wait_mutation(page, lambda: page.locator("#btnRedo").click())
            draft = reload_draft()
            self.assertEqual(draft.composition["regions"][r1]["placement"], f"after_section:{anchor_b}")

            # Undo back to [A, R2, R1, B] and verify F5, Preview & Published preserve R2 before R1
            self._wait_mutation(page, lambda: page.locator("#btnUndo").click())
            page.reload(wait_until="networkidle")
            self._wait_canvas_ready(page)
            order_f5 = dom_page_order(page)
            self.assertLess(order_f5.index(f"R:{r2}"), order_f5.index(f"R:{r1}"))
            self.assertLess(order_f5.index(f"R:{r1}"), order_f5.index(f"S:{anchor_b}"))

            # Add distinguishing text into R2 and R1 so Preview & Published HTML order is verifiable
            c1 = reload_draft().composition["regions"][r1]["nodes"][root1]["children"][0]
            c2 = reload_draft().composition["regions"][r2]["nodes"][root2]["children"][0]
            self._drag_panel_to_canvas(page, "heading", f'[data-composition-node="{c2}"]', 0.5, 0.5, expect_nav=True)
            self._drag_panel_to_canvas(page, "button", f'[data-composition-node="{c1}"]', 0.5, 0.5, expect_nav=True)
            self._drag_panel_to_canvas(page, "heading", f'[data-composition-node="{c1}"]', 0.5, 0.5, expect_nav=True)
            draft = reload_draft()
            btn_id, hdg_id = draft.composition["regions"][r1]["nodes"][c1]["children"][:2]

            # Two independent elements in same cell (c1): distinct self-align with ZERO overlap & position != absolute
            pt_btn = self._viewport_point(page, f'[data-composition-node="{btn_id}"]', 0.5, 0.5, True)
            page.mouse.click(pt_btn["x"], pt_btn["y"])
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت").click()
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="end:left"]').click())
            # Switch to Tablet (768) & Mobile (390) to verify breakpoint independence
            page.locator("#deviceSelect").select_option("768")
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="center:center"]').click())
            page.locator("#deviceSelect").select_option("390")
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="start:right"]').click())
            page.locator("#deviceSelect").select_option("1440")
            draft = reload_draft()
            btn_node = draft.composition["regions"][r1]["nodes"][btn_id]
            self.assertEqual(btn_node["style"]["self_inline_align"], "left")
            self.assertEqual(btn_node["style"]["self_block_align"], "end")
            self.assertEqual(btn_node["overrides"]["tablet"]["style"]["self_inline_align"], "center")
            self.assertEqual(btn_node["overrides"]["tablet"]["style"]["self_block_align"], "center")
            self.assertEqual(btn_node["overrides"]["mobile"]["style"]["self_inline_align"], "right")
            self.assertEqual(btn_node["overrides"]["mobile"]["style"]["self_block_align"], "start")

            # Align heading independently to start:right and verify ZERO overlap between button and heading
            page.locator("#closeElementEditor").click()
            pt_hdg = self._viewport_point(page, f'[data-composition-node="{hdg_id}"]', 0.5, 0.5, True)
            page.mouse.click(pt_hdg["x"], pt_hdg["y"])
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت").click()
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="start:right"]').click())
            two_el = page.evaluate(
                """([aId, bId]) => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    const a = doc.querySelector('[data-composition-node="' + aId + '"]');
                    const b = doc.querySelector('[data-composition-node="' + bId + '"]');
                    const ar = a.getBoundingClientRect();
                    const br = b.getBoundingClientRect();
                    const ox = Math.max(0, Math.min(ar.right, br.right) - Math.max(ar.left, br.left));
                    const oy = Math.max(0, Math.min(ar.bottom, br.bottom) - Math.max(ar.top, br.top));
                    return {
                        overlapArea: ox * oy,
                        posA: doc.defaultView.getComputedStyle(a).position,
                        posB: doc.defaultView.getComputedStyle(b).position,
                    };
                }""",
                [btn_id, hdg_id],
            )
            self.assertEqual(two_el["overlapArea"], 0, f"Two elements in same cell overlapped! {two_el}")
            self.assertNotEqual(two_el["posA"], "absolute")
            self.assertNotEqual(two_el["posB"], "absolute")
            page.locator("#closeElementEditor").click()

            # Boundary checks: move R2 to very top (before_header) -> #hudMoveUp disabled
            for _ in range(4):
                pt2 = self._viewport_point(page, f'[data-composition-node="{root2}"] > [data-v4-container-select]', 0.5, 0.5, True)
                page.mouse.click(pt2["x"], pt2["y"])
                if page.locator("#hudMoveUp").is_disabled():
                    break
                self._wait_mutation(page, lambda: page.locator("#hudMoveUp").click())
            self.assertEqual(reload_draft().composition["regions"][r2]["placement"], "before_header")
            self.assertTrue(page.locator("#hudMoveUp").is_disabled(), "#hudMoveUp must be disabled at very top of page")

            # Preview & Published HTML preserve R2 before R1
            layout_service.publish(self.store, user=self.user)
            c_http = Client(HTTP_HOST=self.host)
            c_http.force_login(self.user)
            prev_html = c_http.get("/admin-portal/storefront-builder/preview/").content.decode("utf-8")
            self.assertIn("sfb-composition", prev_html)
            prev_editor_html = c_http.get("/admin-portal/storefront-builder/preview/?v4_canvas=1").content.decode("utf-8")
            self.assertLess(prev_editor_html.index(r2), prev_editor_html.index(r1))
            pub_resp = Client(HTTP_HOST=f"{self.store.slug}.rastisi.localhost:{self.port}").get("/")
            self.assertEqual(pub_resp.status_code, 200)
            self.assertIn("sfb-composition", pub_resp.content.decode("utf-8"))

            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
            browser.close()

    def test_v43_master_studio_unified_ordering_nested_selection_and_9pos_alignment(self):
        """QA V4.3 Final in Master Studio (clean_minimal): consecutive C1/C2 1-step swap, Undo/Redo, F5, Preview, nested cell click, 2-element no-overlap, all 9 positions <=1px & breakpoint independence."""
        from playwright.sync_api import expect, sync_playwright

        master_store = get_or_create_platform_master_store()
        preset_def = layout_preset_registry.get_layout_preset("clean_minimal")
        template = MasterCompositionTemplate.objects.create(
            store=master_store,
            name="قالب تست نهایی V4.3 مینیمال",
            registered_preset={"key": preset_def.key, "version": preset_def.version},
            draft={"schema_version": 1, "regions": {}},
        )
        platform_host = f"platformadmins.rastisi.localhost:{self.port}"
        master_url = f"http://{platform_host}/template-factory/studio/?master={template.pk}"
        console_errors = []
        page_errors = []

        with patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}), sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
            pc = Client(HTTP_HOST=platform_host)
            pc.force_login(self.user)
            context.add_cookies([{"name": "sessionid", "value": pc.cookies["sessionid"].value, "domain": "platformadmins.rastisi.localhost", "path": "/"}])
            page = context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(master_url, wait_until="networkidle")
            self._wait_canvas_ready(page)

            # Get two consecutive commercial section anchors (with visible height)
            anchors = page.evaluate(
                """() => {
                    const doc = document.querySelector('#canvasRoot iframe').contentDocument;
                    return [...doc.querySelectorAll('[data-section-anchor]')]
                        .map(el => ({anchor: el.dataset.sectionAnchor, h: el.getBoundingClientRect().height}));
                }"""
            )
            vis_idx = next(i for i, a in enumerate(anchors) if a["h"] > 10 and i + 1 < len(anchors) and anchors[i + 1]["h"] > 10)
            anchor_a = anchors[vis_idx]["anchor"]
            anchor_b = anchors[vis_idx + 1]["anchor"]

            # Place C1 at after_section:A and C2 at before_section:B
            self._drag_panel_to_canvas(page, "container", f'[data-section-anchor="{anchor_a}"]', rx=0.5, ry=0.82, expect_nav=True)
            template.refresh_from_db()
            r1 = next(iter(template.draft["regions"]))
            root1 = template.draft["regions"][r1]["root"]
            self.assertEqual(template.draft["regions"][r1]["placement"], f"after_section:{anchor_a}")

            self._drag_panel_to_canvas(page, "container", f'[data-section-anchor="{anchor_b}"]', rx=0.5, ry=0.35, expect_nav=True)
            template.refresh_from_db()
            r2 = next(rid for rid in template.draft["regions"] if rid != r1)
            root2 = template.draft["regions"][r2]["root"]
            self.assertEqual(template.draft["regions"][r2]["placement"], f"before_section:{anchor_b}")

            # EXACT QA REGRESSION in Master Studio: Down on R1 swaps ONLY with R2 (NOT after_section:B)
            pt1 = self._viewport_point(page, f'[data-composition-node="{root1}"] > [data-v4-container-select]', 0.5, 0.5, True)
            page.mouse.click(pt1["x"], pt1["y"])
            self._wait_mutation(page, lambda: page.locator("#hudMoveDown").click())
            template.refresh_from_db()
            self.assertEqual(template.draft["regions"][r1]["placement"], f"before_section:{anchor_b}")
            self.assertLess(
                template.draft["regions"][r2].get("order", 0),
                template.draft["regions"][r1].get("order", 0),
            )

            # Undo & Redo + F5 in Master Studio
            self._wait_mutation(page, lambda: page.locator("#btnUndo").click())
            template.refresh_from_db()
            self.assertEqual(template.draft["regions"][r1]["placement"], f"after_section:{anchor_a}")
            self._wait_mutation(page, lambda: page.locator("#btnRedo").click())
            template.refresh_from_db()
            self.assertEqual(template.draft["regions"][r1]["placement"], f"before_section:{anchor_b}")
            page.reload(wait_until="networkidle")
            self._wait_canvas_ready(page)

            # Master Preview preserves R2 before R1
            iframe_url = page.evaluate("() => { const u = new URL(document.querySelector('#canvasRoot iframe').src); return u.pathname + u.search; }")
            prev_resp = pc.get(iframe_url.replace("&v4_canvas=1", "").replace("?v4_canvas=1&", "?").replace("?v4_canvas=1", ""))
            self.assertEqual(prev_resp.status_code, 200)
            self.assertIn("sfb-composition", prev_resp.content.decode("utf-8"))
            canvas_resp = pc.get(iframe_url)
            self.assertEqual(canvas_resp.status_code, 200)
            canvas_html = canvas_resp.content.decode("utf-8")
            self.assertLess(canvas_html.index(r2), canvas_html.index(r1))

            # Direct nested-cell selection in Master Studio (2-col -> left cell empty click -> 2-row nested split)
            pt1 = self._viewport_point(page, f'[data-composition-node="{root1}"] > [data-v4-container-select]', 0.5, 0.5, True)
            page.mouse.click(pt1["x"], pt1["y"])
            page.locator("#hudLayout").click()
            self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ستون").click())
            template.refresh_from_db()
            right_cell, left_cell = template.draft["regions"][r1]["nodes"][root1]["children"]
            pt_left = self._viewport_point(page, f'[data-composition-node="{left_cell}"]', 0.5, 0.5, True)
            page.mouse.click(pt_left["x"], pt_left["y"])
            expect(page.locator("#hudTag")).to_contain_text("خانه 2 (چپ)")
            page.locator("#hudLayout").click()
            self._wait_mutation(page, lambda: page.get_by_role("button", name="2 ردیف").click())
            template.refresh_from_db()
            nested_id = template.draft["regions"][r1]["nodes"][left_cell]["children"][0]
            inner_top, inner_bottom = template.draft["regions"][r1]["nodes"][nested_id]["children"]
            pt_bot = self._viewport_point(page, f'[data-composition-node="{inner_bottom}"]', 0.5, 0.5, True)
            page.mouse.click(pt_bot["x"], pt_bot["y"])
            expect(page.locator("#hudTag")).to_contain_text("ردیف 2 (پایین)")
            page.locator("#hudSelectParent").click()
            expect(page.locator("#hudTag")).to_contain_text("کانتینر تودرتو")

            # Real 9-position geometry measurement (<= 1.0 CSS px) + reset + 2 elements no-overlap + breakpoint independence in Master Studio
            self._drag_panel_to_canvas(page, "button", f'[data-composition-node="{right_cell}"]', 0.5, 0.5, expect_nav=True)
            template.refresh_from_db()
            btn_id = template.draft["regions"][r1]["nodes"][right_cell]["children"][0]
            # Ensure right_cell has >= 240px min-height and 16px padding so vertical alignment is genuinely tested
            canvas = page.frame_locator("#canvasRoot iframe")
            canvas.locator(f'[data-composition-node="{right_cell}"] > [data-v42-cell-select]').click()
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_label("ارتفاع", exact=True).select_option("hug")
            page.locator("#elementEditor").get_by_label("حداقل ارتفاع", exact=True).fill("240")
            page.locator("#elementEditor").get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.locator("#elementEditor").get_by_label("فاصله داخلی بالا", exact=True).fill("16")
            page.locator("#elementEditor").get_by_label("فاصله داخلی راست", exact=True).fill("16")
            page.locator("#elementEditor").get_by_label("فاصله داخلی پایین", exact=True).fill("16")
            page.locator("#elementEditor").get_by_label("فاصله داخلی چپ", exact=True).fill("16")
            self._wait_mutation(page, lambda: page.locator("#doneElementEditor").click())

            pt_btn = self._viewport_point(page, f'[data-composition-node="{btn_id}"]', 0.5, 0.5, True)
            page.mouse.click(pt_btn["x"], pt_btn["y"])
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت").click()
            expect(page.locator('[data-v43-self-align-heading="1"]')).to_contain_text("جایگاه همین عنصر")
            for v_pos in ("start", "center", "end"):
                for h_pos in ("right", "center", "left"):
                    self._wait_mutation(page, lambda vp=v_pos, hp=h_pos: page.locator(f'[data-v43-self-pos="{vp}:{hp}"]').click())
                    m = self._measure_element_in_cell(page, right_cell, btn_id)
                    self.assertNotEqual(m["nodePosition"], "absolute")
                    self.assertGreater(m["contentHeight"], m["nodeHeight"] + 80.0, "Master cell must be taller than button")
                    c_mid_x = (m["contentLeft"] + m["contentRight"]) / 2.0
                    c_mid_y = (m["contentTop"] + m["contentBottom"]) / 2.0
                    n_mid_x = (m["nodeLeft"] + m["nodeRight"]) / 2.0
                    n_mid_y = (m["nodeTop"] + m["nodeBottom"]) / 2.0
                    dx = abs(m["nodeRight"] - m["contentRight"]) if h_pos == "right" else (abs(m["nodeLeft"] - m["contentLeft"]) if h_pos == "left" else abs(n_mid_x - c_mid_x))
                    dy = abs(m["nodeTop"] - m["contentTop"]) if v_pos == "start" else (abs(m["nodeBottom"] - m["contentBottom"]) if v_pos == "end" else abs(n_mid_y - c_mid_y))
                    self.assertLessEqual(dx, 1.0, f"Master Studio {v_pos}:{h_pos} horizontal error {dx} > 1px")
                    self.assertLessEqual(dy, 1.0, f"Master Studio {v_pos}:{h_pos} vertical error {dy} > 1px")

            # Two independent elements in the same cell with 0px overlap (no position:absolute)
            page.locator("#doneElementEditor").click()
            self._drag_panel_to_canvas(page, "text", f'[data-composition-node="{right_cell}"]', 0.5, 0.2, expect_nav=True)
            template.refresh_from_db()
            rc_children = template.draft["regions"][r1]["nodes"][right_cell]["children"]
            self.assertEqual(len(rc_children), 2)
            txt_id = next(cid for cid in rc_children if cid != btn_id)
            m_btn = self._measure_element_in_cell(page, right_cell, btn_id)
            m_txt = self._measure_element_in_cell(page, right_cell, txt_id)
            self.assertNotEqual(m_btn["nodePosition"], "absolute")
            self.assertNotEqual(m_txt["nodePosition"], "absolute")
            overlap_y = min(m_btn["nodeBottom"], m_txt["nodeBottom"]) - max(m_btn["nodeTop"], m_txt["nodeTop"])
            self.assertLessEqual(overlap_y, 0.5, f"Two elements in Master Studio cell must not overlap (overlap_y={overlap_y})")

            # Re-select button & Reset to inherit
            pt_btn2 = self._viewport_point(page, f'[data-composition-node="{btn_id}"]', 0.5, 0.5, True)
            page.mouse.click(pt_btn2["x"], pt_btn2["y"])
            page.locator("#hudEdit").click()
            page.locator("#elementEditor").get_by_role("tab", name="چیدمان و موقعیت").click()
            self._wait_mutation(page, lambda: page.locator("[data-v43-self-align-reset]").click())
            template.refresh_from_db()
            self.assertNotIn("self_inline_align", template.draft["regions"][r1]["nodes"][btn_id].get("style", {}))

            # Breakpoint independence in Master Studio
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="end:left"]').click())
            page.locator("#deviceSelect").select_option("768")
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="center:center"]').click())
            page.locator("#deviceSelect").select_option("390")
            self._wait_mutation(page, lambda: page.locator('[data-v43-self-pos="start:right"]').click())
            page.locator("#deviceSelect").select_option("1440")
            template.refresh_from_db()
            bn = template.draft["regions"][r1]["nodes"][btn_id]
            self.assertEqual(bn["style"]["self_inline_align"], "left")
            self.assertEqual(bn["overrides"]["tablet"]["style"]["self_inline_align"], "center")
            self.assertEqual(bn["overrides"]["mobile"]["style"]["self_inline_align"], "right")

            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
            browser.close()
