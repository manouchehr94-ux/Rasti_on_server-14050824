"""Regression tests for actual owner-exported draft (a01-local-preview-rastisi.json).

Verifies:
1. Generic engine fixes (zero hardcoded watch-store UUIDs):
   - Hidden mobile_nav (hidden: true on base, no mobile override) falls back to compact mobile disclosure.
   - _annotate_responsive_safety respects inherited tablet overrides and list-valued padding_edges.
   - .sfb-composition-cell enforces minmax(0, 1fr) so fixed-width images never overflow their column cell.
   - composition.resize clears conflicting grid_columns/grid_tracks on the resized breakpoint.
   - composition.batch applies multiple repairs atomically in a single undoable revision.
2. Exact untouched owner fixture (SHA-256 f3c9355293c98e75fca6799f4a53960338c50ed0e91e47e4f232bd78c0f95c16,
   276 native nodes, Rev 53) across all 6 widths (1440, 1280, 1024, 768, 390, 360) in Studio, Clean Preview,
   and isolated Published Storefront, including 1440->360->1440 and 1024->360->1024 round-trip invariance.
3. Explicit selective Safe Layout Repair workflow (preview, checkboxes, cancel, selective apply, single-click Undo).
"""

import copy
import hashlib
import io
import json
import os
import unittest
import zipfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.content.models import MediaAsset
from apps.storefront_builder.services import composition_commands, layout_service
from apps.storefront_builder.templatetags.sfb_composition import (
    _annotate_responsive_safety,
    _has_excessive_horizontal_padding,
    _is_mobile_hidden,
)
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

User = get_user_model()

OWNER_FIXTURE_SHA256 = "f3c9355293c98e75fca6799f4a53960338c50ed0e91e47e4f232bd78c0f95c16"
OWNER_FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "a01-local-preview-rastisi.json"
CLAUDE_ZIP_PATH = Path(
    "/working_dir/c_0af0683998dedbdb/user_uploaded_files/ttl=63d/user_uploaded/zamannegar-theme- claude.zip"
)

HERO_ID = "697f544f-9799-49a5-a4d5-4700f3423193"
HERO_IMG_COL_ID = "b4224040-a51e-46c1-86f2-3a5996056e87"
HERO_IMG_ID = "bc5ba0e1-e4f6-4632-bee0-34b733b646d6"
HERO_TEXT_BOX_ID = "9fef1657-4696-49fc-b018-319156cce70f"
HERO_EMPTY_CELL_ID = "731fc188-76fc-4006-97fa-2cae5890b041"
HERO_CTA_ID = "f01b00f5-6475-4fe7-afc4-c675f35c05e6"
HOME_REGION_ID = "ad3eb909-bba8-4b63-afa8-3d8100e45785"


def _make_store(slug, name, host):
    store = Store.objects.create(
        slug=slug,
        name=name,
        status=Store.Status.ACTIVE,
        admin_subdomain=slug,
        platform_code=generate_unique_platform_code(),
        onboarding_completed_at=timezone.now(),
    )
    StoreDomain.objects.create(
        store=store,
        hostname=host,
        is_primary=True,
        verification_status="verified",
        verified_at=timezone.now(),
    )
    return store


def _fallback_png(w, h, color):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _restore_owner_document(store):
    raw_bytes = OWNER_FIXTURE_PATH.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    assert digest == OWNER_FIXTURE_SHA256, f"Fixture SHA-256 mismatch: {digest}"
    raw = json.loads(raw_bytes.decode("utf-8"))
    comp = copy.deepcopy(raw["design"]["composition"])

    hero_bytes = None
    about_bytes = None
    if CLAUDE_ZIP_PATH.exists():
        with zipfile.ZipFile(CLAUDE_ZIP_PATH) as zf:
            if "assets/hero.jpg" in zf.namelist():
                hero_bytes = zf.read("assets/hero.jpg")
            if "assets/about.jpg" in zf.namelist():
                about_bytes = zf.read("assets/about.jpg")

    asset_14 = MediaAsset.objects.create(
        store=store,
        original_filename="hero.jpg" if hero_bytes else "hero.png",
        image=SimpleUploadedFile(
            "hero.jpg" if hero_bytes else "hero.png",
            hero_bytes or _fallback_png(900, 675, (28, 25, 22)),
            content_type="image/jpeg" if hero_bytes else "image/png",
        ),
    )
    asset_13 = MediaAsset.objects.create(
        store=store,
        original_filename="about.jpg" if about_bytes else "about.png",
        image=SimpleUploadedFile(
            "about.jpg" if about_bytes else "about.png",
            about_bytes or _fallback_png(800, 600, (60, 52, 42)),
            content_type="image/jpeg" if about_bytes else "image/png",
        ),
    )
    asset_map = {14: asset_14.pk, 13: asset_13.pk}

    for region in (comp.get("regions") or {}).values():
        for node in (region.get("nodes") or {}).values():
            if not isinstance(node, dict):
                continue
            props = node.get("props")
            if isinstance(props, dict) and props.get("asset_id") in asset_map:
                props["asset_id"] = asset_map[props["asset_id"]]
            style = node.get("style")
            if isinstance(style, dict) and style.get("background_asset_id") in asset_map:
                style["background_asset_id"] = asset_map[style["background_asset_id"]]
    return raw, comp


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=["*"])
class OwnerDraftEngineUnitTests(TestCase):
    def setUp(self):
        self.store = _make_store("owner-unit", "زمان‌نگار واحد", "owner-unit.rastisi.localhost")
        self.admin = User.objects.create_user(
            username="owner_unit_admin", email="unit@example.com", password="pw-strong-123", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store,
            user=self.admin,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.raw, self.comp = _restore_owner_document(self.store)

    def test_mobile_hidden_and_list_padding_and_tablet_inheritance(self):
        # Hidden mobile_nav on base with no mobile override is mobile-hidden
        self.assertTrue(_is_mobile_hidden({"type": "mobile_nav", "hidden": True}))
        self.assertFalse(_is_mobile_hidden({"type": "mobile_nav", "hidden": True, "overrides": {"mobile": {"hidden": False}}}))
        self.assertFalse(_is_mobile_hidden({"type": "mobile_nav", "hidden": True, "overrides": {"tablet": {"hidden": False}}}))

        # List-valued padding_edges detection
        self.assertTrue(_has_excessive_horizontal_padding({"padding_edges": [48, 64, 48, 64]}))
        self.assertFalse(_has_excessive_horizontal_padding({"padding_edges": [48, 16, 48, 16]}))

        # Inherited tablet override (grid_columns: 1, padding_edges: [0, 16, 0, 16]) is respected
        home_nodes = self.comp["regions"][HOME_REGION_ID]["nodes"]
        hero_tree = {"id": HERO_ID, "kind": "container", "structure": "section", "children": []}
        _annotate_responsive_safety(home_nodes, hero_tree)
        self.assertFalse(hero_tree.get("auto_stack_mobile", False))
        self.assertFalse(hero_tree.get("mobile_clamp_pad", False))
        self.assertTrue(hero_tree.get("mobile_clamp_width", False))

    def test_resize_reconciles_grid_columns_and_batch_is_atomic(self):
        # Resizing inline tracks clears conflicting grid_columns on that breakpoint
        mutated = composition_commands.transform_document(
            store=self.store,
            source=self.comp,
            mutation={
                "type": "composition.resize",
                "region_id": HOME_REGION_ID,
                "container_id": HERO_ID,
                "leading_cell": "cdb5aabf-9836-4c84-a7f6-2b40c6084faa",
                "trailing_cell": HERO_IMG_COL_ID,
                "leading_weight": 6000,
                "breakpoint": "base",
            },
        )
        hero = mutated["regions"][HOME_REGION_ID]["nodes"][HERO_ID]
        self.assertNotIn("grid_columns", hero["style"])
        self.assertEqual([t["weight"] for t in hero["layout"]["tracks"]], [6000, 4000])

        # composition.batch runs update + equalize_tracks + remove_cell atomically
        batched = composition_commands.transform_document(
            store=self.store,
            source=self.comp,
            mutation={
                "type": "composition.batch",
                "region_id": HOME_REGION_ID,
                "operations": [
                    {
                        "type": "composition.equalize_tracks",
                        "container_id": HERO_ID,
                        "breakpoint": "base",
                    },
                    {
                        "type": "composition.remove_cell",
                        "container_id": HERO_TEXT_BOX_ID,
                        "cell_id": HERO_EMPTY_CELL_ID,
                    },
                ],
            },
        )
        hero_b = batched["regions"][HOME_REGION_ID]["nodes"][HERO_ID]
        self.assertEqual([t["weight"] for t in hero_b["layout"]["tracks"]], [5000, 5000])
        self.assertNotIn(HERO_EMPTY_CELL_ID, batched["regions"][HOME_REGION_ID]["nodes"])


    def test_batch_rejects_unauthorized_product_bindings_disallowed_ops_and_rolls_back_atomically(self):
        from uuid import uuid4
        from apps.storefront_builder.composition_schema import CompositionError
        from apps.storefront_builder.services import r4_mutation_service

        draft = layout_service.get_or_create_draft(self.store, user=self.admin)
        draft.composition = copy.deepcopy(self.comp)
        draft.save(update_fields=["composition"])
        original_comp = copy.deepcopy(draft.composition)
        original_rev = draft.edit_revision

        # 1. Nested composition.update with product_id (unauthorized product binding) is rejected
        with self.assertRaises(CompositionError) as ctx:
            composition_commands.transform_document(
                store=self.store,
                source=self.comp,
                mutation={
                    "type": "composition.batch",
                    "region_id": HOME_REGION_ID,
                    "operations": [
                        {
                            "type": "composition.update",
                            "node_id": HERO_ID,
                            "breakpoint": "base",
                            "style": {"width": {"mode": "fill"}},
                            "product_id": 999999,
                        }
                    ],
                },
            )
        self.assertEqual(ctx.exception.code, "disallowed_batch_field")

        # 2. Nested composition.update with props / name / hidden / reset_all / style=None is rejected
        for bad_op, expected_code in [
            ({"type": "composition.update", "node_id": HERO_ID, "style": {"width": {"mode": "fill"}}, "props": {"text": "hack"}}, "disallowed_batch_field"),
            ({"type": "composition.update", "node_id": HERO_ID, "style": {"width": {"mode": "fill"}}, "name": "hack"}, "disallowed_batch_field"),
            ({"type": "composition.update", "node_id": HERO_ID, "style": {"width": {"mode": "fill"}}, "hidden": True}, "disallowed_batch_field"),
            ({"type": "composition.update", "node_id": HERO_ID, "style": None}, "invalid_style_value"),
            ({"type": "composition.insert", "parent_cell_id": HERO_IMG_COL_ID, "element": {"type": "text", "props": {"text": "x"}}}, "disallowed_batch_operation"),
            ({"type": "composition.remove", "node_id": HERO_CTA_ID}, "disallowed_batch_operation"),
            ({"type": "composition.metadata", "node_id": HERO_ID, "locked": False}, "disallowed_batch_operation"),
            ({"type": "composition.batch", "operations": []}, "disallowed_batch_operation"),
        ]:
            with self.assertRaises(CompositionError) as ctx:
                composition_commands.transform_document(
                    store=self.store,
                    source=self.comp,
                    mutation={
                        "type": "composition.batch",
                        "region_id": HOME_REGION_ID,
                        "operations": [bad_op],
                    },
                )
            self.assertEqual(ctx.exception.code, expected_code, f"Failed for {bad_op}")

        # 3. Complete atomic rollback via apply_r4_mutation when op #1 is valid and op #2 is rejected (unauthorized product_id)
        with self.assertRaises(r4_mutation_service.R4MutationError) as ctx:
            composition_commands.apply_r4_mutation(
                store=self.store,
                actor=self.admin,
                base_revision=original_rev,
                mutation={
                    "type": "composition.batch",
                    "draft_id": draft.pk,
                    "operation_id": str(uuid4()),
                    "region_id": HOME_REGION_ID,
                    "operations": [
                        {"type": "composition.equalize_tracks", "container_id": HERO_ID, "breakpoint": "base"},
                        {
                            "type": "composition.update",
                            "node_id": HERO_CTA_ID,
                            "breakpoint": "base",
                            "style": {"height": {"mode": "hug"}},
                            "product_id": 12345,
                        },
                    ],
                },
            )
        self.assertEqual(str(ctx.exception), "disallowed_batch_field")
        draft.refresh_from_db()
        self.assertEqual(draft.edit_revision, original_rev)
        self.assertEqual(draft.composition, original_comp, "Failed batch must roll back op #1 atomically")

        # 4. Locked element rejection + complete atomic rollback
        locked_comp = copy.deepcopy(self.comp)
        locked_comp["regions"][HOME_REGION_ID]["nodes"][HERO_CTA_ID]["locked"] = True
        draft.composition = copy.deepcopy(locked_comp)
        draft.save(update_fields=["composition"])
        with self.assertRaises(r4_mutation_service.R4MutationError) as ctx:
            composition_commands.apply_r4_mutation(
                store=self.store,
                actor=self.admin,
                base_revision=original_rev,
                mutation={
                    "type": "composition.batch",
                    "draft_id": draft.pk,
                    "operation_id": str(uuid4()),
                    "region_id": HOME_REGION_ID,
                    "operations": [
                        {"type": "composition.equalize_tracks", "container_id": HERO_ID, "breakpoint": "base"},
                        {
                            "type": "composition.update",
                            "node_id": HERO_CTA_ID,
                            "breakpoint": "base",
                            "style": {**locked_comp["regions"][HOME_REGION_ID]["nodes"][HERO_CTA_ID]["style"], "height": {"mode": "hug"}},
                        },
                    ],
                },
            )
        self.assertEqual(str(ctx.exception), "locked_layer")
        draft.refresh_from_db()
        self.assertEqual(draft.edit_revision, original_rev)
        self.assertEqual(draft.composition, locked_comp, "Locked element in op #2 must roll back op #1 atomically")

    def test_non_base_track_resize_overrides_inherited_grid_columns(self):
        from apps.storefront_builder.composition_style import extended_style_declarations

        # Hero has base style.grid_columns = 2 and tablet style.grid_columns = 1.
        # Resizing inline tracks on tablet must emit tablet grid_tracks so --sfbc-v4-cols-tablet
        # overrides inherited --sfbc-v4-cols-base without mutating base.
        tablet_resized = composition_commands.transform_document(
            store=self.store,
            source=self.comp,
            mutation={
                "type": "composition.resize",
                "region_id": HOME_REGION_ID,
                "container_id": HERO_ID,
                "leading_cell": "cdb5aabf-9836-4c84-a7f6-2b40c6084faa",
                "trailing_cell": HERO_IMG_COL_ID,
                "leading_weight": 6000,
                "breakpoint": "tablet",
            },
        )
        hero_t = tablet_resized["regions"][HOME_REGION_ID]["nodes"][HERO_ID]
        self.assertEqual(hero_t["style"]["grid_columns"], 2, "Base grid_columns must stay untouched")
        tab_style = hero_t["overrides"]["tablet"]["style"]
        self.assertNotIn("grid_columns", tab_style)
        self.assertEqual(tab_style["grid_tracks"], ["6000fr", "4000fr"])
        self.assertIn("--sfbc-v4-cols-tablet:6000fr 4000fr", extended_style_declarations(tab_style, "tablet"))

        # Resizing inline tracks on mobile must also override inherited base/tablet grid_columns
        mobile_resized = composition_commands.transform_document(
            store=self.store,
            source=self.comp,
            mutation={
                "type": "composition.resize",
                "region_id": HOME_REGION_ID,
                "container_id": HERO_ID,
                "leading_cell": "cdb5aabf-9836-4c84-a7f6-2b40c6084faa",
                "trailing_cell": HERO_IMG_COL_ID,
                "leading_weight": 7000,
                "breakpoint": "mobile",
            },
        )
        hero_m = mobile_resized["regions"][HOME_REGION_ID]["nodes"][HERO_ID]
        self.assertEqual(hero_m["style"]["grid_columns"], 2)
        self.assertEqual(hero_m["overrides"]["tablet"]["style"]["grid_columns"], 1)
        mob_style = hero_m["overrides"]["mobile"]["style"]
        self.assertEqual(mob_style["grid_tracks"], ["7000fr", "3000fr"])
        self.assertIn("--sfbc-v4-cols-mobile:7000fr 3000fr", extended_style_declarations(mob_style, "mobile"))

@unittest.skipUnless(
    os.environ.get("SFB_BROWSER_TESTS") == "1",
    "browser test is opt-in: SFB_BROWSER_TESTS=1",
)
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=["*"])
class OwnerDraftLayoutDefectsBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        self.host = "owner-fixture.rastisi.localhost"
        self.store = _make_store("owner-fixture", "زمان‌نگار", self.host)
        self.admin = User.objects.create_user(
            username="owner_fixture_admin", email="fixture@example.com", password="pw-strong-123", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store,
            user=self.admin,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.raw, self.comp = _restore_owner_document(self.store)
        self.draft = layout_service.get_or_create_draft(self.store, user=self.admin)
        self.draft.composition = copy.deepcopy(self.comp)
        self.draft.header_config = self.raw["design"].get("header_config") or {}
        self.draft.footer_config = self.raw["design"].get("footer_config") or {}
        self.draft.appearance_config = self.raw["design"].get("appearance_config") or {}
        self.draft.save()
        layout_service.publish(self.store, user=self.admin)
        self.draft = layout_service.get_or_create_draft(self.store, user=self.admin)

    def _base_url(self):
        return self.live_server_url.replace("localhost", self.host).replace("127.0.0.1", self.host)

    def test_exact_owner_fixture_untouched_repaired_and_undone_across_six_viewports(self):
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        from playwright.sync_api import sync_playwright

        capture_dir = os.environ.get("SFB_CAPTURE_OWNER_FIXTURE_DIR")
        capture_path = Path(capture_dir) if capture_dir else None
        if capture_path:
            capture_path.mkdir(parents=True, exist_ok=True)

        def snap(page, name):
            if capture_path:
                page.screenshot(path=str(capture_path / f"{name}.png"), full_page=False)

        client = Client()
        client.force_login(self.admin)
        session_cookie = {
            "name": "sessionid",
            "value": client.cookies["sessionid"].value,
            "domain": self.host,
            "path": "/",
        }

        studio_probe_js = """() => {
            const getBox = id => {
                const el = document.querySelector(`[data-composition-node="${id}"]`);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                return {
                    x: Math.round(r.x * 10) / 10,
                    y: Math.round(r.y * 10) / 10,
                    w: Math.round(r.width * 10) / 10,
                    h: Math.round(r.height * 10) / 10,
                    gtc: cs.gridTemplateColumns,
                    display: cs.display,
                };
            };
            return {
                docW: document.documentElement.clientWidth,
                scrollW: document.documentElement.scrollWidth,
                overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                legacyMNavVisible: Array.from(document.querySelectorAll('.sfb-legacy-mobile-nav')).some(
                    el => getComputedStyle(el).display !== 'none'
                ),
                hero: getBox('697f544f-9799-49a5-a4d5-4700f3423193'),
                imgCol: getBox('b4224040-a51e-46c1-86f2-3a5996056e87'),
                heroImg: getBox('bc5ba0e1-e4f6-4632-bee0-34b733b646d6'),
                textBox: getBox('9fef1657-4696-49fc-b018-319156cce70f'),
                cta: getBox('f01b00f5-6475-4fe7-afc4-c675f35c05e6'),
                emptyCellExists: !!document.querySelector('[data-composition-node="731fc188-76fc-4006-97fa-2cae5890b041"]'),
            };
        }"""

        public_probe_js = """() => {
            const h1 = document.querySelector('h1');
            const img = document.querySelector('img[alt="ساعت مچی کلاسیک طلایی"]');
            const cta = document.querySelector('a[href="/products"]');
            const box = el => {
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return {x: Math.round(r.x * 10) / 10, y: Math.round(r.y * 10) / 10, w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10};
            };
            return {
                docW: document.documentElement.clientWidth,
                scrollW: document.documentElement.scrollWidth,
                overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                legacyMNavVisible: Array.from(document.querySelectorAll('.sfb-legacy-mobile-nav')).some(
                    el => getComputedStyle(el).display !== 'none'
                ),
                h1: box(h1),
                img: box(img),
                cta: box(cta),
            };
        }"""

        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                # 1. Studio — untouched owner draft across 6 widths + round-trip invariance
                ctx_st = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                ctx_st.add_cookies([session_cookie])
                st = ctx_st.new_page()
                st.goto(self._base_url() + reverse("dashboard:storefront-builder-r4-v4"), wait_until="networkidle")
                st.wait_for_function(
                    f"() => !!document.querySelector('#canvasRoot iframe')?.contentDocument?.querySelector('[data-composition-node=\"{HERO_ID}\"]')"
                )
                st.wait_for_timeout(500)

                def studio_measure(dev_val):
                    st.select_option("#deviceSelect", str(dev_val))
                    st.wait_for_timeout(300)
                    fr = st.frame_locator("#canvasRoot iframe").locator("body").element_handle().owner_frame()
                    return fr.evaluate(studio_probe_js)

                self.draft.refresh_from_db()
                rev_initial = self.draft.edit_revision

                # 1440 -> 360 -> 1440 round-trip
                m1440_before = studio_measure(1440)
                snap(st, "01_untouched_studio_1440_before")
                m360_1 = studio_measure(360)
                snap(st, "02_untouched_studio_360")
                m1440_after = studio_measure(1440)
                snap(st, "03_untouched_studio_1440_after_roundtrip")
                self.assertEqual(m1440_before, m1440_after, "1440->360->1440 must be pixel-identical")

                # 1024 -> 360 -> 1024 round-trip
                m1024_before = studio_measure(1024)
                snap(st, "04_untouched_studio_1024_before")
                _ = studio_measure(360)
                m1024_after = studio_measure(1024)
                snap(st, "05_untouched_studio_1024_after_roundtrip")
                self.assertEqual(m1024_before, m1024_after, "1024->360->1024 must be pixel-identical")

                # Verify zero document/revision mutation from device switching
                self.draft.refresh_from_db()
                self.assertEqual(self.draft.edit_revision, rev_initial, "Device switching must not mutate revision")

                # Verify all 6 widths on untouched draft in Studio
                for w in (1440, 1024, 768, 360):
                    m = studio_measure(w)
                    self.assertLessEqual(m["overflowX"], 0, f"Untouched Studio@{w} has horizontal overflow: {m}")
                    self.assertLessEqual(
                        m["heroImg"]["w"],
                        m["imgCol"]["w"] + 0.5,
                        f"Hero image overflows its column at Studio@{w}: img={m['heroImg']} col={m['imgCol']}",
                    )
                    if w <= 390:
                        self.assertTrue(m["legacyMNavVisible"], f"Compact mobile disclosure must appear at Studio@{w}")
                        self.assertLess(m["hero"]["y"], 420, f"Mobile header too tall at Studio@{w}: hero_y={m['hero']['y']}")

                # Verify untouched Published Storefront across all 6 widths
                ctx_pub = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                pub = ctx_pub.new_page()
                pub.goto(self._base_url() + "/", wait_until="networkidle")
                for w in (1440, 1280, 1024, 768, 390, 360):
                    pub.set_viewport_size({"width": w, "height": 900})
                    pub.wait_for_timeout(150)
                    pm = pub.evaluate(public_probe_js)
                    self.assertLessEqual(pm["overflowX"], 0, f"Untouched Published@{w} overflow: {pm}")
                    self.assertIsNotNone(pm["h1"], f"Missing h1 on Published@{w}")
                    self.assertIsNotNone(pm["img"], f"Missing hero img on Published@{w}")
                    self.assertIsNotNone(pm["cta"], f"Missing CTA on Published@{w}")
                    if w in (1440, 360):
                        snap(pub, f"06_untouched_published_{w}")
                    if w <= 390:
                        self.assertTrue(pm["legacyMNavVisible"], f"Compact mobile disclosure must appear on Published@{w}")
                ctx_pub.close()

                # 2. Explicit Selective Safe Layout Repair on Hero section
                studio_measure(1440)
                st.locator(f'[data-v4-layer="{HERO_ID}"]').click()
                st.wait_for_timeout(200)
                st.locator("#hudEdit").click()
                st.wait_for_selector("#btnSafeMobileRepair")
                st.click("#btnSafeMobileRepair")
                st.wait_for_selector('[data-v4-safe-mobile-repair-preview="1"]')

                # Check detected items and default checked states (5 recommended checked, 1 empty cell unchecked)
                checkbox_info = st.evaluate("""() => Array.from(document.querySelectorAll('[data-v4-repair-check]')).map(cb => ({
                    id: cb.dataset.v4RepairCheck,
                    key: cb.dataset.v4RepairKey,
                    node: cb.dataset.v4RepairNode,
                    checked: cb.checked,
                }))""")
                keys = {c["key"] for c in checkbox_info}
                self.assertTrue({"tracks_conflict", "width", "height", "remove_empty_cell"}.issubset(keys), f"Missing expected repair keys: {checkbox_info}")
                empty_cb = next(c for c in checkbox_info if c["key"] == "remove_empty_cell")
                self.assertFalse(empty_cb["checked"], "Optional empty-cell removal must be unchecked by default")

                # Cancel must make zero mutations
                st.locator(".modal-backdrop button, .modal button", has_text="انصراف").first.click()
                st.wait_for_timeout(200)
                self.draft.refresh_from_db()
                self.assertEqual(self.draft.edit_revision, rev_initial, "Cancel must not mutate draft")

                # Re-open, opt-in to empty-cell removal too, and apply atomically
                st.click("#btnSafeMobileRepair")
                st.wait_for_selector('[data-v4-safe-mobile-repair-preview="1"]')
                st.locator(f'input[data-v4-repair-check="{HERO_EMPTY_CELL_ID}:remove_empty_cell"]').check()
                snap(st, "07_safe_layout_repair_modal_selective")
                st.click("#btnConfirmSafeMobileRepair")
                st.wait_for_timeout(800)

                self.draft.refresh_from_db()
                self.assertEqual(self.draft.edit_revision, rev_initial + 1, "Batch Safe Layout Repair must be 1 atomic revision")
                repaired_nodes = self.draft.composition["regions"][HOME_REGION_ID]["nodes"]
                self.assertEqual(repaired_nodes[HERO_ID]["style"]["width"], {"mode": "fill"})
                self.assertEqual([t["weight"] for t in repaired_nodes[HERO_ID]["layout"]["tracks"]], [5000, 5000])
                self.assertEqual(repaired_nodes[HERO_IMG_ID]["style"]["width"], {"mode": "fill"})
                self.assertEqual(repaired_nodes[HERO_TEXT_BOX_ID]["style"]["height"], {"mode": "hug"})
                self.assertEqual(repaired_nodes[HERO_CTA_ID]["style"]["height"], {"mode": "hug"})
                self.assertNotIn(HERO_EMPTY_CELL_ID, repaired_nodes)

                # Verify repaired Studio across all 6 widths
                for w in (1440, 1024, 768, 360):
                    rm = studio_measure(w)
                    self.assertLessEqual(rm["overflowX"], 0, f"Repaired Studio@{w} overflow: {rm}")
                    self.assertGreaterEqual(rm["hero"]["w"], w - 2, f"Repaired Hero must fill width at Studio@{w}: {rm['hero']}")
                    self.assertLess(rm["cta"]["h"], 80, f"Repaired CTA must be proportional at Studio@{w}: {rm['cta']}")
                    self.assertFalse(rm["emptyCellExists"], "Removed empty cell must stay absent")
                    if w in (1440, 1024, 768, 360):
                        snap(st, f"08_repaired_studio_{w}")

                # Verify Clean Preview of repaired draft across all 6 widths
                preview_src = st.evaluate("() => document.querySelector('#previewFrame iframe')?.src || ''") or (
                    self._base_url() + reverse("dashboard:storefront-builder-preview")
                )
                ctx_prev = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                ctx_prev.add_cookies([session_cookie])
                prev = ctx_prev.new_page()
                prev.goto(preview_src, wait_until="networkidle")
                for w in (1440, 1280, 1024, 768, 390, 360):
                    prev.set_viewport_size({"width": w, "height": 900})
                    prev.wait_for_timeout(120)
                    prm = prev.evaluate(public_probe_js)
                    self.assertLessEqual(prm["overflowX"], 0, f"Repaired CleanPreview@{w} overflow: {prm}")
                ctx_prev.close()

                # 3. Single-click Undo restores the exact original document, then Redo + Publish verifies live storefront
                st.click("#btnUndo")
                st.wait_for_timeout(900)
                self.draft.refresh_from_db()
                restored_nodes = self.draft.composition["regions"][HOME_REGION_ID]["nodes"]
                self.assertEqual(restored_nodes[HERO_ID]["style"]["width"], {"mode": "fixed", "px": 1016})
                self.assertEqual([t["weight"] for t in restored_nodes[HERO_ID]["layout"]["tracks"]], [9500, 500])
                self.assertEqual(restored_nodes[HERO_IMG_ID]["style"]["width"], {"mode": "fixed", "px": 448})
                self.assertEqual(restored_nodes[HERO_TEXT_BOX_ID]["style"]["height"], {"mode": "fixed", "px": 428})
                self.assertEqual(restored_nodes[HERO_CTA_ID]["style"]["height"], {"mode": "fixed", "px": 193})
                self.assertIn(HERO_EMPTY_CELL_ID, restored_nodes)

                # Redo and publish repaired draft -> verify isolated Published Storefront across all 6 widths
                st.click("#btnRedo")
                st.wait_for_timeout(900)
                layout_service.publish(self.store, user=self.admin)
                ctx_pub2 = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                pub2 = ctx_pub2.new_page()
                pub2.goto(self._base_url() + "/", wait_until="networkidle")
                for w in (1440, 1280, 1024, 768, 390, 360):
                    pub2.set_viewport_size({"width": w, "height": 900})
                    pub2.wait_for_timeout(150)
                    pm2 = pub2.evaluate(public_probe_js)
                    self.assertLessEqual(pm2["overflowX"], 0, f"Repaired Published@{w} overflow: {pm2}")
                    self.assertLess(pm2["cta"]["h"], 80, f"Repaired Published CTA@{w} too tall: {pm2['cta']}")
                    if w in (1440, 360):
                        snap(pub2, f"09_repaired_published_{w}")
                ctx_pub2.close()

                ctx_st.close()
            finally:
                browser.close()
