"""Real-browser geometry parity for the Template 51 engine stabilization (Chromium + Playwright).

The customer-facing Draft Preview and Published storefront must lay the storefront out
IDENTICALLY — section order, x / y / width / height, document height, header / footer rects, the appearance token
set — at 1920 / 1440 / 1024 / 768 / 390, with real classic scrollbars, and the document must never scroll horizontally.
The overflow audit lifts the canvas clip and the bleed layers first, so the canvas clip can never hide a genuine
overflow defect. The Design Studio iframe and the atomic preview refresh are checked as well.

Opt-in (needs a browser, runs a live server): ``SFB_BROWSER_TESTS=1 python manage.py test
apps.storefront_builder.tests.test_engine_parity_browser``. Chromium path: ``SFB_BROWSER_PATH``; screenshots:
``SFB_SCREENSHOT_DIR``."""

import os
import re
import unittest
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.utils import timezone

from apps.catalog.models import Category, Product, Vendor
from apps.content.models import MediaAsset
from apps.core.models import ShopSettings
from apps.orders.models import ShippingMethod
from apps.storefront_builder import layout_preset_registry as lpr
from apps.storefront_builder.qa import geometry_parity as gp
from apps.storefront_builder.services import layout_service, preset_service, r4_mutation_service
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import TimeoutError as BrowserTimeoutError, expect, sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
HOST = f"sfb-parity.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"   # Design Studio / admin host
PUBLIC_HOST = "sfb-parity-public.localhost"                 # the published storefront
PLATFORM_HOST = "platformadmins.rastisi.localhost"          # independent Platform Admin / Master Studio host
WIDTHS = (1920, 1440, 1024, 768, 390)
BROWSER_CANDIDATES = (
    os.environ.get("SFB_BROWSER_PATH", ""),
    "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
    "/opt/pw-browsers/chromium",
)


def _browser_path():
    for path in BROWSER_CANDIDATES:
        if path and Path(path).exists():
            return path
    return None


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "browser test is opt-in: SFB_BROWSER_TESTS=1")
@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
@override_settings(ALLOWED_HOSTS=[HOST, PUBLIC_HOST, PLATFORM_HOST, "127.0.0.1", "localhost", "testserver"])
class EngineGeometryParityBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pw = sync_playwright().start()
        launch = {"args": ["--no-sandbox", "--no-proxy-server", f"--host-resolver-rules=MAP {HOST} 127.0.0.1, MAP {PUBLIC_HOST} 127.0.0.1, MAP {PLATFORM_HOST} 127.0.0.1"],
                  "ignore_default_args": ["--hide-scrollbars"]}  # real classic scrollbars
        path = _browser_path()
        if path:
            launch["executable_path"] = path
        try:
            cls.browser = cls.pw.chromium.launch(**launch)
        except Exception as exc:  # pragma: no cover
            cls.pw.stop()
            super().tearDownClass()
            raise unittest.SkipTest(f"Chromium is not available: {exc}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        super().tearDownClass()

    def setUp(self):
        self.store = Store.objects.create(
            name="فروشگاه پاریتی", slug="sfb-parity-store", status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(), admin_subdomain=HOST.split(".")[0],
        )
        ShopSettings.provision_for(self.store)
        # FOLLOWUP-10: a trust-row promise is public only when the store can back it up; this fixture is an operating store
        # (an active shipping method), so the Studio preview and the published page render the same trust row.
        ShippingMethod.objects.create(store=self.store, name="پست", slug="parity-post", is_active=True)
        vendor = Vendor.objects.create(store=self.store, name="فروشنده", slug="parity-vendor")
        roots = [Category.objects.create(store=self.store, name=f"دسته {i}", slug=f"root-{i}", order=i, is_active=True)
                 for i in range(3)]
        children = [Category.objects.create(store=self.store, name=f"زیر {i}-{j}", slug=f"kid-{i}{j}", order=j,
                                            parent=roots[i], is_active=True) for i in range(3) for j in range(2)]
        for n in range(24):
            Product.objects.create(
                store=self.store, vendor=vendor, category=(roots + children)[n % 9], name=f"کالای شماره {n}",
                slug=f"parity-{n}", sku=f"PAR-{n}", price=Decimal(100000 + n * 1000),
                discount_percent=15 if n % 3 == 0 else 0,
                stock=5, status=Product.Status.ACTIVE,
            )
        user = get_user_model().objects.create_user(username="v4-browser-fixture-staff", is_staff=True)
        StoreMembership.objects.create(
            store=self.store, user=user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        draft = layout_service.get_or_create_draft(self.store, user=user)
        layout = layout_service.get_or_create_layout(self.store)
        preset_service.apply_preset(draft, lpr.get_layout_preset("stationery_spectrum"))
        layout_service.publish(self.store)
        layout_service.get_or_create_draft(self.store, user=user)
        StoreDomain.objects.create(
            store=self.store, hostname=PUBLIC_HOST, is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        client = Client(HTTP_HOST=HOST)
        client.force_login(user)
        port = self.live_server_url.rsplit(":", 1)[1]
        self.base = f"http://{HOST}:{port}"
        self.public_base = f"http://{PUBLIC_HOST}:{port}"
        self.platform_base = f"http://{PLATFORM_HOST}:{port}"
        self.cookie = {"name": "sessionid", "value": client.cookies["sessionid"].value, "domain": HOST, "path": "/"}
        self.user = user

    # -------------------------------------------------------------------------------------------- helpers
    def _page(self, width, path, *, authed=False, height=900):
        context = self.browser.new_context(viewport={"width": width, "height": height}, locale="fa-IR")
        if authed:
            context.add_cookies([self.cookie])
        page = context.new_page()
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(f"{self.base if authed else self.public_base}{path}", wait_until="networkidle")
        gp.settle(page)
        return context, page

    def _platform_cookie(self):
        p_client = Client(HTTP_HOST=PLATFORM_HOST)
        p_client.force_login(self.user)
        return {"name": "sessionid", "value": p_client.cookies["sessionid"].value, "domain": PLATFORM_HOST, "path": "/"}

    def _platform_page(self, width, path="/template-factory/studio/", *, height=900):
        context = self.browser.new_context(viewport={"width": width, "height": height}, locale="fa-IR")
        context.add_cookies([self.cookie, self._platform_cookie()])
        page = context.new_page()
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(f"{self.platform_base}{path}", wait_until="networkidle")
        gp.settle(page)
        return context, page

    def _probe(self, width, path, **kwargs):
        context, page = self._page(width, path, **kwargs)
        try:
            return gp.collect(page), gp.overflow_audit(page)
        finally:
            context.close()

    def _shot(self, name, width=1440, path="/", **kwargs):
        directory = os.environ.get("SFB_SCREENSHOT_DIR")
        if not directory:
            return
        Path(directory).mkdir(parents=True, exist_ok=True)
        context, page = self._page(width, path, **kwargs)
        try:
            page.screenshot(path=str(Path(directory) / f"{name}.png"), full_page=True)
        finally:
            context.close()

    # ------------------------------------------------------------------------------------------- the checks
    def test_preview_matches_published_at_every_width_with_zero_document_overflow(self):
        for width in WIDTHS:
            published, published_audit = self._probe(width, "/")
            preview, preview_audit = self._probe(width, "/admin-portal/storefront-builder/draft-preview/?page=home", authed=True)
            problems = gp.compare(published, preview)
            self.assertEqual(problems, [], f"{width}px: {problems[:6]}")
            for label, audit in (("published", published_audit), ("preview", preview_audit)):
                self.assertEqual(audit["scrollWidth"], audit["clientWidth"],
                                 f"{width}px {label}: hidden overflow (clip lifted) {audit['offenders']}")
                self.assertEqual(audit["offenders"], [], f"{width}px {label}")

    def test_three_pill_header_uses_same_geometry_in_draft_and_public(self):
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        r4_mutation_service.apply_mutation(
            store=self.store, actor=self.user, base_revision=draft.edit_revision,
            mutation={"type": "header.update", "patch": {
                "header_variant": "floating_card",
                "geometry": {"card_split_pills": 1, "card_max_width": 1200, "card_pill_gap": 12},
            }},
        )
        layout_service.publish(self.store)
        layout_service.get_or_create_draft(self.store, user=self.user)
        preview_url = "/admin-portal/storefront-builder/draft-preview/?page=home"
        for width in WIDTHS:
            with self.subTest(width=width):
                bounds = []
                for path, authed in (("/", False), (preview_url, True)):
                    context, page = self._page(width, path, authed=authed)
                    try:
                        shell = page.locator("[data-gh-split-pills]")
                        self.assertEqual(shell.count(), 1)
                        self.assertEqual(shell.evaluate("(el) => getComputedStyle(el).columnGap"), "12px")
                        pills = shell.locator(":scope > :visible").evaluate_all("""els => els.map(el => {
                            const rect = el.getBoundingClientRect();
                            return [rect.x, rect.y, rect.width, rect.height];
                        })""")
                        self.assertEqual(len(pills), 3)
                        self.assertTrue(all(x >= 0 and x + w <= width for x, _, w, _ in pills))
                        bounds.append(pills)
                    finally:
                        context.close()
                self.assertEqual(bounds[0], bounds[1])

    def test_cart_drawer_keyboard_focus_and_geometry_at_every_width(self):
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        r4_mutation_service.apply_mutation(
            store=self.store, actor=self.user, base_revision=draft.edit_revision,
            mutation={"type": "header.update", "patch": {"cart_drawer_enabled": True}},
        )
        layout_service.publish(self.store)
        layout_service.get_or_create_draft(self.store, user=self.user)

        preview_url = "/admin-portal/storefront-builder/draft-preview/?page=home"
        for width in WIDTHS:
            bounds = []
            for path, authed in (("/", False), (preview_url, True)):
                with self.subTest(width=width, draft=authed):
                    context, page = self._page(width, path, authed=authed)
                    try:
                        requests = []
                        page.on("request", lambda request: requests.append(request.url))
                        trigger = page.locator('header a[href="/cart/"]:visible, a.gmn-cart[href="/cart/"]:visible').first
                        trigger.press("Enter")
                        drawer = page.get_by_role("dialog", name="سبد خرید")
                        drawer.get_by_text("سبدِ خرید شما خالی است").wait_for()
                        self.assertEqual(page.evaluate("document.activeElement.type"), "submit")
                        bounds.append(drawer.bounding_box())
                        self.assertEqual(
                            sum("/cart/preview/" in url for url in requests), int(not authed),
                        )
                        drawer.get_by_role("button", name="بستن").click()
                        drawer.wait_for(state="hidden")
                        self.assertTrue(trigger.evaluate("(el) => document.activeElement === el"))
                        trigger.press("Enter")
                        drawer.wait_for()
                        page.keyboard.press("Escape")
                        drawer.wait_for(state="hidden")
                        self.assertTrue(trigger.evaluate("(el) => document.activeElement === el"))
                    finally:
                        context.close()
            self.assertEqual(len(bounds), 2)
            self.assertEqual(bounds[0], bounds[1], f"{width}px drawer geometry")

    def test_document_has_no_horizontal_scroll_range_at_all(self):
        for width in WIDTHS:
            context, page = self._page(width, "/")
            try:
                moved = page.evaluate("()=>{scrollTo(-600,0);const a=scrollX;scrollTo(600,0);const b=scrollX;scrollTo(0,0);return [a,b]}")
                self.assertEqual(moved, [0, 0], f"{width}px")
            finally:
                context.close()

    def test_bleed_layers_reach_the_canvas_edges_exactly_in_public_and_preview(self):
        script = """()=>{const m=document.querySelector('main').getBoundingClientRect();
          return [...document.querySelectorAll('.rsec-bleed')].map(e=>{const r=e.getBoundingClientRect();
          const l=Math.max(r.left,m.left),rt=Math.min(r.right,m.right);return {l:Math.round(l-m.left),rt:Math.round(m.right-rt),w:Math.round(r.width)}})}"""
        for width in WIDTHS:
            for path, authed in (("/", False), ("/admin-portal/storefront-builder/preview/?page=home", True)):
                context, page = self._page(width, path, authed=authed)
                try:
                    layers = page.evaluate(script)
                finally:
                    context.close()
                self.assertEqual(len(layers), 5, (width, path))
                for layer in layers:
                    self.assertLessEqual(layer["l"], 1, (width, path, layer))   # fill starts at the canvas' left edge
                    self.assertLessEqual(layer["rt"], 1, (width, path, layer))  # and ends at its right edge

    def test_pair_panels_have_no_scroll_rail_and_three_visible_cards(self):
        context, page = self._page(1440, "/")
        try:
            panels = page.evaluate("""()=>[...document.querySelectorAll('.rsec[data-bg-mode="surface"]')].filter(e=>e.querySelector('.pcard')).map(e=>{
              const t=e.querySelector('.pcarousel,.grid');const cs=getComputedStyle(t);
              return {cards:e.querySelectorAll('.pcard').length,layout:t.dataset.desktopLayout,overflowX:cs.overflowX,rail:t.scrollWidth>t.clientWidth+1,display:cs.display}})""")
        finally:
            context.close()
        self.assertEqual(len(panels), 8)  # four paired-rail rows (A-D), two panels each — no blank placeholder panels
        for panel in panels:
            self.assertEqual(panel["cards"], 3)
            self.assertEqual(panel["layout"], "grid")
            self.assertFalse(panel["rail"], panel)
            self.assertEqual(panel["display"], "grid", panel)

    def test_six_real_categories_fill_the_circles(self):
        context, page = self._page(1440, "/")
        try:
            items = page.evaluate("()=>[...document.querySelectorAll('.category-grey-item')].map(e=>e.className.includes('empty'))")
        finally:
            context.close()
        self.assertEqual(items, [False] * 6)

    def test_builder_chrome_never_changes_section_boxes_when_selected_or_hovered(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/preview/?page=home", authed=True)
        try:
            before = gp.collect(page)["sections"]
            page.evaluate("()=>{document.documentElement.setAttribute('data-sfb-builder-mode','edit');"
                          "const c=document.querySelector('.rcontainer-cell');c.classList.add('sfb-cell-selected');"
                          "document.querySelector('.rsec').classList.add('sfb-rsec-selected');"
                          "document.querySelector('.rcontainer').classList.add('sfb-builder-container-selected')}")
            page.hover(".rsec[data-section-id]", force=True)
            after = gp.collect(page)["sections"]
        finally:
            context.close()
        for a, b in zip(before, after):
            for key in ("x", "y", "w", "h"):
                self.assertAlmostEqual(a[key], b[key], delta=0.6, msg=(a["sig"], key))

    def test_studio_iframe_matches_published_and_atomic_refresh_never_shows_a_partial_document(self):
        context, page = self._page(1600, "/admin-portal/storefront-builder/r4/", authed=True, height=900)
        try:
            page.wait_for_selector("#r4PreviewFrame")
            page.wait_for_timeout(1500)
            frame = page.frame_locator("#r4PreviewFrame")
            frame.locator(".rsec").first.wait_for()
            inner = next(f for f in page.frames if f != page.main_frame and "preview" in f.url)
            studio = inner.evaluate(gp.PROBE_JS)
            self.assertEqual(studio["doc"]["scrollWidth"], studio["doc"]["clientWidth"])
            published, _audit = self._probe(1440, "/")
            self.assertEqual([s["sig"] for s in studio["sections"]], [s["sig"] for s in published["sections"]])
            self.assertEqual(studio["tokens"], published["tokens"])
            # atomic refresh: scroll, refresh, and watch the VISIBLE frame the whole time
            page.evaluate("document.getElementById('r4PreviewFrame').contentWindow.scrollTo(0,3300)")
            page.wait_for_timeout(400)
            before = page.evaluate("""()=>{const w=document.getElementById('r4PreviewFrame').contentWindow;
              const a=[...w.document.querySelectorAll('[data-section-id]')].find(e=>e.getBoundingClientRect().bottom>1);
              return {id:a.dataset.sectionId,top:Math.round(a.getBoundingClientRect().top),y:Math.round(w.scrollY),
                      sections:w.document.querySelectorAll('.rsec').length}}""")
            page.evaluate("""()=>{window.__seen=[];window.__iv=setInterval(()=>{
              const vis=[...document.querySelectorAll('.r4-preview-canvas iframe')].filter(f=>getComputedStyle(f).opacity!=='0');
              const f=vis[0];try{window.__seen.push([vis.length,f.contentDocument.readyState,f.contentDocument.querySelectorAll('.rsec').length])}catch(e){window.__seen.push([vis.length,'err',0])}},25);
              window.RastiSiR4.reloadPreview().then(()=>{window.__finished=true})}""")
            page.wait_for_function("window.__finished === true", timeout=20000)
            seen = page.evaluate("window.__seen")
            page.evaluate("clearInterval(window.__iv)")
            after = page.evaluate("""()=>{const w=document.getElementById('r4PreviewFrame').contentWindow;
              const el=w.document.querySelector('[data-section-id="'+arguments[0]+'"]');return null}""") if False else page.evaluate(
                """(id)=>{const w=document.getElementById('r4PreviewFrame').contentWindow;
                const el=w.document.querySelector('[data-section-id="'+id+'"]');
                return {top:Math.round(el.getBoundingClientRect().top),iframes:document.querySelectorAll('.r4-preview-canvas iframe').length,
                        sections:w.document.querySelectorAll('.rsec').length}}""", before["id"])
        finally:
            context.close()
        self.assertTrue(seen)
        for visible, state, sections in seen:
            self.assertEqual(visible, 1, "exactly one visible preview frame at any moment")
            self.assertEqual(state, "complete")
            self.assertEqual(sections, before["sections"], "a half-parsed document was visible")
        self.assertEqual(after["iframes"], 1)
        self.assertEqual(after["sections"], before["sections"])
        self.assertAlmostEqual(after["top"], before["top"], delta=2)  # anchored by section id, not pixels


    # ------------------------------------------------- Template 51 designability + display type wiring
    def _band_in_draft(self):
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        bands = draft.sections.filter(section_key="product_section", page__page_type="home").order_by("order")
        return draft, next(b for b in bands if (b.settings.get("background") or {}).get("mode") == "palette_pattern")

    def test_image_background_band_has_no_overflow_and_preview_equals_published(self):
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (1600, 400), (30, 90, 200)).save(buf, "PNG")
        asset = MediaAsset.objects.create(store=self.store, image=SimpleUploadedFile("band.png", buf.getvalue(), "image/png"))
        _draft, band = self._band_in_draft()
        band.settings = {**band.settings, "background": {
            "mode": "image", "color": "", "media_asset_id": asset.pk, "pattern_slug": "", "palette_role": "",
            "bleed": True, "image_fit": "cover", "image_position_x": "left", "overlay_color": "token:text", "overlay_opacity": 35}}
        band.save()
        layout_service.publish(self.store)
        for width in WIDTHS:
            published, published_audit = self._probe(width, "/")
            preview, preview_audit = self._probe(width, "/admin-portal/storefront-builder/draft-preview/?page=home", authed=True)
            self.assertEqual(gp.compare(published, preview), [], f"{width}px")
            for label, audit in (("published", published_audit), ("preview", preview_audit)):
                self.assertEqual(audit["scrollWidth"], audit["clientWidth"], f"{width}px {label}: {audit['offenders']}")
                self.assertEqual(audit["offenders"], [], f"{width}px {label}")
        context, page = self._page(1440, "/")
        try:
            image_layers = page.evaluate(
                """assetUrl => [...document.querySelectorAll('.rsec-bleed')].filter(el =>
                    getComputedStyle(el).backgroundImage.includes(new URL(assetUrl, location.href).href)
                ).length""",
                asset.image.url,
            )
        finally:
            context.close()
        self.assertEqual(image_layers, 1)

    def test_inspector_background_and_display_type_changes_show_in_the_preview_immediately(self):
        _draft, band = self._band_in_draft()
        context, page = self._page(1600, "/admin-portal/storefront-builder/r4/", authed=True, height=900)
        try:
            page.wait_for_selector("#r4PreviewFrame")
            page.wait_for_timeout(1500)

            def preview():
                return next(f for f in page.frames if f != page.main_frame and "preview" in f.url)

            def wait_preview(expression, timeout=15000):
                # the test DB is in-process SQLite: let the previous refresh/status requests finish first
                page.wait_for_load_state("networkidle")
                page.wait_for_function(
                    """(args)=>{const f=[...document.querySelectorAll('iframe')].find(i=>i.id==='r4PreviewFrame');
                    try{return !!f.contentWindow.eval(args)}catch(e){return false}}""", arg=expression, timeout=timeout)

            sel = f'[data-section-id="{band.pk}"]'
            preview().locator(sel).first.scroll_into_view_if_needed()
            preview().locator(sel).first.dblclick(position={"x": 20, "y": 20})   # double-click opens settings (a single click only selects)
            page.wait_for_selector('select[data-r4-field-key="display_mode"]')
            # the background control lives in the workspace's «طراحی» (Design) tab
            self.assertFalse(page.locator(".r4-background-picker").first.is_visible())
            page.click('[data-r4-tab="design"]')
            self.assertTrue(page.locator(".r4-background-picker").first.is_visible())
            # red -> blue (custom colour), visible in the Preview straight away
            page.select_option(".r4-background-picker [data-r4-background-mode]", "color")
            page.wait_for_load_state("networkidle")
            page.fill(".r4-background-picker [data-r4-background-color]", "#2f6fed")
            wait_preview(f"getComputedStyle(document.querySelector('{sel} .rsec-bleed')).backgroundColor==='rgb(47, 111, 237)'")
            page.wait_for_load_state("networkidle")
            page.fill(".r4-background-picker [data-r4-background-color]", "#d62828")
            wait_preview(f"getComputedStyle(document.querySelector('{sel} .rsec-bleed')).backgroundColor==='rgb(214, 40, 40)'")
            # display type: every option changes the visible composition
            expected = {
                "campaign_band": f"!!document.querySelector('{sel} .product-campaign-band')",
                "catalog_grid": f"!!document.querySelector('{sel} .catalog-grid-bar-row')",
                "grid": f"!!document.querySelector('{sel} .grid.rsec-cols') && !document.querySelector('{sel} .pcarousel')",
                "carousel": f"!!document.querySelector('{sel} .pcarousel') && !document.querySelector('{sel} .product-campaign-band')",
            }
            page.click('[data-r4-tab="content"]')
            for mode, expression in expected.items():
                page.wait_for_load_state("networkidle")
                page.select_option('select[data-r4-field-key="display_mode"]', mode)
                wait_preview(expression)
                # nothing hidden by the engine can leave the Inspector showing a control that does nothing
                page.wait_for_selector(f'select[data-r4-field-key="display_mode"] >> nth=0')
                hidden = page.evaluate("()=>[...document.querySelectorAll('[data-r4-field-row][hidden]')].map(r=>r.dataset.r4FieldKey)")
                if mode in ("grid", "campaign_band", "catalog_grid"):
                    self.assertIn("overflow_mode", hidden, mode)
                    self.assertIn("carousel_navigation", hidden, mode)
                else:
                    self.assertNotIn("overflow_mode", hidden)
            self.assertEqual(preview().evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
        finally:
            context.close()
        band.refresh_from_db()
        self.assertEqual(band.settings["display_mode"], "carousel")
        self.assertEqual(band.settings["background"]["color"].lower(), "#d62828")

    # ------------------------------------------------ interaction performance (partial refresh) + campaign panel
    def _studio_with_band(self, *, viewport=(1600, 900), open_settings=True, **settings_over):
        """Open the Studio on the first palette band, optionally pre-configured; returns (context, page, section id)."""
        _draft, band = self._band_in_draft()
        band.settings = {**band.settings, **settings_over}
        band.save()
        context, page = self._page(viewport[0], "/admin-portal/storefront-builder/r4/", authed=True, height=viewport[1])
        page.wait_for_selector("#r4PreviewFrame")
        page.wait_for_timeout(1500)
        frame = next(f for f in page.frames if f != page.main_frame and "preview" in f.url)
        selector = f'[data-section-id="{band.pk}"]'
        frame.locator(selector).first.scroll_into_view_if_needed()
        if open_settings:
            frame.locator(selector).first.dblclick(position={"x": 20, "y": 20})   # double-click opens settings (a single click only selects)
            page.wait_for_selector('input[data-r4-field-key="title"]')
        return context, page, band

    def _preview_geometry(self, page, section_id):
        """The Preview iframe's measured box + effective breakpoint + one section's geometry (in the frame's own px)."""
        page.wait_for_function("""(sid)=>{const f=document.getElementById('r4PreviewFrame');
          try{return !!f.contentDocument.querySelector('[data-section-id="'+sid+'"]')}catch(e){return false}}""", arg=section_id, timeout=20000)
        return page.evaluate("""(sid)=>{const f=document.getElementById('r4PreviewFrame'); const r=f.getBoundingClientRect();
          const w=f.contentWindow; const sec=f.contentDocument.querySelector('[data-section-id="'+sid+'"]'); const sr=sec&&sec.getBoundingClientRect();
          return {frameW:r.width, frameH:r.height, frameX:r.x, frameY:r.y, viewport:w.innerWidth, styleW:f.style.width, transform:f.style.transform,
            bp1024:w.matchMedia('(min-width:1024px)').matches, bp768:w.matchMedia('(min-width:768px)').matches,
            secW:sr&&sr.width, secH:sr&&sr.height, secTop:sr&&sr.top+w.scrollY,
            pageOverflow:document.documentElement.scrollWidth-document.documentElement.clientWidth}}""", section_id)

    def test_settings_workspace_is_a_large_overlay_that_never_changes_the_preview_geometry(self):
        """The section settings workspace opens ABOVE the Studio: the Preview iframe (width, height, position), its
        effective breakpoint, the right-edge column and the section's own geometry are byte-identical before / while
        open / after closing — on desktop, laptop, tablet and phone — and it is a big, internally scrolling surface
        (desktop 86–94vw x 86–92vh, capped at 1550px) that is full-screen on a phone."""
        for viewport in ((1440, 900), (1280, 720), (1024, 768), (390, 844)):
            with self.subTest(viewport=viewport):
                context, page, band = self._studio_with_band(viewport=viewport, open_settings=False, display_mode="campaign_band")
                try:
                    page.wait_for_load_state("networkidle")
                    before = self._preview_geometry(page, band.pk)
                    frame = next(f for f in page.frames if f != page.main_frame and "preview" in f.url)
                    frame.locator(f'[data-section-id="{band.pk}"]').first.dblclick(position={"x": 20, "y": 20})   # double-click opens settings (a single click only selects)
                    page.wait_for_selector('[data-rs-workspace]:not([hidden]) input[data-r4-field-key="title"]')
                    page.wait_for_timeout(600)
                    during = self._preview_geometry(page, band.pk)
                    self.assertEqual(before, during, "opening the settings workspace changed the Preview geometry")
                    box = page.evaluate("""()=>{const d=document.querySelector('[data-rs-workspace-dialog]'); const r=d.getBoundingClientRect(); const cs=getComputedStyle(document.querySelector('[data-rs-workspace]'));
                      const body=document.querySelector('.r4-ws-body'); return {w:r.width,h:r.height,vw:innerWidth,vh:innerHeight,pos:cs.position,
                        insidePanel:!!document.getElementById('r4Inspector').closest('[data-rs-context-panel]'), scrolls:body.scrollHeight>=body.clientHeight,
                        bodyOverflowY:getComputedStyle(body).overflowY, docScroll:document.documentElement.scrollHeight>innerHeight}}""")
                    self.assertEqual(box["pos"], "fixed")
                    self.assertFalse(box["insidePanel"], "the settings form must not live in the right-edge panel")
                    self.assertEqual(box["bodyOverflowY"], "auto")
                    if viewport[0] > 850:
                        self.assertGreaterEqual(box["h"] / box["vh"], 0.86)
                        self.assertLessEqual(box["h"] / box["vh"], 0.92)
                        self.assertLessEqual(box["w"], 1550)
                        self.assertTrue(0.86 <= box["w"] / box["vw"] <= 0.94 or box["w"] >= 1500, box)
                    else:
                        self.assertEqual((round(box["w"]), round(box["h"])), (viewport[0], viewport[1]))
                    # the same three primary tabs, whatever the device
                    tabs = page.evaluate("[...document.querySelectorAll('.r4-ws-tab')].map(t=>t.dataset.r4Tab)")
                    self.assertEqual(tabs, ["content", "design", "advanced"])
                    page.click('[data-r4-tab="design"]')
                    page.wait_for_timeout(200)
                    self.assertEqual(self._preview_geometry(page, band.pk), before)
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(500)
                    self.assertTrue(page.evaluate("document.querySelector('[data-rs-workspace]').hidden"))
                    self.assertEqual(self._preview_geometry(page, band.pk), before, "closing the workspace changed the Preview geometry")
                finally:
                    context.close()

    def test_structure_drawer_and_settings_workspace_float_above_a_full_width_preview(self):
        """Default state = the storefront owns the whole canvas (no docked panel). The page-structure drawer and the
        settings workspace are on-demand overlays: A (none) / B (drawer) / C (workspace) leave the Preview iframe's
        width, height, x/y, breakpoint and the section's own geometry byte-identical at every viewport; the two overlays
        are mutually exclusive, the selected section survives drawer -> settings, Escape closes the active overlay and
        focus returns to its opener."""
        nav = lambda action: f'.top-nav [data-rastisi-action="{action}"]'
        for viewport in ((1920, 1080), (1440, 900), (1280, 720), (1024, 768), (390, 844)):
            with self.subTest(viewport=viewport):
                context, page, band = self._studio_with_band(viewport=viewport, open_settings=False, display_mode="campaign_band")
                try:
                    page.wait_for_load_state("networkidle")
                    state = lambda: page.evaluate("""()=>({drawer:document.querySelector('.rs-studio').dataset.rsDrawer,
                        workspace:!document.querySelector('[data-rs-workspace]').hidden,
                        drawerShown:getComputedStyle(document.querySelector('[data-rs-context-panel]')).display!=='none',
                        panelPos:getComputedStyle(document.querySelector('[data-rs-context-panel]')).position,
                        layoutW:document.querySelector('.studio-layout').getBoundingClientRect().width,
                        canvasW:document.querySelector('.canvas').getBoundingClientRect().width})""")
                    # A — default: nothing open, nothing docked, the canvas spans the whole Studio width
                    a_ui = state()
                    self.assertEqual((a_ui["drawer"], a_ui["workspace"], a_ui["drawerShown"]), ("closed", False, False))
                    self.assertEqual(a_ui["panelPos"], "fixed")
                    self.assertLessEqual(a_ui["layoutW"] - a_ui["canvasW"], 60, "something is still docked beside the canvas")
                    geo_a = self._preview_geometry(page, band.pk)
                    # B — page structure drawer
                    page.click(nav("structure"))
                    page.wait_for_selector('[data-rs-context-panel].panel-visible')
                    page.wait_for_timeout(300)
                    b_ui = state()
                    self.assertEqual((b_ui["drawer"], b_ui["workspace"], b_ui["drawerShown"]), ("structure", False, True))
                    self.assertEqual(self._preview_geometry(page, band.pk), geo_a, "the structure drawer changed the Preview geometry")
                    row_gear = f'[data-r4-structure-row][data-r4-structure-section-id="{band.pk}"] .rs-row-settings'
                    # select (no settings yet), then open its settings from the drawer
                    page.click(f'[data-rastisi-action="row-select"][data-id="{band.pk}"]')
                    page.wait_for_timeout(300)
                    self.assertTrue(page.evaluate(f"document.querySelector('[data-r4-structure-section-id=\"{band.pk}\"]').classList.contains('selected')"))
                    self.assertFalse(state()["workspace"], "selecting a row must not open settings by itself")
                    geo_a = self._preview_geometry(page, band.pk)   # selecting scrolled the Preview document (not the frame box)
                    page.click(row_gear)
                    page.wait_for_selector('[data-rs-workspace]:not([hidden]) input[data-r4-field-key="title"]')
                    page.wait_for_timeout(500)
                    c_ui = state()
                    self.assertEqual((c_ui["drawer"], c_ui["workspace"], c_ui["drawerShown"]), ("closed", True, False),
                                     "the drawer and the settings workspace must never be open together")
                    self.assertEqual(page.evaluate("document.querySelector('[data-r4-section-inspector]').dataset.r4SectionId"), str(band.pk))
                    geo_c = self._preview_geometry(page, band.pk)
                    for key in ("frameW", "frameH", "frameX", "frameY", "viewport", "styleW", "transform", "bp1024", "bp768", "secW", "secH", "pageOverflow"):
                        self.assertEqual(geo_a[key], geo_c[key], f"{key}: the settings workspace changed the Preview geometry")
                    # mutual exclusion the other way round: asking for the drawer while settings are open closes settings
                    page.evaluate("document.querySelector('.top-nav [data-rastisi-action=\"structure\"]').click()")
                    page.wait_for_timeout(500)
                    d_ui = state()
                    self.assertEqual((d_ui["drawer"], d_ui["workspace"]), ("structure", False))
                    # Escape closes the drawer; focus returns to the button that opened it
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(400)
                    self.assertEqual((state()["drawer"], state()["workspace"]), ("closed", False))
                    page.click(nav("structure"))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(300)
                    self.assertEqual(page.evaluate("document.activeElement.dataset.rastisiAction"), "structure")
                    # top-bar "تنظیمات بخش" reopens the SAME selected section; Escape closes it and returns focus
                    page.click(nav("section-settings"))
                    page.wait_for_selector('[data-rs-workspace]:not([hidden])')
                    self.assertEqual(page.evaluate("document.querySelector('[data-r4-section-inspector]').dataset.r4SectionId"), str(band.pk))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(500)
                    self.assertEqual(page.evaluate("document.activeElement.dataset.rastisiAction"), "section-settings")
                    final = self._preview_geometry(page, band.pk)
                    for key in ("frameW", "frameH", "frameX", "frameY", "viewport", "transform", "bp1024", "bp768", "secW", "secH"):
                        self.assertEqual(geo_a[key], final[key], f"{key}: back on the full canvas the geometry differs")
                    self.assertEqual(state()["canvasW"], a_ui["canvasW"])
                    self.assertEqual(self.errors, [])
                finally:
                    context.close()

    def test_structure_drawer_keeps_every_structure_capability_and_partial_refresh_still_works(self):
        context, page, band = self._studio_with_band(viewport=(1440, 900), open_settings=False, display_mode="campaign_band")
        try:
            page.wait_for_load_state("networkidle")
            page.click('.top-nav [data-rastisi-action="structure"]')
            row = f'[data-r4-structure-row][data-r4-structure-section-id="{band.pk}"]'
            page.wait_for_selector(row)
            # every quick action exists on the row, wired to the existing structure hooks (move / show / lock / duplicate / remove)
            for hook in ("data-r4-structure-move=\"up\"", "data-r4-structure-move=\"down\"", "data-r4-structure-toggle-active",
                         "data-r4-structure-toggle-locked", "data-r4-structure-duplicate", "data-r4-structure-remove"):
                self.assertEqual(page.locator(f"{row} [{hook}]").count(), 1, hook)
            self.assertEqual(page.locator('[data-rastisi-action="add-section"]').count(), 1)
            geo = self._preview_geometry(page, band.pk)
            self.assertEqual(page.evaluate("document.querySelector('.rs-studio').dataset.rsDrawer"), "structure")
            # filter, then open settings from the drawer and make a partial-refresh edit
            page.fill("[data-rs-structure-search]", "zzzz-no-match")
            self.assertEqual(page.evaluate(f"document.querySelector('{row}').classList.contains('ws-filtered-out')"), True)
            page.fill("[data-rs-structure-search]", "")
            page.click(f"{row} .rs-row-settings")
            page.wait_for_selector('[data-rs-workspace]:not([hidden]) input[data-r4-field-key="title"]')
            page.evaluate("RastiSiR4.metrics.length = 0")
            page.fill('input[data-r4-field-key="title"]', "عنوان از کشو")
            page.dispatch_event('input[data-r4-field-key="title"]', "change")
            page.wait_for_function("(RastiSiR4.metrics||[]).some(m=>m.path==='fragment')", timeout=10000)
            self.assertEqual(self._preview_geometry(page, band.pk)["frameW"], geo["frameW"])
            # a drawer quick action really mutates the draft (hide the section). It is the LAST browser step on purpose: the
            # structure mutation fires concurrent preview + status GETs that race on the in-process SQLite test database
            # ("no such savepoint"), so nothing is read back through the UI afterwards; the DB is checked after the browser closes.
            page.keyboard.press("Escape")
            page.wait_for_function("document.querySelector('[data-rs-workspace]').hidden")
            page.click('.top-nav [data-rastisi-action="structure"]')
            before_revision = page.evaluate("RastiSiR4.revision")
            page.click(f"{row} [data-r4-structure-toggle-active]")
            page.wait_for_function(f"RastiSiR4.revision>{before_revision}", timeout=15000)
            # let the refresh GETs this mutation triggers finish before the test database is torn down
            page.wait_for_timeout(2500)
            page.wait_for_load_state("networkidle")
            page.wait_for_function("document.querySelectorAll('.r4-preview-canvas iframe').length===1", timeout=20000)
            page.wait_for_load_state("networkidle")
        finally:
            context.close()
        band.refresh_from_db()
        self.assertEqual(band.settings["title"], "عنوان از کشو")
        self.assertFalse(band.is_active, "the drawer's show/hide quick action did not reach the draft")

    def test_settings_workspace_live_view_follows_the_same_fragment_as_the_main_preview(self):
        context, page, band = self._studio_with_band(viewport=(1440, 900), display_mode="campaign_band", campaign_panel_title="هنر")
        try:
            page.wait_for_function(f"""()=>{{const f=document.querySelector('[data-r4-ws-live-frame]');
              try{{return !!f.contentDocument.querySelector('[data-section-id="{band.pk}"]')}}catch(e){{return false}}}}""", timeout=30000)
            page.click('[data-r4-tab="design"]')
            page.fill('input[data-r4-field-key="campaign_panel_title"]', "عنوان زنده")
            page.dispatch_event('input[data-r4-field-key="campaign_panel_title"]', "change")
            page.wait_for_function("(RastiSiR4.metrics||[]).some(m=>m.path==='fragment')", timeout=10000)
            sel = f'[data-section-id="{band.pk}"] .product-campaign-copy h2'
            page.wait_for_function("""(sel)=>{const frames=[...document.querySelectorAll('iframe')].filter(f=>f.contentDocument&&f.contentDocument.querySelector(sel));
              return frames.length===2&&frames.every(f=>f.contentDocument.querySelector(sel).textContent==='عنوان زنده')}""", arg=sel, timeout=10000)
            # the live view is the SAME canonical server page: one rendering authority, no JS storefront renderer
            self.assertEqual(page.evaluate("document.querySelectorAll('[data-r4-ws-live-stage] iframe').length"), 1)
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            # closed: the live column is hidden and its (static) frame no longer points at any page
            self.assertTrue(page.evaluate("document.querySelector('[data-r4-ws-live]').hidden"))
            self.assertEqual(page.evaluate("document.querySelector('[data-r4-ws-live-frame]').getAttribute('src')"), "about:blank")
        finally:
            context.close()

    def test_partial_refresh_swaps_only_the_section_keeps_the_document_and_reinitialises_alpine(self):
        context, page, band = self._studio_with_band(
            display_mode="carousel", carousel_navigation="arrows", desktop_columns=3, item_limit=6)
        try:
            frame_script = "document.getElementById('r4PreviewFrame').contentWindow"
            page.evaluate(f"{frame_script}.__marker = 'same-document'; window.__frameEl = document.getElementById('r4PreviewFrame')")
            sel = f'[data-section-id="{band.pk}"]'
            page.wait_for_load_state("networkidle")
            page.fill('input[data-r4-field-key="title"]', "عنوان جزئی")
            page.dispatch_event('input[data-r4-field-key="title"]', "change")
            page.wait_for_function("(RastiSiR4.metrics||[]).some(m=>m.path==='fragment')", timeout=10000)
            state = page.evaluate(f"""()=>{{const w={frame_script};return {{marker:w.__marker, same:window.__frameEl===document.getElementById('r4PreviewFrame'),
              title:(w.document.querySelector('{sel} .sec-head h2')||{{}}).textContent||'', frames:document.querySelectorAll('.r4-preview-canvas iframe').length}}}}""")
            self.assertEqual(state["marker"], "same-document")   # the document was NOT reloaded
            self.assertTrue(state["same"])                       # nor was a twin frame swapped in
            self.assertIn("عنوان جزئی", state["title"])
            self.assertEqual(state["frames"], 1)
            # Alpine was re-initialised on the swapped subtree: its component methods run (the builder chrome intercepts
            # real clicks inside the Studio preview, so the component is driven through its own API)
            page.wait_for_timeout(300)
            moved = page.evaluate(f"""()=>{{const w={frame_script};const shell=w.document.querySelector('{sel} .pcarousel-shell');
              if(!shell||!shell._x_dataStack) return null; const data=shell._x_dataStack[0]; const before=data.page;
              data.go(before+1); return [before,data.page,data.pages,shell.querySelector('.pcarousel-next')!==null]}}""")
            self.assertIsNotNone(moved, "the swapped carousel has no Alpine state: not re-initialised")
            self.assertEqual(moved[0], 0)
            self.assertGreaterEqual(moved[2], 2)
            self.assertEqual(moved[1], 1)
        finally:
            context.close()

    def test_rapid_input_is_coalesced_into_one_write_and_the_last_value_wins(self):
        context, page, band = self._studio_with_band(display_mode="campaign_band")
        requests = []
        page.on("request", lambda r: requests.append(r.post_data) if r.method == "POST" and "/r4/mutate/" in r.url else None)
        try:
            page.wait_for_load_state("networkidle")
            page.evaluate("""()=>{const t=document.querySelector('input[data-r4-field-key="title"]');
              for(let i=1;i<=25;i++){t.value='عنوان '+i;t.dispatchEvent(new Event('input',{bubbles:true}))}}""")
            page.wait_for_function("(RastiSiR4.metrics||[]).length>=1", timeout=10000)
            page.wait_for_timeout(600)
            title_writes = [r for r in requests if '"title"' in (r or "")]
            self.assertLessEqual(len(title_writes), 2, title_writes)
            self.assertIn("عنوان 25", title_writes[-1])
            # a colour drag: dozens of input events, one write, last colour wins
            requests.clear()
            page.evaluate("""()=>{const c=document.querySelector('.r4-background-picker [data-r4-background-color]');
              const modeSel=document.querySelector('.r4-background-picker [data-r4-background-mode]'); modeSel.value='color'; modeSel.dispatchEvent(new Event('change',{bubbles:true}));
              const palette=['#101010','#202020','#303030','#404040','#505050','#606060','#707070','#808080'];
              for(let i=0;i<40;i++){c.value=palette[i%8];c.dispatchEvent(new Event('input',{bubbles:true}))}c.value='#2f6fed';c.dispatchEvent(new Event('input',{bubbles:true}))}""")
            page.wait_for_timeout(900)
            colour_writes = [r for r in requests if '"background"' in (r or "")]
            self.assertLessEqual(len(colour_writes), 3, len(colour_writes))
            self.assertIn("#2f6fed", colour_writes[-1])
        finally:
            context.close()
        band.refresh_from_db()
        self.assertEqual(band.settings["title"], "عنوان 25")
        self.assertEqual(band.settings["background"]["color"], "#2f6fed")

    def test_measured_latency_of_inspector_edits_reaching_the_preview(self):
        import statistics

        context, page, band = self._studio_with_band(display_mode="campaign_band", campaign_panel_title="هنر")
        try:
            page.wait_for_load_state("networkidle")
            samples = {"simple": [], "structural": []}

            def measure(action, bucket):
                page.evaluate("()=>{window.__m0=(RastiSiR4.metrics||[]).length;window.__t0=performance.now();window.__lat=null;"
                              "const tick=()=>{const m=RastiSiR4.metrics||[];if(m.length>window.__m0&&m[m.length-1].path==='fragment'){window.__lat=performance.now()-window.__t0;return}"
                              "if(performance.now()-window.__t0<8000)setTimeout(tick,1)};tick()}")
                action()
                page.wait_for_function("window.__lat!==null||performance.now()-window.__t0>8000", timeout=10000)
                latency = page.evaluate("window.__lat")
                self.assertIsNotNone(latency, "the Preview never reached the new state")
                samples[bucket].append(latency)
                page.wait_for_timeout(250)

            page.click('[data-r4-tab="design"]')
            for i in range(8):
                measure(lambda i=i: (page.fill('input[data-r4-field-key="campaign_panel_title"]', f"پنل {i}"),
                                     page.dispatch_event('input[data-r4-field-key="campaign_panel_title"]', "change")), "simple")
            page.click('[data-r4-tab="content"]')
            for i, mode in enumerate(["grid", "catalog_grid", "campaign_band", "carousel"] * 2):
                measure(lambda mode=mode: page.select_option('select[data-r4-field-key="display_mode"]', mode), "structural")
        finally:
            context.close()
        report = {k: (round(statistics.median(v)), round(sorted(v)[max(0, int(len(v) * .95) - 1)])) for k, v in samples.items()}
        print("latency (median, p95) ms:", report)
        # Local QA targets are 200/500 ms (simple) and 350/800 ms (structural); the assertion leaves headroom for a loaded
        # CI box. The measured numbers are printed above and recorded in the report.
        self.assertLessEqual(report["simple"][0], 450, report)
        self.assertLessEqual(report["structural"][0], 600, report)

    @override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_composition_launcher_at_studio_breakpoints(self):
        for width, height in ((1440, 900), (1400, 750), (1366, 650), (1093, 560), (1024, 600)):
            with self.subTest(width=width, height=height):
                context, page = self._page(width, "/admin-portal/storefront-builder/r4/", authed=True, height=height)
                try:
                    trigger = page.get_by_role("button", name="ترکیب عناصر", exact=True)
                    tools = page.get_by_role("complementary", name="کتابخانهٔ عناصر")
                    self.assertFalse(tools.is_visible())
                    trigger.click()
                    tools.get_by_role("button", name="کانتینر", exact=True).click(trial=True)
                    page.locator('[data-composition-status][data-state="ready"]').wait_for()
                    self.assertEqual(trigger.get_attribute("aria-expanded"), "true")
                    tools.get_by_role("button", name="بستن کتابخانه").click()
                    self.assertFalse(tools.is_visible())
                    self.assertTrue(trigger.evaluate("el => el === document.activeElement"))
                    page.reload(wait_until="networkidle")
                    trigger.click()
                    tools.get_by_role("button", name="کانتینر", exact=True).click(trial=True)
                    self.assertEqual(self.errors, [])
                finally:
                    context.close()

    @override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_composition_announcement_acceptance_in_existing_editor(self):
        from apps.storefront_builder.models import StorefrontLayout

        previous = StorefrontLayout.objects.get(store=self.store).published_version_id
        context, page = self._page(1366, "/admin-portal/storefront-builder/r4/", authed=True, height=650)
        try:
            studio_toolbar = page.locator(".rs-app > .editor-topbar")
            workspace = page.locator(".rs-app > .rs-body")
            toolbar_bounds = studio_toolbar.bounding_box()
            workspace_bounds = workspace.bounding_box()
            self.assertEqual(toolbar_bounds["width"], workspace_bounds["width"])
            self.assertAlmostEqual(toolbar_bounds["y"] + toolbar_bounds["height"], workspace_bounds["y"], delta=1)
            frame = page.frame_locator("#r4PreviewFrame")
            toolbar = page.locator("[data-cmp-toolbar]")
            library = page.get_by_role("complementary", name="کتابخانهٔ عناصر")
            launch = page.get_by_role("button", name="ترکیب عناصر", exact=True)

            def action(name):
                return toolbar.locator(f'[data-composition-action="{name}"]')

            def evidence(name, target=page):
                folder = os.environ.get("SFB_SCREENSHOT_DIR")
                if folder:
                    Path(folder).mkdir(parents=True, exist_ok=True)
                    target.screenshot(path=str(Path(folder) / f"a01-{name}.png"))

            def mutate(gesture):
                revision = page.evaluate("RastiSiR4.revision")
                gesture()
                page.wait_for_function("(revision) => RastiSiR4.revision > revision", arg=revision)
                page.locator('[data-composition-status][data-state="saved"]').wait_for()

            def saved_region():
                layout = StorefrontLayout.objects.get(store=self.store)
                return next(iter(layout.draft_version.composition["regions"].values()))

            def node(node_id):
                return frame.locator(f'[data-composition-node="{node_id}"]')

            def drag_between(source, target):
                x, y = source["x"] + source["width"] / 2, source["y"] + source["height"] / 2
                page.mouse.move(x, y)
                page.mouse.down()
                x, y = target["x"] + target["width"] / 2, target["y"] + target["height"] / 2
                page.mouse.move(x, y, steps=20)
                page.mouse.move(x + 2, y)
                page.mouse.up()

            def resize(index, desired, cancel=False):
                handle = frame.locator("[data-composition-handle]").nth(index)
                handle.scroll_into_view_if_needed()
                box = handle.bounding_box()
                group = saved_region()
                root = group["root"]
                tracks = group["nodes"][root]["layout"]["tracks"]
                width = node(root).bounding_box()["width"]
                delta = (tracks[index]["weight"] - desired) * width / 10000
                start_x, start_y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                page.mouse.move(start_x, start_y)
                page.mouse.down()
                page.mouse.move(start_x + delta, start_y, steps=7)
                handle.locator(".sfb-composition-resize-value").wait_for()
                if cancel:
                    handle.dispatch_event("pointercancel")
                page.mouse.up()

            save = page.locator('[data-composition-dialog] button[value="save"]')
            style_tab = page.get_by_role("tab", name="ظاهر و تایپوگرافی")
            layout_tab = page.get_by_role("tab", name="چیدمان و دستگاه")

            def field(name):
                return page.locator(f'[data-composition-dialog] [name="{name}"]')

            def select_root_layer():
                page.locator('[data-rastisi-action="composer-panel"]').click()
                page.get_by_role("button", name="کانتینر 1", exact=True).click()
                page.locator("[data-cmp-panel-close]").click()

            def element_resize(node_id, axis, distance, cancel=False, capture=None):
                handle = node(node_id).locator(f':scope > [data-composition-size-handle][data-dimension="{axis}"]')
                handle.scroll_into_view_if_needed()
                box = handle.bounding_box()
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x - distance if axis == "width" else x, y + distance if axis == "height" else y, steps=7)
                handle.locator(".sfb-composition-resize-value").wait_for()
                if capture:
                    evidence(capture)
                if cancel:
                    handle.dispatch_event("pointercancel")
                page.mouse.up()

            if os.environ.get("SFB_SCREENSHOT_DIR"):
                page.evaluate("RastiSiR4.setZoom(0.96)")
            evidence("00-workspace")
            grid = page.get_by_role("button", name="شبکه ۱۲ ستونی")
            grid.click()
            page.locator("[data-r4-v4-grid]").wait_for()
            self.assertEqual(page.locator("[data-r4-v4-grid] > div").count(), 12)
            evidence("00a-grid")
            grid.click()
            page.locator("[data-r4-v4-grid]").wait_for(state="hidden")
            self.assertEqual(page.get_by_role("button", name="۱. Master Studio").count(), 0)
            evidence("00b-merchant-no-master-button")
            page.get_by_role("button", name="۲. Template Gallery").click()
            page.get_by_role("heading", name="گالری عمومی قالب‌های فروشگاهی RastiSi").wait_for()
            page.locator("[data-rs-gallery-grid] .tpl-market-card").first.wait_for()
            evidence("00c-template-gallery")
            page.keyboard.press("Escape")
            launch.click()
            library.wait_for()
            page.locator('[data-composition-status][data-state="ready"]').wait_for()
            evidence("01-library")
            frame_box = page.locator("#r4PreviewFrame").bounding_box()
            card = library.get_by_role("button", name="کانتینر", exact=True)
            mutate(lambda: drag_between(card.bounding_box(), frame_box))
            root = saved_region()["root"]
            action("layout").wait_for()
            action("close").click()
            toolbar.wait_for(state="hidden")
            self.assertEqual(root, saved_region()["root"])
            evidence("02-empty-container")
            node(root).click(position={"x": 40, "y": 17})
            action("layout").wait_for()
            evidence("02b-selected-container")
            evidence("03-contextual-toolbar")
            action("layout").click()
            page.get_by_role("menuitem", name="3 ستون").wait_for()
            evidence("04-visual-layout")
            mutate(lambda: page.get_by_role("menuitem", name="3 ستون").click())
            cells = saved_region()["nodes"][root]["children"]
            self.assertEqual(
                [track["weight"] for track in saved_region()["nodes"][root]["layout"]["tracks"]],
                [3334, 3333, 3333],
            )
            evidence("05-equal-columns")
            revision = page.evaluate("RastiSiR4.revision")
            resize(0, 2000, cancel=True)
            self.assertEqual(page.evaluate("RastiSiR4.revision"), revision)
            mutate(lambda: resize(0, 2000))
            mutate(lambda: resize(1, 2000))
            self.assertEqual(
                [track["weight"] for track in saved_region()["nodes"][root]["layout"]["tracks"]],
                [2000, 2000, 6000],
            )
            evidence("06-20-20-60")
            select_root_layer()
            revision = page.evaluate("RastiSiR4.revision")
            element_resize(root, "height", 20, cancel=True)
            self.assertEqual(page.evaluate("RastiSiR4.revision"), revision)
            mutate(lambda: element_resize(root, "height", 48, capture="13-container-resize"))
            self.assertEqual(page.evaluate("RastiSiR4.revision"), revision + 1)
            self.assertEqual(saved_region()["nodes"][root]["style"]["height"]["mode"], "fixed")
            select_root_layer()
            action("edit").click()
            layout_tab.click()
            field("height_mode").select_option("hug")
            field("width_mode").select_option("fill")
            style_tab.click()
            field("background").fill("#AEBFB7")
            field("padding_px").fill("8")
            layout_tab.click()
            field("gap_px").fill("4")
            evidence("14-padding-and-spacing")
            style_tab.click()
            evidence("14b-padding-and-border")
            mutate(save.click)
            node(cells[1]).click(position={"x": 40, "y": 17})
            action("layout").click()
            mutate(lambda: page.get_by_role("menuitem", name="2 ردیف").click())
            saved = saved_region()["nodes"]
            nested = saved[saved[cells[1]]["children"][0]]["children"]
            evidence("07-nested-cells")
            node(nested[0]).locator(':scope > [data-composition-cell-add]').hover()
            evidence("08-cell-plus")
            for cell, label in ((cells[0], "متن"), (cells[2], "آیکون"), (nested[0], "دکمه"), (nested[1], "دکمه")):
                node(cell).locator(':scope > [data-composition-cell-add]').click()
                library.wait_for()
                mutate(lambda: library.get_by_role("button", name=label, exact=True).click())
                library.get_by_role("button", name="بستن کتابخانه").click()
            text_id = saved_region()["nodes"][cells[0]]["children"][0]
            mutate(lambda: drag_between(node(text_id).bounding_box(), node(cells[2]).bounding_box()))
            self.assertIn(text_id, saved_region()["nodes"][cells[2]]["children"])
            mutate(lambda: drag_between(node(text_id).bounding_box(), node(cells[0]).bounding_box()))
            self.assertIn(text_id, saved_region()["nodes"][cells[0]]["children"])
            evidence("09-independent-elements")
            node(text_id).click()
            action("edit").click()
            page.get_by_label("متن", exact=True).fill("ارسال رایگان ویژه")
            evidence("10a-content")
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            font_size = page.locator('[name="font_size_px"]')
            font_slider = page.locator('[data-composition-control="font_size_px"]')
            font_slider.focus()
            font_slider.press("Home")
            self.assertEqual(font_size.input_value(), "10")
            font_size.fill("24")
            self.assertEqual(font_slider.input_value(), "24")
            foreground = page.locator('[name="foreground"]')
            swatch = page.locator('[data-composition-control="foreground"]')
            foreground.fill("#403832")
            self.assertEqual(swatch.input_value(), "#403832")
            evidence("10-inspector")
            mutate(lambda: page.locator('[data-composition-dialog] button[value="save"]').click())
            self.assertEqual(
                saved_region()["nodes"][text_id]["style"],
                {"font_size_px": 24, "foreground": "#403832"},
            )
            action("edit").click()
            style_tab.click()
            field("foreground").fill("#FFFFFF")
            mutate(save.click)
            buttons = []
            for cell, label, link, width in zip(nested, ("فروشگاه", "جزئیات"), ("/products/", "/about/"), (108, 132), strict=True):
                button = saved_region()["nodes"][cell]["children"][0]
                node(button).click()
                action("edit").click()
                page.get_by_label("متن", exact=True).fill(label)
                page.get_by_label("نشانی", exact=True).fill(link)
                style_tab.click()
                field("background").fill("#FFDA55")
                field("radius_px").fill("12")
                field("padding_px").fill("4")
                field("foreground").fill("#332A14")
                field("align").select_option("center")
                layout_tab.click()
                field("width_mode").select_option("fixed")
                field("width_px").fill(str(width))
                field("height_mode").select_option("hug")
                evidence("15-sizing-modes")
                mutate(save.click)
                buttons.append(button)
            node(buttons[-1]).click()
            revision = page.evaluate("RastiSiR4.revision")
            mutate(lambda: element_resize(buttons[-1], "height", 12, capture="16-button-resize"))
            self.assertEqual(page.evaluate("RastiSiR4.revision"), revision + 1)
            styles = [saved_region()["nodes"][button]["style"] for button in buttons]
            self.assertEqual([style["width"]["px"] for style in styles], [108, 132])
            self.assertEqual([style["height"]["mode"] for style in styles], ["hug", "fixed"])
            self.assertEqual(node(buttons[0]).evaluate("element => getComputedStyle(element).borderRadius"), "12px")
            evidence("17-rounded-buttons")
            corner = node(buttons[-1]).locator(':scope > [data-composition-size-handle][data-dimension="corner"]')
            corner.scroll_into_view_if_needed()
            box = corner.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            revision = page.evaluate("RastiSiR4.revision")

            def resize_corner():
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + 10, y + 10, steps=6)
                corner.locator(".sfb-composition-resize-value").wait_for()
                evidence("17b-corner-resize")
                page.mouse.up()

            mutate(resize_corner)
            self.assertEqual(page.evaluate("RastiSiR4.revision"), revision + 1)
            corner_style = saved_region()["nodes"][buttons[-1]]["style"]
            self.assertLess(corner_style["width"]["px"], styles[-1]["width"]["px"])
            self.assertGreater(corner_style["height"]["px"], styles[-1]["height"]["px"])
            icon = node(saved_region()["nodes"][cells[2]]["children"][0]).locator("img")
            self.assertTrue(icon.evaluate("element => element.complete && element.naturalWidth > 0"))
            node(cells[2]).locator(':scope > [data-composition-cell-add]').click()
            library.get_by_role("button", name="بستن کتابخانه").click()
            action("parent").click()
            mutate(lambda: action("place").click())
            evidence("11-announcement")
            page.get_by_role("combobox", name="دستگاه پیش‌نمایش").select_option("mobile")
            self.assertEqual(frame.locator("html").evaluate("el => el.ownerDocument.defaultView.innerWidth"), 390)
            action("edit").click()
            page.locator('[data-composition-dialog] select[name="axis"]').select_option("block")
            mutate(lambda: page.locator('[data-composition-dialog] button[value="save"]').click())
            self.assertEqual(saved_region()["nodes"][root]["overrides"]["mobile"]["layout"]["axis"], "block")
            page.locator("[data-r4-zoom-fit]").click()
            if os.environ.get("SFB_SCREENSHOT_DIR"):
                print("Mobile tracks (CSS px):", node(root).evaluate(
                    "element => getComputedStyle(element).gridTemplateRows"
                ), flush=True)
            rows = node(root).evaluate("element => getComputedStyle(element).gridTemplateRows")
            self.assertLess(max(float(row.removesuffix("px")) for row in rows.split()), 120)
            evidence("12-mobile")
            with page.expect_navigation(wait_until="networkidle"):
                page.locator("#r4UndoButton").click()
            self.assertNotIn("mobile", saved_region()["nodes"][root].get("overrides", {}))
            with page.expect_navigation(wait_until="networkidle"):
                page.locator("#r4RedoButton").click()
            self.assertEqual(saved_region()["nodes"][root]["overrides"]["mobile"]["layout"]["axis"], "block")
            page.reload(wait_until="networkidle")
            with page.expect_popup() as opened:
                page.locator('[data-rastisi-action="public-preview"]').click()
            preview = opened.value
            preview.get_by_text("ارسال رایگان ویژه").wait_for()
            self.assertEqual(preview.locator(".sfb-composition a").count(), 0)
            preview.set_viewport_size({"width": 390, "height": 650})
            evidence("18-draft-preview", preview)
            def geometry(target):
                return target.locator(".sfb-composition-node").evaluate_all(
                    """nodes => nodes.map(node => {
                      const {width, height} = node.getBoundingClientRect();
                      const {backgroundColor, borderRadius} = getComputedStyle(node);
                      return [width, height, backgroundColor, borderRadius];
                    })"""
                )
            draft_geometry = geometry(preview)
            public = context.new_page()
            public.goto(self.public_base + "/")
            self.assertEqual(public.locator(".sfb-composition").count(), 0)
            page.locator("#r4PublishButton").click()
            page.locator('[data-rastisi-action="confirm-publish"]').click()
            page.wait_for_function(
                "() => document.querySelector('[data-rs-draft-changed]').dataset.rsDraftChanged === 'false'"
            )
            public.reload(wait_until="networkidle")
            self.assertIn("ارسال رایگان ویژه", public.locator(".sfb-composition").inner_text())
            self.assertEqual(public.locator(".sfb-composition a").count(), 2)
            self.assertEqual(public.get_by_role("link", name="فروشگاه", exact=True).get_attribute("href"), "/products/")
            self.assertEqual(public.get_by_role("link", name="جزئیات", exact=True).get_attribute("href"), "/about/")
            public.set_viewport_size({"width": 390, "height": 650})
            self.assertEqual(geometry(public), draft_geometry)
            evidence("19-published", public)
            page.goto(self.base + "/admin-portal/storefront-builder/history/", wait_until="networkidle")
            page.once("dialog", lambda prompt: prompt.accept())
            with page.expect_navigation(wait_until="networkidle"):
                page.locator(f'[data-r4-restore-url$="/restore/{previous}/"]').click()
            self.assertEqual(StorefrontLayout.objects.get(store=self.store).draft_version.composition, {})
            page.goto(self.base + "/admin-portal/storefront-builder/r4/", wait_until="networkidle")
            page.locator("#r4PublishButton").click()
            page.locator('[data-rastisi-action="confirm-publish"]').click()
            page.wait_for_function(
                "() => document.querySelector('[data-rs-draft-changed]').dataset.rsDraftChanged === 'false'"
            )
            public.reload(wait_until="networkidle")
            self.assertEqual(public.locator(".sfb-composition").count(), 0)
        finally:
            context.close()
    @override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_v4_section_library_preserves_home_inventory_and_uses_r4_history(self):
        from apps.storefront_builder.models import StorefrontSection
        from apps.storefront_builder.section_registry import list_library_groups

        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/", authed=True)
        try:
            rail = page.locator('[data-rail="sections"]')
            panel = page.locator("#r4-v4-section-library")
            rail.click()
            panel.wait_for()
            self.assertEqual(page.locator('[data-rs-modal-root] [role="dialog"]').count(), 0)
            self.assertEqual(rail.get_attribute("aria-expanded"), "true")
            cards = panel.locator('[data-rastisi-action="section-library-insert"]')
            self.assertEqual(
                set(cards.evaluate_all("cards => cards.map(card => card.dataset.key)")),
                {section.key for _, group in list_library_groups("home") for section in group},
            )
            folder = os.environ.get("SFB_SCREENSHOT_DIR")
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(folder) / "v4-r4-section-library.png"))
            card = panel.locator('[data-rastisi-action="section-library-insert"][data-key="newest_products"]').first
            panel.get_by_role("searchbox").fill(card.get_attribute("data-rs-library-label"))
            card.wait_for()
            draft = layout_service.get_or_create_draft(self.store)
            sections = StorefrontSection.objects.filter(page__version=draft, section_key="newest_products")
            previous = set(sections.values_list("id", flat=True))
            revision = page.evaluate("RastiSiR4.revision")
            card.click()
            page.wait_for_function("previous => RastiSiR4.revision > previous", arg=revision)
            section = sections.exclude(pk__in=previous).get()
            page.frame_locator("#r4PreviewFrame").locator(f'[data-section-id="{section.pk}"]').wait_for()
            self.assertEqual(page.evaluate("RastiSiR4.revision"), revision + 1)
            page.keyboard.press("Escape")
            panel.wait_for(state="hidden")
            page.locator("#r4UndoButton").click()
            page.wait_for_function("previous => RastiSiR4.revision > previous", arg=revision + 1)
            page.frame_locator("#r4PreviewFrame").locator(f'[data-section-id="{section.pk}"]').wait_for(state="detached")
            page.wait_for_load_state("networkidle")
            self.assertFalse(sections.exclude(pk__in=previous).exists())
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_customer_studio_creates_and_publishes_a_shared_collection(self):
        from io import BytesIO
        from tempfile import TemporaryDirectory

        from PIL import Image

        from apps.catalog.models import MerchantCollection
        from apps.storefront_builder.models import StorefrontSection

        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))
        draft = layout_service.get_existing_draft(self.store)
        previous = draft.layout.published_version.version_number
        products = list(Product.objects.filter(store=self.store).order_by("pk")[:2])
        ctx, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        sections = StorefrontSection.objects.filter(page__version=draft)
        evidence = os.environ.get("SFB_SCREENSHOT_DIR")
        name, title = "کالکشن آزمایشی استودیو", "ساعت‌های کالکشن"

        def add_section(key, label):
            before = list(sections.values_list("pk", flat=True))
            page.locator('[data-rail="sections"]').click()
            with page.expect_navigation():
                page.get_by_role("button", name=label + " + درج", exact=True).first.click()
            return sections.exclude(pk__in=before).get(section_key=key)

        def open_settings(section):
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{section.pk}"]').click()
            page.locator("#hudEdit").click()

        def save_settings():
            with page.expect_response(lambda response: response.request.method == "POST" and "/mutate/" in response.url) as reply:
                page.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
            self.assertTrue(reply.value.ok, reply.value.text())
            expect(page.locator("#modalBackdrop")).not_to_have_class(re.compile(r"\bopen\b"), timeout=18000)

        try:
            section = add_section("product_section", "بخش محصولات")
            open_settings(section)
            page.get_by_label("عنوان بخش", exact=True).fill(title)
            page.get_by_role("button", name="+ ساخت کالکشن جدید", exact=True).click()
            page.get_by_label("نام کالکشن", exact=True).fill(name)
            page.get_by_label("توضیحات کالکشن (اختیاری)", exact=True).fill("عضویت مشترک پنل و استودیو")
            image = BytesIO()
            Image.new("RGB", (24, 24), "#0e5131").save(image, format="PNG")
            page.get_by_label("تصویر کالکشن (اختیاری)", exact=True).set_input_files({
                "name": "spring.png", "mimeType": "image/png", "buffer": image.getvalue(),
            })
            for product in products:
                page.get_by_label("جستجوی کالا با نام یا SKU", exact=True).fill(product.sku)
                page.get_by_role("button", name=f"انتخاب {product.name} · {product.sku}", exact=True).click()
            if evidence:
                page.screenshot(path=str(Path(evidence) / "mission6-studio-create.png"))
            with page.expect_response(lambda response: response.request.method == "POST" and "/collections/picker/create/" in response.url) as reply:
                page.get_by_role("button", name="ساخت و انتخاب کالکشن", exact=True).click()
            self.assertEqual(reply.value.status, 201)
            collection = MerchantCollection.objects.get(store=self.store, pk=reply.value.json()["id"])
            self.assertEqual(list(collection.items.values_list("product_id", flat=True)), [p.pk for p in products])
            self.assertTrue(collection.image.storage.exists(collection.image.name))
            expect(page.locator("#modalBody ol li").filter(has_text=name)).to_be_visible()
            save_settings()
            section.refresh_from_db()
            self.assertEqual(section.settings["data_source"], "collection")

            tiles = add_section("collection_tiles", "کارت‌های کالکشن")
            open_settings(tiles)
            page.get_by_label("روش انتخاب", exact=True).select_option("manual")
            page.get_by_label("جستجوی منبع", exact=True).fill(name)
            result = page.get_by_label("نتایج جستجو", exact=True)
            expect(result.locator(f'option[value="{collection.pk}"]')).to_have_count(1)
            result.select_option(str(collection.pk))
            page.get_by_role("button", name="ثبت انتخاب", exact=True).click()
            save_settings()
            page.reload(wait_until="networkidle")
            tiles.refresh_from_db()
            self.assertEqual(tiles.settings["collection_ids"], [collection.pk])
            for action, expected in (("#btnUndo", []), ("#btnRedo", [collection.pk])):
                with page.expect_navigation():
                    page.locator(action).click()
                tiles.refresh_from_db()
                self.assertEqual(tiles.settings.get("collection_ids") or [], expected)

            page.locator("#btnStudioPreview").click()
            preview = page.frame_locator('iframe[title="پیش‌نمایش پیش‌نویس"]')
            expect(preview.get_by_text(title, exact=True)).to_be_visible(timeout=15000)
            expect(preview.get_by_text(name, exact=True)).to_be_visible()
            page.locator("#btnExitPreview").click()
            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار", exact=True).click()
            public = ctx.new_page()
            for width in (1440, 768, 390):
                public.set_viewport_size({"width": width, "height": 900})
                public.goto(self.public_base + "/", wait_until="networkidle")
                expect(public.get_by_text(title, exact=True)).to_be_visible()
                expect(public.get_by_text(name, exact=True)).to_be_visible()
                if evidence:
                    public.screenshot(path=str(Path(evidence) / f"mission6-collection-{width}.png"))

            admin = ctx.new_page()
            admin.goto(f"{self.base}/admin-portal/collections/{collection.pk}/products/")
            for product in products:
                expect(admin.locator("#collectionItemsList").get_by_text(product.name, exact=True)).to_be_visible()
            removed = collection.items.get(product=products[0])
            admin.once("dialog", lambda dialog: dialog.accept())
            admin.locator(f'[data-id="{removed.pk}"] button[title="حذف از کالکشن"]').click()
            expect(admin.locator(f'#collectionItemsList [data-id="{removed.pk}"]')).to_have_count(0)
            public.reload(wait_until="networkidle")
            product_rail = public.locator(".rsec").filter(has=public.get_by_text(title, exact=True)).last
            expect(product_rail.get_by_text(products[0].name, exact=True)).to_have_count(0)
            expect(product_rail.locator(".pcard .name").filter(has_text=re.compile(rf"^{re.escape(products[1].name)}$"))).to_be_visible()

            page.get_by_role("button", name="نسخه منتشرشده", exact=True).click()
            page.get_by_role("button", name=f"بازگردانی نسخه {previous}", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="جایگزینی پیش‌نویس با این نسخه", exact=True).click()
            self.assertFalse(layout_service.get_existing_draft(self.store).sections.filter(settings__title=title).exists())
            self.assertTrue(MerchantCollection.objects.filter(pk=collection.pk).exists())
        finally:
            ctx.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_dashboard_collection_management_across_product_searches(self):
        from apps.catalog.models import MerchantCollection

        products = list(Product.objects.filter(store=self.store).order_by("pk")[:3])
        ctx, page = self._page(1440, "/admin-portal/collections/new/", authed=True)
        name = "کالکشن آزمون مدیریت"
        try:
            page.locator("#id_name").fill(name)
            page.get_by_role("button", name="ساخت کالکشن و افزودن کالا", exact=True).click()
            search = page.locator("#collectionProductSearch")
            for product in products:
                search.fill(product.sku)
                page.locator(f'#collectionProductSearchResults input[value="{product.pk}"]').check()
            page.get_by_role("button", name="افزودنِ انتخاب‌شده‌ها").click()
            items = page.locator("#collectionItemsList [data-id]")
            expect(items).to_have_count(3)
            collection = MerchantCollection.objects.get(store=self.store, name=name)
            self.assertEqual(list(collection.items.values_list("product_id", flat=True)), [p.pk for p in products])
            second = collection.items.get(product=products[1])
            page.locator(f'[data-id="{second.pk}"] button[title="جابه‌جایی به بالا"]').click()
            expect(items.first).to_have_attribute("data-id", str(second.pk))
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator(f'[data-id="{second.pk}"] button[title="حذف از کالکشن"]').click()
            expect(items).to_have_count(2)
            if evidence := os.environ.get("SFB_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(evidence) / "mission6-dashboard-membership.png"))

            page.goto(f"{self.base}/admin-portal/collections/{collection.pk}/edit/")
            page.locator("#id_name").fill("کالکشن ویرایش‌شده")
            page.get_by_role("button", name="ذخیره تغییرات", exact=True).click()
            row = page.get_by_role("row").filter(has_text="کالکشن ویرایش‌شده")
            row.get_by_role("button", name="غیرفعال‌سازی", exact=True).click()
            expect(row.get_by_role("button", name="فعال‌سازی", exact=True)).to_be_visible()
            row.get_by_role("button", name="فعال‌سازی", exact=True).click()
            expect(row.get_by_role("button", name="غیرفعال‌سازی", exact=True)).to_be_visible()
            page.once("dialog", lambda dialog: dialog.accept())
            row.locator('button[hx-post$="/delete/"]').click()
            expect(row).to_have_count(0)
            self.assertEqual(Product.objects.filter(pk__in=[product.pk for product in products]).count(), 3)
        finally:
            ctx.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_amazing_offers_settings_preserve_the_real_promotion(self):
        from datetime import timedelta
        from io import BytesIO
        from tempfile import TemporaryDirectory

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.urls import reverse
        from PIL import Image

        from apps.catalog.models import Brand
        from apps.catalog.services.product_image_service import add_product_image

        from apps.storefront_builder.models import StorefrontSection
        from apps.storefront_builder.section_registry import SECTION_REGISTRY

        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))
        draft = layout_service.get_existing_draft(self.store)
        product = Product.objects.get(store=self.store, sku="PAR-0")
        end = timezone.now() + timedelta(hours=5)
        product.brand = Brand.objects.create(store=self.store, slug="promotion-brand", name="برند آزمایشی")
        raster = BytesIO()
        Image.new("RGBA", (8, 8), (0, 100, 40, 125)).save(raster, format="PNG")
        add_product_image(product, SimpleUploadedFile("offer.png", raster.getvalue(), content_type="image/png"))
        product.discount_ends_at = end
        product.discount_percent = 50
        product.subtitle = "زیرعنوان واقعی کالا"
        product.save(update_fields=["brand", "discount_ends_at", "discount_percent", "subtitle"])
        Product.objects.filter(store=self.store, sku="PAR-3").update(
            discount_ends_at=timezone.now() - timedelta(hours=1), discount_percent=90,
        )
        sections = StorefrontSection.objects.filter(page__version=draft)
        before = list(sections.values_list("pk", flat=True))
        previous = draft.layout.published_version.version_number
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            page.locator('[data-rail="sections"]').click()
            library = page.locator("#leftPanelBody")
            for key in (
                "product_section", "newest_products", "best_sellers", "discounted_products", "amazing_offers",
                "collection_tiles", "brand_carousel", "blog_posts",
            ):
                label = SECTION_REGISTRY[key].label_fa
                expect(library.get_by_role("button", name=label + " + درج", exact=True).first).to_be_visible()
            with page.expect_navigation():
                library.get_by_role("button", name="پیشنهادهای شگفت‌انگیز + درج", exact=True).click()
            section = sections.exclude(pk__in=before).get(section_key="amazing_offers")

            def open_inspector():
                page.locator('[data-rail="layers"]').click()
                library.locator(f'[data-v4-layer="{section.pk}"]').click()
                page.locator("#hudEdit").click()

            open_inspector()
            modal = page.locator("#modalBackdrop")
            expect(modal.get_by_role("tab", name="محتوا", exact=True)).to_have_attribute("aria-selected", "true")
            modal.get_by_label("عنوان بخش", exact=True).fill("پیشنهاد آزمایشی")
            modal.get_by_label("حداکثر تعداد پیشنهاد", exact=True).fill("4")
            modal.get_by_role("tab", name="طراحی", exact=True).click()
            modal.get_by_label("نوع پس‌زمینه", exact=True).select_option("color")
            modal.get_by_label("رنگ پس‌زمینه", exact=True).fill("#123456")
            modal.get_by_role("tab", name="پیشرفته", exact=True).click()
            modal.get_by_label("مدت پیش‌فرض کمپین (ساعت)", exact=True).fill("12")
            modal.get_by_label("نمایش زیرعنوان در کارت کالا", exact=True).check()
            modal.get_by_label("قاب تصویر کالا", exact=True).select_option("organic")
            modal.get_by_label("جای قیمت کالا", exact=True).select_option("hanging")
            if evidence := os.environ.get("SFB_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(evidence) / "legacy-amazing-offers-inspector.png"))
            with page.expect_navigation():
                modal.get_by_role("button", name="ذخیره در پیش‌نویس").click()
            section.refresh_from_db()
            self.assertEqual(section.settings["title"], "پیشنهاد آزمایشی")
            self.assertEqual(section.settings["item_limit"], 4)
            self.assertEqual(section.settings["deadline_hours"], 12)
            self.assertEqual(section.settings["background"]["color"], "#123456")
            product.refresh_from_db()
            self.assertEqual(product.discount_ends_at, end)
            canvas = page.frame_locator("#canvasRoot iframe").locator(f'[data-section-id="{section.pk}"]')
            expect(canvas.locator(".special-list-name")).to_have_count(4, timeout=15000)
            expect(canvas.locator(".amazing-offers-section")).to_have_attribute("data-card-frame", "organic")
            expect(canvas.locator(".amazing-offers-section")).to_have_attribute("data-card-price", "hanging")
            expect(canvas.get_by_text("زیرعنوان واقعی کالا", exact=True)).to_be_visible()
            expect(canvas.locator("[data-deadline]")).to_have_attribute("data-deadline", end.isoformat())
            expect(canvas.get_by_text("کالای شماره 3", exact=True)).to_have_count(0)
            expect(canvas.get_by_text("پیشنهاد آزمایشی", exact=True)).to_be_visible()
            if evidence:
                page.screenshot(path=str(Path(evidence) / "legacy-amazing-offers-rendered.png"))
            page.reload(wait_until="networkidle")
            open_inspector()
            expect(modal.get_by_label("عنوان بخش", exact=True)).to_have_value("پیشنهاد آزمایشی")
            page.locator("#modalClose").click()
            with page.expect_navigation():
                page.locator("#btnUndo").click()
            section.refresh_from_db()
            self.assertNotEqual(section.settings.get("title"), "پیشنهاد آزمایشی")
            with page.expect_navigation():
                page.locator("#btnRedo").click()
            expect(canvas.get_by_text("پیشنهاد آزمایشی", exact=True)).to_be_visible()
            expect(canvas.get_by_text("برند آزمایشی", exact=True)).to_be_visible()
            expect(canvas.locator(".special-image img").first).to_have_attribute("src", re.compile(r"\.png$"))
            expect(canvas.locator(".special-buy").first).to_have_attribute(
                "href", reverse("catalog:product-detail", args=[product.slug]),
            )
            public = context.new_page()
            public.goto(self.public_base + "/")
            expect(public.get_by_text("پیشنهاد آزمایشی", exact=True)).to_have_count(0)
            page.locator("#btnStudioPreview").click()
            preview = page.frame_locator('iframe[title="پیش‌نمایش پیش‌نویس"]').locator(".amazing-offers-section").filter(
                has_text="پیشنهاد آزمایشی",
            )
            expect(preview.locator(".special-list-name")).to_have_count(4, timeout=15000)
            page.locator("#btnExitPreview").click()
            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار", exact=True).click()
            public.set_viewport_size({"width": 390, "height": 850})
            public.reload(wait_until="networkidle")
            published = public.locator(".amazing-offers-section").filter(has_text="پیشنهاد آزمایشی")
            expect(published.locator(".special-list-name").last).to_be_visible()
            expect(published.locator("[data-deadline]")).to_have_attribute("data-deadline", end.isoformat())
            if evidence:
                public.screenshot(path=str(Path(evidence) / "legacy-amazing-offers-published-mobile.png"))
            page.get_by_role("button", name="نسخه منتشرشده", exact=True).click()
            page.get_by_role("button", name=f"بازگردانی نسخه {previous}", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="جایگزینی پیش‌نویس با این نسخه", exact=True).click()
            self.assertFalse(layout_service.get_existing_draft(self.store).sections.filter(
                section_key="amazing_offers", settings__title="پیشنهاد آزمایشی",
            ).exists())
            public.reload()
            expect(published.get_by_text("پیشنهاد آزمایشی", exact=True)).to_be_visible()
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_commercial_inspector_edits_conditional_settings_and_opens_media(self):
        from io import BytesIO

        from PIL import Image

        from apps.content.models import MediaAsset
        from apps.storefront_builder.models import StorefrontSection

        draft = layout_service.get_existing_draft(self.store)
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            sections = StorefrontSection.objects.filter(page__version=draft)
            hero = sections.filter(section_key="hero_banner").first()
            if hero is None:
                page.locator('[data-rail="sections"]').click()
                with page.expect_navigation():
                    page.locator("#leftPanelBody").get_by_role("button", name="اسلایدر اصلی + درج", exact=True).click()
                hero = sections.filter(section_key="hero_banner").latest("pk")
            page.locator('[data-rail="layers"]').click()
            page.locator(f'#leftPanelBody [data-v4-layer="{hero.pk}"]').click()
            page.locator("#hudEdit").click()
            mode = page.get_by_label("مدل نمایش", exact=True)
            side = page.get_by_label("جای تصویر", exact=True)
            ratio = page.get_by_label("نسبت تصویر اسلایدر (دسکتاپ)", exact=True)
            mode.select_option("clean_slider")
            page.get_by_role("tab", name="پیشرفته", exact=True).click()
            expect(ratio).to_be_visible()
            ratio.select_option("1.78")
            page.get_by_role("tab", name="محتوا", exact=True).click()
            mode.select_option("split")
            page.get_by_role("tab", name="پیشرفته", exact=True).click()
            expect(ratio).to_be_hidden()
            expect(side).to_be_visible()
            side.select_option("start")
            page.get_by_role("tab", name="طراحی", exact=True).click()
            page.get_by_label("نوع پس‌زمینه", exact=True).select_option("color")
            page.get_by_label("رنگ پس‌زمینه", exact=True).fill("#123456")
            page.get_by_label("تایپوگرافی مستقل", exact=True).check()
            page.get_by_label("قلم بخش", exact=True).select_option("Georgia")
            with page.expect_navigation():
                page.get_by_role("button", name="ذخیره در پیش‌نویس").click()
            hero.refresh_from_db()
            self.assertEqual(hero.settings["hero_style"], "split")
            self.assertEqual(hero.settings["image_side"], "start")
            self.assertEqual(hero.settings["background"]["color"], "#123456")
            self.assertEqual(hero.settings["appearance_overrides"]["typography"]["font"], "Georgia")
            self.assertNotEqual(hero.settings.get("slider_ratio"), "1.78")
            page.locator('[data-rail="layers"]').click()
            page.locator(f'#leftPanelBody [data-v4-layer="{hero.pk}"]').click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="پیشرفته", exact=True).click()
            expect(page.get_by_label("جای تصویر", exact=True)).to_have_value("start")
            page.get_by_role("tab", name="طراحی", exact=True).click()
            page.get_by_label("نوع پس‌زمینه", exact=True).select_option("image")
            raster = BytesIO()
            Image.new("RGB", (4, 3), "navy").save(raster, format="PNG")
            with page.expect_response(lambda response: "/media/upload/" in response.url and response.ok) as upload:
                page.get_by_label("بارگذاری تصویر", exact=True).set_input_files({
                    "name": "section-background.png", "mimeType": "image/png", "buffer": raster.getvalue(),
                })
            asset = MediaAsset.objects.get(pk=upload.value.json()["id"], store=self.store)
            expect(page.get_by_label("تصویر پس‌زمینه", exact=True)).to_have_value(str(asset.pk))
            page.evaluate("window.v4MediaSession = true")
            page.get_by_role("button", name="ذخیره در پیش‌نویس").click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            self.assertTrue(page.evaluate("window.v4MediaSession"))
            hero.refresh_from_db()
            self.assertEqual(hero.settings["background"]["media_asset_id"], asset.pk)
            page.locator("#hudEdit").click()
            link = page.get_by_role("link", name="مدیریت رسانه‌های بخش")
            expect(link).to_be_visible()
            with context.expect_page() as media_manager:
                link.click()
            expect(media_manager.value).to_have_url(re.compile(rf"/sections?/{hero.pk}/media/"))
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_inspector_saves_an_ordered_product_source_without_page_reload(self):
        from apps.storefront_builder.models import StorefrontSection

        draft = layout_service.get_existing_draft(self.store)
        section = StorefrontSection.objects.create(
            version=draft, section_key="product_section", order=50,
        )
        products = list(Product.objects.filter(store=self.store).order_by("pk")[:2])
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{section.pk}"]').click()
            page.locator("#hudEdit").click()
            page.get_by_label("روش انتخاب", exact=True).select_option("manual")
            query = page.get_by_label("جستجوی منبع", exact=True)
            result = page.get_by_label("نتایج جستجو", exact=True)
            add = page.get_by_role("button", name="ثبت انتخاب", exact=True)
            for product in products:
                query.fill(product.sku)
                expect(result.locator(f'option[value="{product.pk}"]')).to_have_count(1)
                result.select_option(str(product.pk))
                add.click()
            query.fill("no-matching-product-fixture")
            expect(add).to_be_disabled()
            expect(result).to_have_value("")
            expect(page.get_by_text("نتیجه‌ای پیدا نشد.", exact=True)).to_be_visible()
            page.get_by_role("button", name="انتقال به بالا", exact=True).last.click()
            page.evaluate("window.v4SourceSession = true")
            with page.expect_response(lambda response: response.request.method == "POST" and "/mutate/" in response.url) as reply:
                page.get_by_role("button", name="ذخیره در پیش‌نویس", exact=True).click()
            self.assertTrue(reply.value.ok, reply.value.text())
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"), timeout=15000)
            self.assertTrue(page.evaluate("window.v4SourceSession"))
            section.refresh_from_db()
            self.assertEqual(section.settings["product_ids"], [product.pk for product in reversed(products)])
            page.locator("#hudEdit").click()
            expect(page.get_by_label("روش انتخاب", exact=True)).to_have_value("manual")
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_commercial_inspector_edits_and_reorders_faq_rows(self):
        from apps.storefront_builder.models import StorefrontSection

        draft = layout_service.get_existing_draft(self.store)
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            page.locator('[data-rail="sections"]').click()
            content = page.locator("#leftPanelBody")
            with page.expect_navigation():
                content.get_by_role("button", name="سوالات متداول + درج", exact=True).click()
            faq = StorefrontSection.objects.filter(page__version=draft, section_key="faq").latest("pk")
            page.locator('[data-rail="layers"]').click()
            content.locator(f'[data-v4-layer="{faq.pk}"]').click()
            page.locator("#hudEdit").click()
            questions = page.get_by_role("group", name="سوالات", exact=True)
            for index in range(2):
                questions.get_by_role("button", name="افزودن ردیف").click()
                questions.get_by_label("سوال", exact=True).nth(index).fill(f"پرسش {index}")
                questions.get_by_label("پاسخ", exact=True).nth(index).fill(f"پاسخ {index}")
            questions.get_by_role("button", name="انتقال به بالا").nth(1).click()
            expect(questions.get_by_label("سوال", exact=True).first).to_have_value("پرسش 1")
            with page.expect_navigation():
                page.get_by_role("button", name="ذخیره در پیش‌نویس").click()
            faq.refresh_from_db()
            self.assertEqual(faq.settings["items"], [
                {"question": "پرسش 1", "answer": "پاسخ 1"}, {"question": "پرسش 0", "answer": "پاسخ 0"},
            ])
            canvas = page.frame_locator("#canvasRoot iframe").locator(f'[data-section-id="{faq.pk}"]')
            expect(canvas.get_by_text("پرسش 1", exact=True)).to_be_visible()
            with page.expect_navigation():
                page.locator("#btnUndo").click()
            faq.refresh_from_db()
            self.assertEqual(faq.settings["items"], [])
            with page.expect_navigation():
                page.locator("#btnRedo").click()
            expect(canvas.get_by_text("پرسش 1", exact=True)).to_be_visible()
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_workspace_uses_r4_section_and_composition_apis(self):
        from apps.storefront_builder.models import StorefrontSection

        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            self.assertEqual(page.locator("#artboardWrapper").count(), 1)
            self.assertEqual(page.locator('script[src*="r4_v4_adapter.js"]').count(), 1)
            self.assertEqual(page.evaluate("localStorage.length"), 0)
            draft = layout_service.get_or_create_draft(self.store)
            canvas_body = page.frame_locator("#canvasRoot iframe").locator("body")
            expect(canvas_body.get_by_text("ساخته شده توسط راستی سی", exact=True)).to_have_count(0)
            sections = StorefrontSection.objects.filter(page__version=draft, section_key="newest_products")
            before = sections.count()
            page.locator('[data-rail="sections"]').click()
            folder = os.environ.get("SFB_SCREENSHOT_DIR")
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(folder) / "direct-working-v4-sections.png"))
            with page.expect_navigation(timeout=15000), page.expect_response(
                lambda response: response.request.method == "POST" and "/mutate/" in response.url, timeout=10000
            ) as mutation:
                page.locator("#leftPanelBody").get_by_role("button", name="جدیدترین محصولات + درج").click()
            self.assertTrue(mutation.value.ok, mutation.value.status)
            self.assertEqual(mutation.value.request.post_data_json["mutation"]["section_key"], "newest_products")
            self.assertEqual(sections.count(), before + 1)
            for button_id, count in (("btnUndo", before), ("btnRedo", before + 1)):
                with page.expect_navigation(), page.expect_response(
                    lambda response: response.request.method == "POST" and "/history/" in response.url
                ) as reply:
                    page.locator(f"#{button_id}").click()
                self.assertTrue(reply.value.ok, reply.value.status)
                expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
                self.assertEqual(sections.count(), count)
            inserted = sections.order_by("order", "pk").last()

            def select_layer(ident):
                page.locator('[data-rail="layers"]').click()
                page.locator(f'#leftPanelBody [data-v4-layer="{ident}"]').click()

            select_layer(inserted.pk)
            page.locator("#hudEdit").click()
            page.get_by_label("تعداد محصولات", exact=True).fill("4")
            with page.expect_navigation():
                page.get_by_role("button", name="ذخیره در پیش‌نویس").click()
            inserted.refresh_from_db()
            self.assertEqual(inserted.settings["item_limit"], 4)
            before_order = inserted.order
            select_layer(inserted.pk)
            with page.expect_navigation():
                page.locator("#hudMoveUp").click()
            inserted.refresh_from_db()
            self.assertLessEqual(inserted.order, before_order)
            select_layer(inserted.pk)
            page.locator("#hudDelete").click()
            with page.expect_navigation():
                page.get_by_role("button", name="حذف از پیش‌نویس").click()
            self.assertFalse(sections.filter(pk=inserted.pk).exists())
            page.locator("#modeProBtn").click()
            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.locator("#leftPanelBody").get_by_role("button", name="کانتینر").click()
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            canvas = page.frame_locator("#canvasRoot iframe")
            canvas.locator(f'[data-composition-node="{region["root"]}"]').wait_for()
            self.assertEqual(page.evaluate("localStorage.length"), 0)
            from apps.storefront_builder.models import StorefrontLayout

            layout = StorefrontLayout.objects.get(store=self.store)
            previous_version = layout.published_version.version_number
            cell = region["nodes"][region["root"]]["children"][0]
            canvas.locator(f'[data-composition-node="{cell}"]').click()
            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.locator("#leftPanelBody").get_by_role("button", name="دکمه", exact=True).click()
            page.locator('[data-rail="layers"]').click()
            page.locator("#leftPanelBody").get_by_role("button", name="کانتینر", exact=True).click()
            page.locator("#hudLayout").click()
            with page.expect_navigation():
                page.get_by_role("button", name="قرار دادن پیش از هدر").click()
            def layer(label):
                page.locator('[data-rail="layers"]').click()
                page.locator("#leftPanelBody").get_by_role("button", name=label, exact=True).first.click()

            layer("کانتینر")
            page.locator("#hudLayout").click()
            page.get_by_role("button", name="3 ستون", exact=True).click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            for index in (1, 2):
                layer("کانتینر")
                page.locator("#hudLayout").click()
                page.get_by_label(f"درصد مسیر {index}", exact=True).fill("20")
                page.get_by_role("button", name="اعمال نسبت", exact=True).nth(index - 1).click()
                expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            self.assertEqual(
                [track["weight"] for track in region["nodes"][region["root"]]["layout"]["tracks"]],
                [2000, 2000, 6000],
            )
            last_cell = region["nodes"][region["root"]]["children"][-1]
            select_layer(last_cell)
            page.locator("#hudLayout").click()
            page.get_by_role("button", name="2 ردیف", exact=True).click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            nested = region["nodes"][region["nodes"][last_cell]["children"][0]]
            self.assertEqual(nested["layout"]["axis"], "block")
            self.assertEqual(len(nested["children"]), 2)
            layer("دکمه")
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="چیدمان و موقعیت").click()
            page.get_by_label("عرض", exact=True).select_option("fixed")
            page.get_by_label("عرض ثابت", exact=True).fill("100")
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.get_by_label("گردی گوشه", exact=True).fill("12")
            page.get_by_label("رنگ پس‌زمینه", exact=True).fill("#FACC15")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            text_node = next(node for node in region["nodes"].values() if node["type"] == "button")
            self.assertEqual(text_node["style"]["width"], {"mode": "fixed", "px": 100})
            self.assertEqual(text_node["style"]["radius_px"], 12)
            self.assertEqual(text_node["style"]["background"], "#FACC15")
            layer("دکمه")
            handle = page.locator('#selectionHud [data-handle="e"]')
            handle.scroll_into_view_if_needed()
            box = handle.bounding_box()
            self.assertIsNotNone(box)
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            self.assertEqual(page.evaluate("([x, y]) => document.elementFromPoint(x, y)?.dataset.handle", [x, y]), "e")
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + 12, y, steps=4)
            button_on_canvas = page.frame_locator("#canvasRoot iframe").locator(".sfb-composition-button.rs-selected")
            expect(button_on_canvas).to_have_css("width", "112px")
            page.mouse.move(x - 100, y, steps=4)
            expect(button_on_canvas).to_have_css("width", "24px")
            draft.refresh_from_db()
            saved_region = next(iter(draft.composition["regions"].values()))
            saved_button = next(node for node in saved_region["nodes"].values() if node["type"] == "button")
            self.assertEqual(saved_button["style"]["width"], {"mode": "fixed", "px": 100})
            page.mouse.move(x + 12, y, steps=4)
            page.mouse.up()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            text_node = next(node for node in region["nodes"].values() if node["type"] == "button")
            self.assertEqual(text_node["style"]["width"], {"mode": "fixed", "px": 112})
            layer("دکمه")
            height_handle = page.locator('#selectionHud [data-handle="s"]')
            height_handle.scroll_into_view_if_needed()
            height_handle.evaluate("""element => element.addEventListener('pointerdown', event => {
                element.dataset.testPointer = event.pointerId;
            }, {once: true})""")
            box = height_handle.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            original_height = button_on_canvas.evaluate("element => element.offsetHeight")
            original_css_height = button_on_canvas.evaluate("element => getComputedStyle(element).height")
            original_revision = draft.edit_revision
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x, y - 70, steps=4)
            expect(button_on_canvas).to_have_css("height", "20px")
            height_handle.evaluate("element => element.releasePointerCapture(Number(element.dataset.testPointer))")
            page.mouse.up()
            expect(button_on_canvas).to_have_css("height", original_css_height)
            draft.refresh_from_db()
            self.assertEqual(draft.edit_revision, original_revision)

            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x, y + 15, steps=4)
            expect(button_on_canvas).to_have_css("height", f"{original_height + 15}px")
            page.mouse.up()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            text_node = next(node for node in region["nodes"].values() if node["type"] == "button")
            self.assertEqual(text_node["style"]["height"], {"mode": "fixed", "px": original_height + 15})
            page.locator("#deviceSelect").select_option("390")
            layer("دکمه")
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="چیدمان و موقعیت").click()
            page.get_by_label("عرض", exact=True).select_option("fill")
            page.get_by_label("ارتفاع", exact=True).select_option("hug")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            self.assertEqual(page.locator("#deviceSelect").input_value(), "390")
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            text_node = next(node for node in region["nodes"].values() if node["type"] == "button")
            self.assertEqual(text_node["style"]["width"], {"mode": "fixed", "px": 112})
            self.assertEqual(text_node["overrides"]["mobile"]["style"]["width"], {"mode": "fill"})
            self.assertEqual(text_node["overrides"]["mobile"]["style"]["height"], {"mode": "hug"})
            page.locator("#btnStudioPreview").click()
            page.frame_locator("#previewFrame iframe").get_by_text("دکمه", exact=True).wait_for()
            self.assertEqual(page.locator("#previewFrame").evaluate("(el) => el.style.width"), "390px")
            if folder:
                page.screenshot(path=str(Path(folder) / "direct-working-v4-mobile-preview.png"))
            page.locator("#btnExitPreview").click()
            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار").click()
            layout.refresh_from_db()
            self.assertGreater(layout.published_version.version_number, previous_version)
            self.assertTrue(layout.published_version.composition["regions"])
            page.get_by_role("button", name="نسخه منتشرشده", exact=True).click()
            page.get_by_role("button", name=f"بازگردانی نسخه {previous_version}", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="جایگزینی پیش‌نویس با این نسخه").click()
            self.assertFalse(layout_service.get_or_create_draft(self.store).composition.get("regions"))
            layout.refresh_from_db()
            self.assertTrue(layout.published_version.composition["regions"])
            published = page.get_by_role("button", name="نسخه منتشرشده", exact=True)
            published.click()
            page.get_by_role("button", name="پیش‌نمایش نسخه منتشرشده", exact=True).click()
            expect(page.frame_locator("#previewFrame iframe").get_by_text("دکمه", exact=True)).to_be_visible()
            page.locator("#btnExitPreview").click()
            expect(published).to_be_focused()
            page.locator("#btnStudioPreview").click()
            page.wait_for_function("""() => {
                const doc = document.querySelector('#previewFrame iframe').contentDocument;
                return doc?.readyState === 'complete' && new URL(doc.URL).searchParams.has('page')
                    && !new URL(doc.URL).searchParams.has('version');
            }""")
            expect(page.frame_locator("#previewFrame iframe").get_by_text("دکمه", exact=True)).to_have_count(0)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_a01_complete_announcement(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            # Enter Professional mode via the real workspace toggle to access the Container element library.
            page.locator("#modeProBtn").click()
            expect(page.locator("#modeProBtn")).to_have_attribute("aria-pressed", "true")
            draft = layout_service.get_or_create_draft(self.store)
            frame = page.frame_locator("#canvasRoot iframe")
            folder = os.environ.get("SFB_SCREENSHOT_DIR")

            def state():
                draft.refresh_from_db()
                return next(iter(draft.composition["regions"].values()))

            def layer(identity):
                page.locator('[data-rail="layers"]').click()
                target_layer = page.locator(f'[data-v4-layer="{identity}"]')
                if not target_layer.count() and page.locator("#v4LayersExpandAll").count():
                    page.locator("#v4LayersExpandAll").click()
                target_layer.click()

            def card(name):
                page.locator("#zoomVal").click()
                page.locator("#btnZoomOut").click()
                page.locator("#btnZoomOut").click()
                page.locator('[data-rail="elements"]').click()
                return page.locator("#leftPanelBody").get_by_role("button", name=name, exact=True)

            def center(locator):
                locator.scroll_into_view_if_needed()
                box = locator.bounding_box()
                return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

            def drop(source, destination, hint):
                x, y = center(source)
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + 12, y, steps=4)
                target = center(destination)
                page.mouse.move(*target, steps=12)
                page.mouse.move(target[0] + 1, target[1])
                try:
                    indicator = destination.and_(frame.locator(hint))
                    if hint == ".rs-drop-inside":
                        indicator = indicator.or_(destination.locator(".rs-drop-before, .rs-drop-after"))
                    indicator.first.wait_for(timeout=5000)
                    if folder and source.get_attribute("data-element-type") == "icon":
                        page.screenshot(path=str(Path(folder) / "a01-icon-drop-target.png"))
                except BrowserTimeoutError:
                    if folder:
                        page.screenshot(path=str(Path(folder) / "a01-blocked-drop.png"))
                    raise
                with page.expect_navigation():
                    page.mouse.up()

            def edit(identity, *, layout=(), appearance=(), content=()):
                layer(identity)
                page.locator("#hudEdit").click()
                for state_name, tab, edits in (
                    ("layout", "چیدمان و موقعیت", layout),
                    ("appearance", "ظاهر و تایپوگرافی", appearance),
                    ("content", "محتوا و لینک", content),
                ):
                    if not edits:
                        continue
                    tab_control = page.get_by_role("tab", name=tab)
                    tab_control.click()
                    expect(tab_control).to_have_attribute("aria-selected", "true")
                    expect(tab_control).to_have_class(re.compile(r"\bactive\b"))
                    for name, value in edits:
                        control = page.get_by_label(name, exact=True)
                        if control.evaluate("(el) => el.tagName") == "SELECT":
                            control.select_option(value)
                        else:
                            control.fill(value)
                    if folder:
                        page.screenshot(path=Path(folder) / f"inspector-{state_name}-working.png", animations="disabled")
                navigation_start = page.evaluate("performance.timeOrigin")
                zoom = page.locator("#zoomVal").inner_text()
                device = page.locator("#deviceSelect").input_value()
                page.locator("#doneElementEditor").click()
                expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
                expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
                expect(frame.locator(f'[data-composition-node="{identity}"]')).to_have_class(re.compile(r"\brs-selected\b"))
                self.assertEqual(page.evaluate("performance.timeOrigin"), navigation_start)
                self.assertEqual(page.locator("#zoomVal").inner_text(), zoom)
                self.assertEqual(page.locator("#deviceSelect").input_value(), device)
                expect(page.locator('.rail [data-rail="layers"]')).to_have_class(re.compile(r"\bactive\b"))

            def insert(cell, label, kind):
                before = set(state()["nodes"])
                drop(card(label), frame.locator(f'[data-composition-node="{cell}"]'), ".rs-drop-inside")
                nodes = state()["nodes"]
                added = set(nodes) - before
                return next(node_id for node_id in added if node_id in nodes[cell]["children"] and nodes[node_id]["type"] == kind)

            drop(card("کانتینر"), frame.locator("[data-v4-before-header]"), ".rs-drop-before")
            root = state()["root"]
            canvas_requests = []
            canvas_pattern = re.compile(r"[?&]v4_canvas=1(?:&|$)")
            def capture_canvas(route):
                canvas_requests.append(route)

            page.route(canvas_pattern, capture_canvas)
            try:
                # The Layers tree is usable even while the iframe request is pending.
                with page.expect_request(canvas_pattern):
                    page.reload(wait_until="domcontentloaded")
                layer(root)
                self.assertTrue(canvas_requests)
                while canvas_requests:
                    request = canvas_requests.pop(0)
                    try:
                        request.continue_()
                    except Exception as exc:
                        if "Invalid InterceptionId" not in str(exc):
                            raise
                expect(frame.locator(f'[data-composition-node="{root}"]')).to_have_class(
                    re.compile(r"\brs-selected\b")
                )
            finally:
                for request in canvas_requests:
                    request.abort()
                page.unroute(canvas_pattern, capture_canvas)
            page.locator("#hudLayout").click()
            expect(page.locator("#modalBody .v4-layout-options button > svg")).to_have_count(6)
            if folder:
                page.screenshot(path=str(Path(folder) / "workspace-layout-working.png"))
            page.get_by_role("button", name="3 ستون", exact=True).click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            cells = state()["nodes"][root]["children"]
            root_element = frame.locator(f'[data-composition-node="{root}"]')
            for index in (0, 1):
                cell = frame.locator(f'[data-composition-node="{cells[index]}"]')
                handle = cell.locator(":scope > [data-v4-track-handle]")
                x, y = center(handle)
                rendered = root_element.bounding_box()["width"]
                weight = state()["nodes"][root]["layout"]["tracks"][index]["weight"]
                before_width = cell.bounding_box()["width"]
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + (weight - 2000) * rendered / 10000, y, steps=6)
                self.assertLess(cell.bounding_box()["width"], before_width)
                self.assertEqual(state()["nodes"][root]["layout"]["tracks"][index]["weight"], weight)
                page.mouse.up()
                expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            self.assertEqual([track["weight"] for track in state()["nodes"][root]["layout"]["tracks"]], [2000, 2000, 6000])

            icon = insert(cells[0], "آیکون", "icon")
            text_node = insert(cells[2], "متن", "text")
            nested = insert(cells[1], "کانتینر", "container")
            nested_cell = state()["nodes"][nested]["children"][0]
            buy = insert(nested_cell, "دکمه", "button")
            info = insert(nested_cell, "دکمه", "button")
            edit(icon, content=(("شناسه آیکون", "RS-0169"),))
            announcement = "ارسال رایگان برای سفارش‌های امروز"
            edit(text_node, appearance=(("رنگ متن", "#FFFFFF"), ("وزن متن", "700")),
                 content=(("متن", announcement),))
            for identity, title in ((buy, "خرید"), (info, "اطلاعات ارسال")):
                edit(identity, layout=(("عرض", "hug"),), appearance=(
                    ("رنگ پس‌زمینه", "#FACC15"), ("گردی گوشه", "12"), ("فاصله داخلی", "6"),
                ), content=(("متن", title),))
            edit(root, layout=(("عرض", "fill"),), appearance=(("رنگ پس‌زمینه", "#AEBFB7"), ("فاصله داخلی", "8")))

            if folder:
                page.screenshot(path=str(Path(folder) / "continuous-edit-selection.png"))

            def snapshot(device, name):
                page.locator("#deviceSelect").select_option(device)
                page.locator("#btnStudioPreview").click()
                preview = page.frame_locator("#previewFrame iframe")
                preview.get_by_text(announcement, exact=True).wait_for()
                preview.get_by_text("خرید", exact=True).first.wait_for()
                preview.get_by_text("اطلاعات ارسال", exact=True).wait_for()
                if folder:
                    Path(folder).mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(Path(folder) / name))
                page.locator("#btnExitPreview").click()

            snapshot("1440", "a01-announcement-desktop.png")
            page.locator("#deviceSelect").select_option("768")
            edit(root, appearance=(("فاصله داخلی", "10"),))
            snapshot("768", "a01-announcement-tablet.png")
            page.locator("#deviceSelect").select_option("390")
            edit(root, layout=(("جهت چیدمان", "block"),), appearance=(("فاصله داخلی", "6"),))
            root_state = state()["nodes"][root]
            self.assertEqual(root_state["layout"]["axis"], "inline")
            self.assertEqual(root_state["overrides"]["tablet"]["style"]["padding_px"], 10)
            self.assertEqual(root_state["overrides"]["mobile"]["layout"]["axis"], "block")
            snapshot("390", "a01-announcement-mobile.png")
            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار").click()
            layout = draft.layout
            layout.refresh_from_db()
            self.assertTrue(layout.published_version.composition["regions"])
            public = context.new_page()
            public.goto(self.public_base + "/")
            public.locator(".sfb-composition").get_by_text(announcement, exact=True).wait_for()
            self.assertEqual(public.locator(".sfb-composition").get_by_role("link", name="اطلاعات ارسال").get_attribute("href"), "/")
            if folder:
                public.screenshot(path=str(Path(folder) / "a01-announcement-published.png"))

            published = layout.published_version
            public.close()
            draft = layout_service.get_or_create_draft(self.store)
            page.locator("#deviceSelect").select_option("1440")
            edit(text_node, content=(("متن", "پیش‌نویس موقت"),))
            self.assertEqual(state()["nodes"][text_node]["props"]["text"], "پیش‌نویس موقت")
            page.get_by_role("button", name="نسخه منتشرشده", exact=True).click()
            page.get_by_role("button", name=f"بازگردانی نسخه {published.version_number}", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="جایگزینی پیش‌نویس با این نسخه").click()
            restored = layout_service.get_or_create_draft(self.store)
            self.assertEqual(restored.composition, published.composition)
            frame.get_by_text(announcement, exact=True).wait_for()
            page.reload()
            frame.get_by_text(announcement, exact=True).wait_for()
            snapshot("390", "a01-announcement-restored.png")
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_quick_clear_shared_regions_creates_editable_header_and_footer(self):
        draft = layout_service.get_existing_draft(self.store)
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            page.locator('.rail [data-rail="pages"]').click()
            for region_name, action_id in (("shared_header", "btnQuickClearHeader"), ("shared_footer", "btnQuickClearFooter")):
                with self.subTest(region=region_name):
                    page.locator(f"#{action_id}").click()
                    with page.expect_navigation():
                        page.get_by_role("button", name="تأیید تخلیه", exact=True).click()
                    draft.refresh_from_db()
                    region = next(item for item in draft.composition["regions"].values() if item["placement"] == region_name)
                    root = region["root"]
                    target = page.frame_locator("#canvasRoot iframe").locator(f'[data-composition-node="{root}"]')
                    expect(target).to_have_class(re.compile(r"\brs-selected\b"))
                    with page.expect_navigation():
                        page.locator("#btnUndo").click()
                    draft.refresh_from_db()
                    self.assertFalse(any(item["placement"] == region_name for item in draft.composition.get("regions", {}).values()))
                    with page.expect_navigation():
                        page.locator("#btnRedo").click()
                    expect(target).to_be_attached()
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_free_shared_regions(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            canvas = page.frame_locator("#canvasRoot iframe")
            folder = os.environ.get("SFB_SCREENSHOT_DIR")

            def region(placement):
                draft.refresh_from_db()
                return next(group for group in draft.composition["regions"].values() if group["placement"] == placement)

            def layer(identity):
                page.locator('[data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{identity}"]').click()

            def card(name):
                page.locator('[data-rail="elements"]').click()
                return page.locator("#leftPanelBody").get_by_role("button", name=name, exact=True)

            def root_for(placement, title, columns):
                close = page.locator("#hudClose")
                if close.is_visible():
                    close.click()
                with page.expect_navigation():
                    card("کانتینر").click()
                root = region("unplaced")["root"]
                layer(root)
                page.locator("#hudLayout").click()
                with page.expect_navigation():
                    page.get_by_role("button", name=title, exact=True).click()
                if columns:
                    layer(root)
                    page.locator("#hudLayout").click()
                    with page.expect_navigation():
                        page.get_by_role("button", name=f"{columns} ستون", exact=True).click()
                return region(placement)["nodes"][root]["children"]

            def insert(cell, label):
                layer(cell)
                with page.expect_navigation():
                    card(label).click()
                draft.refresh_from_db()
                return next(group["nodes"][cell]["children"][-1] for group in draft.composition["regions"].values()
                            if cell in group["nodes"])

            def edit(identity, values):
                layer(identity)
                page.locator("#hudEdit").click()
                page.get_by_role("tab", name="محتوا و لینک").click()
                for label, value in values:
                    page.get_by_label(label, exact=True).fill(value)
                page.locator("#doneElementEditor").click()
                expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
                expect(canvas.locator(f'[data-composition-node="{identity}"]')).to_have_class(re.compile(r"\brs-selected\b"))

            footer = root_for("shared_footer", "قرار دادن در پاورقی مشترک", 3)
            left = insert(footer[2], "پیوند اجتماعی")
            edit(left, (("متن", "Instagram"), ("نشانی پیوند", "https://www.instagram.com/")))
            center = insert(footer[1], "عنوان")
            edit(center, (("متن", "اطلاعات فروشگاه"),))
            insert(footer[1], "ناوبری فروشگاه")
            right = insert(footer[0], "پیوند اجتماعی")
            edit(right, (("متن", "WhatsApp"), ("نشانی پیوند", "https://www.whatsapp.com/")))
            for variant, columns, positions in (
                (1, 3, (0, 0, 1, 2, 2)),
                (2, 2, (1, 0, 0, 1, 0)),
                (3, 0, (0, 0, 0, 0, 0)),
            ):
                if variant > 1:
                    layer(region("shared_header")["root"])
                    page.locator("#hudDelete").click()
                    with page.expect_navigation():
                        page.get_by_role("button", name="حذف از پیش‌نویس").click()
                header = root_for("shared_header", "قرار دادن در سربرگ مشترک", columns)
                for label, position in zip(("نشان فروشگاه", "ناوبری فروشگاه", "جستجو", "حساب مشتری", "سبد خرید"), positions):
                    insert(header[position], label)
                page.locator("#btnStudioPreview").click()
                preview = page.frame_locator("#previewFrame iframe")
                preview.locator("header .sfb-composition").get_by_role("search").wait_for()
                if folder:
                    page.screenshot(path=str(Path(folder) / f"free-header-{variant}.png"))
                footer_preview = preview.locator("footer .sfb-composition")
                insta = footer_preview.get_by_text("Instagram", exact=True)
                whats = footer_preview.get_by_text("WhatsApp", exact=True)
                insta.scroll_into_view_if_needed()
                self.assertLess(insta.bounding_box()["x"], whats.bounding_box()["x"])
                if folder and variant == 1:
                    page.screenshot(path=str(Path(folder) / "free-footer.png"))
                page.locator("#btnExitPreview").click()

            for placement, title in (
                ("home_start", "قرار دادن در ابتدای صفحهٔ اصلی"),
                ("home_end", "قرار دادن در انتهای صفحهٔ اصلی"),
            ):
                cell = root_for(placement, title, 0)[0]
                edit(insert(cell, "متن"), (("متن", placement),))

            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار").click()
            public = context.new_page()
            public.goto(self.public_base + "/")
            header = public.locator("header .sfb-composition")
            expect(header.get_by_role("search")).to_be_visible()
            expect(header.get_by_role("link", name="سبد خرید")).to_be_visible()
            expect(header.get_by_role("button", name="ورود | ثبت‌نام")).to_be_visible()
            expect(public.locator("footer").get_by_role("link", name="Instagram")).to_have_attribute(
                "href", "https://www.instagram.com/"
            )
            expect(public.get_by_text("home_start", exact=True)).to_be_visible()
            expect(public.get_by_text("home_end", exact=True)).to_be_visible()
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_existing_header_and_footer_variants(self):
        context, page = self._page(1366, "/admin-portal/storefront-builder/r4/v4/", authed=True, height=768)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            folder = os.environ.get("SFB_SCREENSHOT_DIR")
            for label, key, surface in (
                ("سربرگ", "marketplace_search_first", "header"),
                ("سربرگ", "premium_three_column", "header"),
                ("سربرگ", "boutique_centered", "header"),
                ("پاورقی", "premium_columns", "footer"),
            ):
                page.locator('[data-rail="design_system"]').click()
                control = page.get_by_label(label, exact=True)
                if control.input_value() != key:
                    with page.expect_navigation():
                        control.select_option(key)
                draft.refresh_from_db()
                config = draft.effective_header_config() if surface == "header" else draft.effective_footer_config()
                self.assertEqual(config[f"{surface}_variant"], key)
                page.locator("#btnStudioPreview").click()
                preview = page.frame_locator("#previewFrame iframe")
                content = preview.locator("header.gh" if surface == "header" else "footer").first
                content.wait_for()
                content.scroll_into_view_if_needed()
                if folder:
                    Path(folder).mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(Path(folder) / f"existing-{surface}-{key}.png"))
                page.locator("#btnExitPreview").click()
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_native_pointer_drag_and_layer_selection(self):
        self._exercise_direct_v4_drag(experimental=False)

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_preserves_and_selects_experimental_regions(self):
        self._exercise_direct_v4_drag(experimental=True)

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_pointer_section_library_and_unified_toolbar(self):
        from apps.storefront_builder.models import StorefrontSection

        context, page = self._page(1366, "/admin-portal/storefront-builder/r4/v4/", authed=True, height=768)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            canvas = page.frame_locator("#canvasRoot iframe")

            def drag(source, target, *, capture=None):
                target.scroll_into_view_if_needed()
                source.scroll_into_view_if_needed()
                a, b = source.bounding_box(), target.bounding_box()
                self.assertIsNotNone(a)
                self.assertIsNotNone(b)
                page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
                page.mouse.down()
                x = b["x"] + b["width"] / 2
                y = max(180, min(680, b["y"] + min(b["height"] / 2, 45)))
                page.mouse.move(x, y, steps=14)
                if capture and os.environ.get("SFB_SCREENSHOT_DIR"):
                    page.screenshot(path=str(Path(os.environ["SFB_SCREENSHOT_DIR"]) / capture))
                hit = target.evaluate("""(el, [x, y]) => {
                    const frame = window.frameElement;
                    const rect = frame.getBoundingClientRect();
                    const hit = document.elementFromPoint((x - rect.x) * frame.offsetWidth / rect.width,
                        (y - rect.y) * frame.offsetHeight / rect.height);
                    return [el.dataset.cellId, hit?.closest('[data-cell-id]')?.dataset.cellId];
                }""", [x, y])
                self.assertEqual(hit[0], hit[1])
                with page.expect_navigation(timeout=10000), page.expect_response(
                    lambda response: response.request.method == "POST" and "/mutate/" in response.url, timeout=8000
                ) as mutation:
                    page.mouse.up()
                    if not mutation.value.ok:
                        self.fail(mutation.value.text())

            selectors = canvas.locator(".rcontainer-cell[data-cell-id]")
            first, second = [int(selectors.nth(i).get_attribute("data-cell-id")) for i in range(2)]
            for label, key, cell_id in (
                ("جدیدترین محصولات", "newest_products", first),
                ("اسلایدر تصویر", "image_slider", second),
                ("گرید دسته‌بندی", "category_grid", first),
                ("کارت‌های کالکشن", "collection_tiles", second),
                ("بنر تکی", "single_banner", first),
            ):
                existing = set(StorefrontSection.objects.filter(page__version=draft, section_key=key).values_list("pk", flat=True))
                draft.refresh_from_db()
                revision = draft.edit_revision
                page.locator("#btnZoomOut").click()
                page.locator("#btnZoomOut").click()
                page.locator('[data-rail="sections"]').click()
                card = page.locator("#leftPanelBody").get_by_role("button", name=label + " + درج", exact=True)
                target = canvas.locator(f'.rcontainer-cell[data-cell-id="{cell_id}"]')
                drag(card, target, capture=f"v4-drag-{key}.png")
                draft.refresh_from_db()
                self.assertEqual(draft.edit_revision, revision + 1)
                inserted = StorefrontSection.objects.filter(page__version=draft, section_key=key).exclude(pk__in=existing).get()
                item = canvas.locator(f'[data-section-id="{inserted.pk}"]')
                item.wait_for(state="attached")
                self.assertEqual(item.get_attribute("data-cell-id"), str(cell_id))
                if key == "newest_products":
                    product_id = inserted.pk
            item = canvas.locator(f'[data-section-id="{product_id}"]')
            item.locator('[data-v4-section-drag]').click()
            page.locator("#hudEdit").wait_for()
            self.assertEqual(page.locator(".hud-toolbar:visible").count(), 1)
            self.assertEqual(canvas.locator(".sfb-rsec-toolbar:visible, .sfb-rcontainer-toolbar:visible").count(), 0)
            if os.environ.get("SFB_SCREENSHOT_DIR"):
                page.screenshot(path=str(Path(os.environ["SFB_SCREENSHOT_DIR"]) / "v4-single-section-toolbar.png"))
            page.locator("#hudClose").click()
            draft.refresh_from_db()
            revision = draft.edit_revision
            drag(item.locator('[data-v4-section-drag]'), canvas.locator(f'.rcontainer-cell[data-cell-id="{second}"]'))
            draft.refresh_from_db()
            self.assertEqual(draft.edit_revision, revision + 1)
            self.assertEqual(item.get_attribute("data-cell-id"), str(second))
            page.reload()
            self.assertEqual(item.get_attribute("data-cell-id"), str(second))
        finally:
            context.close()

    def _exercise_direct_v4_drag(self, *, experimental):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            canvas = page.frame_locator("#canvasRoot iframe")

            def document():
                draft.refresh_from_db()
                return draft.composition.get("regions", {})

            def center(locator):
                locator.scroll_into_view_if_needed()
                box = locator.bounding_box()
                self.assertIsNotNone(box)
                return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

            def begin(source):
                x, y = center(source)
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + 12, y + 3, steps=4)

            def over(target):
                point = center(target)
                page.mouse.move(*point, steps=8)
                page.mouse.move(point[0] + 1, point[1])
                return point

            def library_button(label):
                page.locator('[data-rail="elements"]').click()
                return page.locator("#leftPanelBody").get_by_role("button", name=label, exact=True)

            if experimental:
                for _ in range(2):
                    with page.expect_navigation():
                        library_button("کانتینر").click()
                labels = canvas.locator(".sfb-composition-unplaced")
                self.assertEqual(labels.count(), 2)
                labels.first.click()
                page.locator("#hudLayout").wait_for()
                self.assertEqual(canvas.locator(".rs-selected").count(), 1)
            previous = document()
            source = library_button("کانتینر")
            begin(source)
            marker = canvas.locator("[data-v4-before-header]")
            marker.wait_for()
            over(marker)
            marker.and_(canvas.locator(".rs-drop-before")).wait_for()
            folder = os.environ.get("SFB_SCREENSHOT_DIR")
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)
                name = "experimental" if experimental else "clean"
                page.screenshot(path=str(Path(folder) / f"v4-native-drag-{name}.png"))
            with page.expect_navigation():
                page.mouse.up()
            current = document()
            added = set(current) - set(previous)
            self.assertEqual(len(added), 1)
            self.assertEqual({key: current[key] for key in previous}, previous)
            region_id = added.pop()
            region = current[region_id]
            self.assertEqual(region["placement"], "before_header")
            root = region["root"]
            first = region["nodes"][root]["children"][0]
            root_element = canvas.locator(f'[data-composition-node="{root}"]')
            root_element.locator(":scope > [data-v4-container-select]").click()
            page.locator('#selectionHud [data-handle="se"]').wait_for()
            self.assertEqual(canvas.locator(".rs-selected").get_attribute("data-composition-node"), root)
            page.locator('[data-rail="layers"]').click()
            self.assertEqual(page.locator(f'[data-v4-layer="{root}"]').locator("..").get_attribute("aria-selected"), "true")
            page.locator("#hudLayout").click()
            page.get_by_role("button", name="3 ستون", exact=True).click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            region = document()[region_id]
            cells = region["nodes"][root]["children"]
            self.assertEqual(cells[0], first)
            self.assertEqual(len(cells), 3)
            for index in (0, 1):
                cell = cells[index]
                handle = canvas.locator(f'[data-composition-node="{cell}"] > [data-v4-track-handle]')
                x, y = center(handle)
                rendered = root_element.bounding_box()["width"]
                weight = document()[region_id]["nodes"][root]["layout"]["tracks"][index]["weight"]
                delta = (weight - 2000) * rendered / 10000
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + delta, y, steps=6)
                page.mouse.up()
                expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            weights = [track["weight"] for track in document()[region_id]["nodes"][root]["layout"]["tracks"]]
            self.assertEqual(weights, [2000, 2000, 6000])
            first_cell = canvas.locator(f'[data-composition-node="{cells[0]}"]')
            revision = draft.edit_revision
            begin(library_button("کانتینر"))
            over(first_cell)
            with page.expect_navigation():
                page.mouse.up()
            nested = document()[region_id]["nodes"][cells[0]]["children"][0]
            self.assertEqual(draft.edit_revision, revision + 1)
            nested_cell = document()[region_id]["nodes"][nested]["children"][0]
            for label, kind in (("متن", "text"), ("آیکون", "icon"), ("پیوند", "link"), ("دکمه", "button")):
                nodes_before = document()[region_id]["nodes"]
                revision = draft.edit_revision
                begin(library_button(label))
                target_node = canvas.locator(f'[data-composition-node="{nested_cell}"]')
                over(target_node)
                with page.expect_navigation():
                    page.mouse.up()
                nodes = document()[region_id]["nodes"]
                new_ids = set(nodes) - set(nodes_before)
                self.assertEqual(len(new_ids), 1)
                new_id = new_ids.pop()
                self.assertIn(new_id, nodes[nested_cell]["children"])
                self.assertEqual(nodes[new_id]["type"], kind)
                self.assertEqual(draft.edit_revision, revision + 1)
            target = canvas.locator(f'[data-composition-node="{cells[1]}"]')
            begin(library_button("دکمه"))
            over(target)
            with page.expect_navigation():
                page.mouse.up()
            button_id = document()[region_id]["nodes"][cells[1]]["children"][0]
            button_node = canvas.locator(f'[data-composition-node="{button_id}"]')
            begin(button_node)
            over(canvas.locator(f'[data-composition-node="{cells[2]}"]'))
            with page.expect_navigation():
                page.mouse.up()
            self.assertEqual(document()[region_id]["nodes"][cells[2]]["children"], [button_id])
            before_cancel = document()
            revision = draft.edit_revision
            begin(library_button("متن"))
            page.keyboard.press("Escape")
            page.mouse.move(8, 8)
            page.mouse.up()
            self.assertEqual(document(), before_cancel)
            self.assertEqual(draft.edit_revision, revision)
            with page.expect_navigation():
                page.locator("#btnUndo").click()
            self.assertEqual(document()[region_id]["nodes"][cells[1]]["children"], [button_id])
            with page.expect_navigation():
                page.locator("#btnRedo").click()
            self.assertEqual(document(), before_cancel)
            canvas.locator(f'[data-composition-node="{button_id}"]').wait_for()
            page.reload()
            self.assertEqual(document(), before_cancel)
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{button_id}"]').click()
            self.assertEqual(canvas.locator(".rs-selected").get_attribute("data-composition-node"), button_id)
            layer = page.locator(f'[data-v4-layer="{root}"]').locator("..")
            layer.get_by_role("button", name="بستن زیرلایه‌ها").click()
            self.assertEqual(page.locator(f'[data-v4-layer="{button_id}"]').count(), 0)
            layer.get_by_role("button", name="باز کردن زیرلایه‌ها").click()
            self.assertEqual(page.locator(f'[data-v4-layer="{button_id}"]').locator("..").get_attribute("aria-selected"), "true")
            if folder:
                page.screenshot(path=str(Path(folder) / f"v4-native-layers-{name}.png"))
            if experimental:
                scratch_id = next(iter(previous))
                scratch_root = previous[scratch_id]["root"]
                canvas.locator(f'[data-composition-region="{scratch_id}"] .sfb-composition-unplaced').click()
                self.assertEqual(canvas.locator(".rs-selected").get_attribute("data-composition-node"), scratch_root)
                page.locator("#hudDelete").click()
                with page.expect_navigation():
                    page.get_by_role("button", name="حذف از پیش‌نویس").click()
                self.assertEqual(document(), {key: value for key, value in before_cancel.items() if key != scratch_id})
                with page.expect_navigation():
                    page.locator("#btnUndo").click()
                self.assertEqual(document(), before_cancel)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_element_library_reference_geometry(self):
        from io import BytesIO

        from PIL import Image, ImageChops

        reference = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve()
        context, working = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            prototype = context.new_page()
            prototype.goto(reference.as_uri())
            folder = os.environ.get("SFB_SCREENSHOT_DIR")
            shots = []
            for name, page in (("reference", prototype), ("working", working)):
                page.locator('[data-rail="elements"]').click()
                expect(page.locator("#leftPanelBody .lib-card")).to_have_count(29)
                page.mouse.move(0, 0)
                page.evaluate("document.fonts.ready")
                path = Path(folder) / f"elements-{name}.png" if folder else None
                shots.append(page.locator("#leftPanel").screenshot(path=path, animations="disabled"))
                if folder:
                    page.screenshot(path=Path(folder) / f"workspace-elements-{name}.png", animations="disabled")
            with Image.open(BytesIO(shots[0])) as expected, Image.open(BytesIO(shots[1])) as actual:
                self.assertEqual(expected.size, actual.size)
                diff = ImageChops.difference(expected.convert("RGB"), actual.convert("RGB"))
                if folder:
                    diff.save(Path(folder) / "elements-diff.png")
                # Keep the exact diff as evidence. Chromium can round a few
                # antialiased card-border pixels differently across origins.
                self.assertLessEqual(max(high for _, high in diff.getextrema()), 2)
                channels = diff.split()
                changed = expected.width * expected.height - ImageChops.lighter(
                    ImageChops.lighter(channels[0], channels[1]), channels[2]
                ).histogram()[0]
                self.assertLessEqual(changed, 64)
            cards = "#leftPanelBody [data-element-type]"
            reference_types = prototype.locator(cards).evaluate_all("cards => cards.map(card => card.dataset.elementType)")
            working_types = working.locator(cards).evaluate_all("cards => cards.map(card => card.dataset.elementType)")
            self.assertEqual(len(set(reference_types)), 29)
            self.assertEqual(working_types, reference_types)
            expect(working.locator(f'{cards}[aria-disabled="true"]')).to_have_count(0)
            expect(working.locator(f'{cards}[tabindex="0"]')).to_have_count(29)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_v4_every_reference_element_can_be_inserted_and_reopened(self):
        from tempfile import TemporaryDirectory

        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.content.models import MediaAsset

        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))
        asset = MediaAsset.objects.create(
            store=self.store,
            image=SimpleUploadedFile(
                "element.png", Path("tools/rasti_preview/fixtures/heritage-hero.png").read_bytes(), "image/png",
            ),
        )
        draft = layout_service.get_or_create_draft(self.store)
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        reference = context.new_page()
        canvas = page.frame_locator("#canvasRoot iframe")

        def region():
            draft.refresh_from_db()
            return next(iter(draft.composition["regions"].values()))

        def select_root(root):
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{root}"]').click()
            expect(canvas.locator(f'[data-composition-node="{root}"]')).to_have_class(re.compile(r"\brs-selected\b"))

        try:
            reference.goto(Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve().as_uri())
            reference.locator('[data-rail="elements"]').click()
            cards = "#leftPanelBody [data-element-type]"
            kinds = reference.locator(cards).evaluate_all("cards => cards.map(card => card.dataset.elementType)")
            self.assertEqual(len(set(kinds)), 29)

            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.locator(f'{cards}[data-element-type="container"]').click()
            root = region()["root"]
            select_root(root)
            page.locator("#hudLayout").click()
            with page.expect_navigation():
                page.get_by_role("button", name="قرار دادن پیش از هدر").click()
            cell = region()["nodes"][root]["children"][0]
            inserted = []
            for kind in (kind for kind in kinds if kind != "container"):
                with self.subTest(kind=kind):
                    select_root(root)
                    page.locator('[data-rail="elements"]').click()
                    control = page.locator(f'{cards}[data-element-type="{kind}"]')
                    if kind == "image":
                        control.click()
                        page.get_by_label("تصویر موجود فروشگاه", exact=True).select_option(str(asset.pk))
                        control = page.get_by_role("button", name="درج تصویر انتخاب‌شده", exact=True)
                    with page.expect_navigation(), page.expect_response(
                        lambda response: response.request.method == "POST" and "/mutate/" in response.url,
                    ) as mutation:
                        control.click()
                    self.assertTrue(mutation.value.ok, mutation.value.status)
                    nodes = region()["nodes"]
                    identity = nodes[cell]["children"][-1]
                    self.assertEqual(nodes[identity].get("structure", nodes[identity]["type"]), kind)
                    if kind == "image":
                        self.assertEqual(nodes[identity]["props"]["asset_id"], asset.pk)
                    inserted.append(identity)
            reopened = context.new_page()
            response = reopened.goto(page.url, wait_until="domcontentloaded")
            self.assertTrue(response.ok, response.status)
            reopened_canvas = reopened.frame_locator("#canvasRoot iframe")
            expect(reopened_canvas.locator(f'[data-composition-node="{root}"]')).to_have_count(1)
            nodes = region()["nodes"]
            self.assertEqual(nodes[cell]["children"], inserted)
            self.assertEqual(len(inserted), 28)
            reopened.locator('[data-rail="layers"]').click()
            product_kinds = {
                "product_image", "product_title", "product_price", "product_old_price", "product_discount",
                "product_stock", "product_variants", "add_to_cart", "wishlist",
            }
            content_controls = {
                "text": "متن", "heading": "سطح عنوان", "button": "نشانی پیوند", "image": "تصویر موجود فروشگاه",
                "icon": "عنوان دسترس‌پذیر آیکون", "logo": "متن", "link": "نشانی پیوند", "menu_item": "آیکون همراه لینک",
                "social_link": "آیکون همراه لینک", "search": "متن راهنمای جستجو", "cart": "عنوان نمایشی",
                "account": "عنوان نمایشی", "product_image": "نحوه نمایش تصویر", "add_to_cart": "متن",
            }
            sample = Product.objects.get(store=self.store, slug="parity-0")
            bound_nodes = []
            icon_id = None
            cart_id = None
            text_id = None
            multiline = "متن آزمایشی\nسطر دوم"
            for kind, identity in [("container", root), *zip((k for k in kinds if k != "container"), inserted)]:
                with self.subTest(inspector=kind):
                    reopened.locator(f'[data-v4-layer="{identity}"]').click()
                    expect(reopened_canvas.locator(f'[data-composition-node="{identity}"]')).to_have_class(re.compile(r"\brs-selected\b"))
                    reopened.locator("#hudEdit").click()
                    expect(reopened.locator("#elementEditor")).to_be_visible()
                    if kind in content_controls:
                        reopened.get_by_role("tab", name="محتوا و لینک", exact=True).click()
                        expect(reopened.get_by_label(content_controls[kind], exact=True)).to_be_visible()
                    reopened.get_by_role("tab", name="عمومی", exact=True).click()
                    expect(reopened.get_by_label("نام لایه", exact=True)).to_have_count(1)
                    binding = reopened.get_by_label("اتصال به محصول", exact=True)
                    if kind in product_kinds or nodes[identity]["type"] == "container":
                        expect(binding).to_have_value("")
                    else:
                        expect(binding).to_have_count(0)
                    if kind in product_kinds:
                        binding.select_option(str(sample.pk))
                        bound_nodes.append(identity)
                        if kind == "add_to_cart":
                            reopened.get_by_role("tab", name="محتوا و لینک", exact=True).click()
                            caption = reopened.get_by_label("متن", exact=True)
                            expect(caption).to_have_value("افزودن به سبد خرید")
                            caption.fill("خرید نمونه")
                            cart_id = identity
                    elif kind == "text":
                        reopened.get_by_role("tab", name="محتوا و لینک", exact=True).click()
                        text = reopened.get_by_label("متن", exact=True)
                        self.assertEqual(text.evaluate("element => element.tagName"), "TEXTAREA")
                        expect(text).to_have_value(nodes[identity]["props"]["text"])
                        text.fill(multiline)
                        text_id = identity
                    elif kind == "icon":
                        reopened.get_by_role("tab", name="محتوا و لینک", exact=True).click()
                        size = reopened.get_by_label("اندازه آیکون", exact=True)
                        expect(size).to_have_attribute("type", "number")
                        expect(size).to_have_attribute("min", "8")
                        reopened.get_by_label(content_controls[kind], exact=True).fill("نشان آزمون")
                        icon_id = identity
                    else:
                        reopened.locator("#closeElementEditor").click()
                        continue
                    reopened.locator("#doneElementEditor").click()
                    expect(reopened.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            self.assertEqual(len(bound_nodes), 9)
            saved = region()["nodes"]
            self.assertTrue(all(saved[identity]["product_id"] == sample.pk for identity in bound_nodes))
            self.assertEqual(saved[icon_id]["props"]["label"], "نشان آزمون")
            self.assertEqual(saved[text_id]["props"]["text"], multiline)
            reopened.reload(wait_until="domcontentloaded")
            expect(reopened_canvas.locator(".sfb-composition-product_title")).to_have_text(sample.name)
            expect(reopened_canvas.get_by_role("img", name="نشان آزمون", exact=True)).to_have_count(1)
            expect(reopened_canvas.locator(f'[data-composition-node="{text_id}"]')).to_have_text("متن آزمایشی سطر دوم")
            cart = reopened_canvas.locator(f'[data-composition-node="{cart_id}"]')
            expect(cart).to_have_text("خرید نمونه")
            reopened.locator('[data-rail="layers"]').click()
            reopened.locator(f'[data-v4-layer="{cart_id}"]').click()
            reopened.locator("#hudEdit").click()
            reopened.get_by_role("tab", name="محتوا و لینک", exact=True).click()
            reopened.get_by_label("متن", exact=True).fill("")
            reopened.locator("#doneElementEditor").click()
            expect(cart).to_have_text("افزودن به سبد خرید")
            self.assertNotIn("text", region()["nodes"][cart_id]["props"])
            reopened.locator("#btnUndo").click()
            expect(cart).to_have_text("خرید نمونه")
            reopened.locator("#btnRedo").click()
            expect(cart).to_have_text("افزودن به سبد خرید")
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_v4_private_template_browser_save_edit_archive_and_reapply(self):
        from apps.storefront_builder.models import MasterCompositionTemplate

        draft = layout_service.get_or_create_draft(self.store)
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        customer_url = page.url
        name = "الگوی خصوصی آزمون"
        page.locator("#btnTemplateOpsMenu").click()
        library = page.get_by_role("menuitem", name="کتابخانهٔ قالب‌های خصوصی", exact=True)
        card = page.locator("#modalBody .tpl-market-card").filter(has_text=name)

        try:
            if not page.locator("#btnSavePrivateTemplate").is_visible():
                page.locator("#btnTemplateOpsMenu").click()
            page.locator("#btnSavePrivateTemplate").click()
            page.get_by_label("نام قالب", exact=True).fill(name)
            page.get_by_label("دسته‌بندی", exact=True).fill("نمونه")
            page.get_by_role("button", name="ذخیرهٔ قالب", exact=True).click()
            expect(card).to_be_visible()
            template = MasterCompositionTemplate.objects.get(library=MasterCompositionTemplate.Library.PLATFORM, name=name)
            self.assertEqual(template.library, MasterCompositionTemplate.Library.PRIVATE)
            self.assertEqual(template.draft, draft.composition)

            with page.expect_navigation():
                card.get_by_role("button", name="ویرایش Draft", exact=True).click()
            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.locator('#leftPanelBody [data-element-type="container"]').click()
            template.refresh_from_db()
            root = next(iter(template.draft["regions"].values()))["root"]
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{root}"]').click()
            page.locator("#hudLayout").click()
            page.get_by_role("button", name="قرار دادن پیش از هدر").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            template.refresh_from_db()
            draft.refresh_from_db()
            self.assertNotEqual(template.draft, draft.composition)

            page.goto(customer_url)
            library.click()
            card.get_by_role("button", name="آرشیو", exact=True).click()
            expect(card.get_by_role("button", name="بازگردانی", exact=True)).to_be_visible()
            expect(card.get_by_role("button", name="اعمال به پیش‌نویس", exact=True)).to_have_count(0)
            card.get_by_role("button", name="بازگردانی", exact=True).click()
            card.get_by_role("button", name="اعمال به پیش‌نویس", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید اعمال به پیش‌نویس", exact=True).click()
            draft.refresh_from_db()
            self.assertEqual(draft.composition, template.draft)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_track_controls_preserve_cell_identity(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            canvas = page.frame_locator("#canvasRoot iframe")

            def state():
                draft.refresh_from_db()
                return next(iter(draft.composition["regions"].values()))

            def track_action(label, selected):
                page.evaluate("window.v4TrackSession = true")
                page.get_by_role("button", name=label, exact=True).click()
                expect(page.locator("#modalBackdrop")).not_to_have_class(re.compile(r"\bopen\b"))
                expect(canvas.locator(f'[data-composition-node="{selected}"]')).to_have_class(
                    re.compile(r"\brs-selected\b")
                )
                self.assertTrue(page.evaluate("window.v4TrackSession"))

            def layout(identity):
                page.locator('[data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{identity}"]').click()
                expect(canvas.locator(f'[data-composition-node="{identity}"]')).to_have_class(re.compile(r"\brs-selected\b"))
                page.locator("#hudLayout").click()

            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.locator('#leftPanelBody [data-element-type="container"]').click()
            root = state()["root"]
            first = state()["nodes"][root]["children"][0]
            layout(root)
            track_action("3 ستون", root)
            expanded = state()["nodes"][root]["children"]
            self.assertEqual(expanded[0], first)
            layout(root)
            track_action("＋ افزودن خانه", root)
            children = state()["nodes"][root]["children"]
            self.assertEqual(children[:-1], expanded)
            layout(root)
            track_action("مساوی کردن اندازه‌ها", root)
            self.assertEqual([track["weight"] for track in state()["nodes"][root]["layout"]["tracks"]], [2500] * 4)
            layout(root)
            page.get_by_role("button", name="تغییر حالت تک‌ستونه در دستگاه فعلی", exact=True).click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            self.assertEqual(state()["nodes"][root]["layout"]["axis"], "block")
            layout(children[-1])
            track_action("حذف خانهٔ خالی", root)
            self.assertEqual(state()["nodes"][root]["children"], expanded)
            layout(root)
            track_action("2 ردیف", root)
            self.assertEqual(state()["nodes"][root]["children"], expanded[:2])
            for label, count, axis in (
                ("2 ستون", 2, "inline"), ("4 ستون", 4, "inline"),
                ("3 ردیف", 3, "block"), ("4 ردیف", 4, "block"),
            ):
                layout(root)
                track_action(label, root)
                current = state()["nodes"][root]
                self.assertEqual(current["children"][:2], expanded[:2])
                self.assertEqual(len(current["children"]), count)
                self.assertEqual(current["layout"]["axis"], axis)
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{first}"]').click()
            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.locator('#leftPanelBody [data-element-type="container"]').click()
            nested = state()["nodes"][first]["children"][0]
            layout(nested)
            track_action("2 ردیف", nested)
            page.locator("#modeProBtn").click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="چیدمان و موقعیت", exact=True).click()
            page.get_by_label("ارتفاع", exact=True).select_option("fixed")
            page.get_by_label("ارتفاع ثابت", exact=True).fill("200")
            page.get_by_label("ارتفاع ردیف‌ها", exact=True).select_option("proportional")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            nested_row = state()["nodes"][nested]["children"][0]
            row = canvas.locator(f'[data-composition-node="{nested_row}"]')
            handle = row.locator(':scope > [data-v4-track-handle][data-axis="block"]')
            handle.scroll_into_view_if_needed()
            box = handle.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            original_height = row.bounding_box()["height"]
            outer_tracks = state()["nodes"][root]["layout"]["tracks"]
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x, y + 30, steps=4)
            self.assertGreater(row.bounding_box()["height"], original_height)
            self.assertEqual(state()["nodes"][nested]["layout"]["tracks"][0]["weight"], 5000)
            page.mouse.up()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            saved_tracks = state()["nodes"][nested]["layout"]["tracks"]
            self.assertGreater(saved_tracks[0]["weight"], 5000)
            self.assertEqual(sum(track["weight"] for track in saved_tracks), 10000)
            self.assertEqual(state()["nodes"][root]["layout"]["tracks"], outer_tracks)

            page.locator('[data-rail="layers"]').click()
            for identity in (nested_row, first):
                layer = page.locator(f'[data-v4-layer="{identity}"]').locator("..")
                layer.hover()
                with page.expect_navigation():
                    layer.get_by_role("button", name="قفل لایه", exact=True).click()
                expect(row).to_have_count(1)
                expect(handle).to_have_count(0)
                self.assertEqual(state()["nodes"][nested]["layout"]["tracks"], saved_tracks)
                layer.hover()
                with page.expect_navigation():
                    layer.get_by_role("button", name="باز کردن قفل لایه", exact=True).click()
                expect(handle).to_be_visible()

            reloaded = context.new_page()
            reloaded.goto(page.url, wait_until="networkidle")
            reopened_canvas = reloaded.frame_locator("#canvasRoot iframe")
            expect(reopened_canvas.locator(f'[data-composition-node="{first}"]')).to_be_visible()
            expect(reopened_canvas.locator(f'[data-composition-node="{nested_row}"]')).to_be_visible()
            self.assertEqual(state()["nodes"][nested]["layout"]["tracks"], saved_tracks)
            expect(reopened_canvas.locator(f'[data-composition-node="{children[-1]}"]')).to_have_count(0)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_product_elements_and_bound_component_purchase(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.cart.models import CartItem
        from apps.catalog.models import ProductImage
        from apps.catalog.services.variant_engine_service import add_product_option, generate_variants
        from apps.customers.models import Customer, Wishlist

        simple = Product.objects.get(store=self.store, slug="parity-0")
        image_bytes = Path("tools/rasti_preview/fixtures/heritage-hero.png").read_bytes()
        image = ProductImage.objects.create(
            product=simple, alt="کاور آزمون", is_cover=True,
            image=SimpleUploadedFile("cover.png", image_bytes),
            thumbnail=SimpleUploadedFile("cover-thumb.png", image_bytes),
        )
        variable = Product.objects.get(store=self.store, slug="parity-1")
        variable.product_type = Product.ProductType.VARIABLE
        variable.save(update_fields=["product_type"])
        color = add_product_option(variable, label="رنگ", values=["سفید", "مشکی"])
        size = add_product_option(variable, label="سایز", values=["کوچک", "بزرگ"])
        generate_variants(variable)
        black = color.values.get(label="مشکی")
        white = color.values.get(label="سفید")
        small = size.values.get(label="کوچک")
        large = size.values.get(label="بزرگ")
        variant = variable.variants.filter(option_values__option_value=black).get(option_values__option_value=large)
        variant.stock = 3
        variant.price = 231000
        variant.compare_at_price = 300000
        variant.save(update_fields=["stock", "price", "compare_at_price"])
        variant_image = ProductImage.objects.create(
            product=variable, variant=variant, alt="تنوع آزمون",
            image=SimpleUploadedFile("variant.png", image_bytes),
            thumbnail=SimpleUploadedFile("variant-thumb.png", image_bytes),
        )
        invalid = variable.variants.filter(option_values__option_value=white).get(option_values__option_value=large)
        invalid.is_active = False
        invalid.save(update_fields=["is_active"])
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            canvas = page.frame_locator("#canvasRoot iframe")

            def state():
                draft.refresh_from_db()
                return next(iter(draft.composition["regions"].values()))

            def insert(kind):
                page.locator('[data-rail="elements"]').click()
                with page.expect_response(lambda response: response.request.method == "POST", timeout=6000) as result:
                    page.locator(f'#leftPanelBody [data-element-type="{kind}"]').click()
                self.assertTrue(result.value.ok, f"{kind}: HTTP {result.value.status}")
                expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")

            def select_layer(identity):
                page.locator('[data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{identity}"]').click()
                expect(canvas.locator(f'[data-composition-node="{identity}"]')).to_have_class(re.compile(r"\brs-selected\b"))

            insert("container")
            root = state()["root"]
            select_layer(root)
            page.locator("#hudLayout").click()
            with page.expect_navigation():
                page.get_by_role("button", name="قرار دادن پیش از هدر").click()
            select_layer(root)
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی", exact=True).click()
            page.get_by_label("اتصال به محصول", exact=True).select_option(str(simple.pk))
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            for kind in ("product_image", "product_title", "product_price", "product_old_price", "product_discount",
                         "product_stock", "product_variants", "add_to_cart", "wishlist"):
                select_layer(root)
                insert(kind)
            expect(canvas.locator(".sfb-composition-product_title")).to_have_text(simple.name)

            select_layer(root)
            with page.expect_navigation():
                page.locator("#hudSaveComp").click()
            select_layer(root)
            page.locator('[data-rail="components"]').click()
            page.get_by_label("اتصال نمونه جدید به محصول").select_option(str(variable.pk))
            with page.expect_response(lambda response: response.request.method == "POST", timeout=6000) as placed:
                page.get_by_role("button", name="+ درج نمونه در بوم", exact=True).click()
            self.assertTrue(placed.value.ok, f"HTTP {placed.value.status}")
            expect(canvas.locator(".sfb-composition-product_title").last).to_have_text(variable.name)
            stored = state()["nodes"]
            self.assertEqual(stored[root]["product_id"], simple.pk)
            original_cell = stored[root]["children"][0]
            self.assertEqual(stored[stored[original_cell]["children"][-1]]["product_id"], variable.pk)

            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار").click()
            public = context.new_page()
            public.goto(self.public_base, wait_until="networkidle")
            expect(public.locator(".sfb-composition-product_image img").first).to_have_attribute("alt", image.alt)
            for atom in ("product_title", "product_price", "product_old_price", "product_discount", "product_stock"):
                expect(public.locator(f".sfb-composition-{atom}").first).not_to_be_empty()
            choose_color = public.get_by_role("combobox", name="رنگ", exact=True)
            choose_size = public.get_by_role("combobox", name="سایز", exact=True)
            purchase = public.locator(".sfb-composition-add_to_cart button").last
            choose_color.select_option(str(white.pk))
            choose_size.select_option(str(large.pk))
            expect(purchase).to_be_disabled()
            expect(public.get_by_text("این ترکیب وجود ندارد", exact=True)).to_be_visible()
            choose_color.select_option(str(black.pk))
            expect(purchase).to_be_enabled()
            expect(public.locator(".sfb-composition-product_price").last).to_contain_text("۲۳۱")
            expect(public.locator(".sfb-composition-product_old_price").last).to_contain_text("۳۰۰")
            expect(public.locator(".sfb-composition-product_discount").last).to_contain_text("۲۳")
            expect(public.locator(".sfb-composition-product_image img").last).to_have_attribute("src", variant_image.image.url)
            choose_size.select_option(str(small.pk))
            expect(purchase).to_be_disabled()
            expect(public.locator(".sfb-composition-product_stock").last).to_have_text("ناموجود")
            choose_size.select_option(str(large.pk))
            expect(purchase).to_be_enabled()
            with public.expect_response(lambda response: response.request.method == "POST") as checkout:
                public.locator(".sfb-composition-add_to_cart button").last.click()
            self.assertTrue(checkout.value.ok)
            self.assertTrue(CartItem.objects.filter(product=variable, variant=variant, quantity=1).exists())

            shopper = get_user_model().objects.create_user(username="parity-buyer")
            customer = Customer.objects.create(user=shopper, full_name="خریدار آزمون")
            client = Client(HTTP_HOST=PUBLIC_HOST)
            client.force_login(shopper)
            context.add_cookies([{
                "name": "sessionid", "value": client.cookies["sessionid"].value,
                "domain": PUBLIC_HOST, "path": "/",
            }])
            public.reload()
            wishlist = public.locator(".sfb-composition-wishlist button").last
            wishlist.click()
            expect(wishlist).to_have_attribute("aria-pressed", "true")
            self.assertTrue(Wishlist.objects.filter(customer=customer, product=variable).exists())
            wishlist.click()
            expect(wishlist).to_have_attribute("aria-pressed", "false")
            self.assertFalse(Wishlist.objects.filter(customer=customer, product=variable).exists())
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_layer_metadata_and_inline_edit(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            prototype = context.new_page()
            prototype.goto(Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve().as_uri())
            prototype.locator('[data-rail="elements"]').click()
            prototype.locator('#leftPanelBody [data-element-type="text"]').click()
            reference_node = prototype.locator("#canvasRoot .rs-selected")
            identity = reference_node.get_attribute("data-node-id")
            self.assertTrue(identity)
            reference_node = prototype.locator(f'#canvasRoot [data-node-id="{identity}"]')
            reference_node.dblclick()
            expect(reference_node).to_have_attribute("contenteditable", "true")
            reference_node.press("Control+a")
            prototype.keyboard.insert_text("متن واقعی")
            reference_node.press("Tab")
            expect(reference_node).not_to_have_attribute("contenteditable", "true")
            expect(reference_node).to_have_text("متن واقعی")
            prototype.close()

            draft = layout_service.get_or_create_draft(self.store)
            canvas = page.frame_locator("#canvasRoot iframe")

            def state():
                draft.refresh_from_db()
                return next(iter(draft.composition["regions"].values()))

            def insert(label):
                page.locator('[data-rail="elements"]').click()
                with page.expect_navigation():
                    page.locator("#leftPanelBody").get_by_role("button", name=label, exact=True).click()

            insert("کانتینر")
            region = state()
            root = region["root"]
            cell = region["nodes"][root]["children"][0]
            canvas.locator(f'[data-composition-node="{cell}"]').click()
            insert("متن")
            node_id = state()["nodes"][cell]["children"][0]
            node = canvas.locator(f'[data-composition-node="{node_id}"]')
            node.locator(":scope > span").dblclick()
            editor = node.locator('[contenteditable="plaintext-only"]')
            expect(editor).to_be_focused()
            editor.press("Control+a")
            page.keyboard.insert_text("متن واقعی")
            editor.press("Enter")
            expect(node).to_have_text("متن واقعی")
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            self.assertEqual(state()["nodes"][node_id]["props"]["text"], "متن واقعی")

            page.locator('[data-rail="layers"]').click()
            layer = page.locator(f'[data-v4-layer="{node_id}"]')
            layer.click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی").click()
            page.get_by_label("نام لایه", exact=True).fill("برچسب مستقل")
            page.locator("#doneElementEditor").click()
            expect(layer).to_have_text("برچسب مستقل")
            self.assertEqual(state()["nodes"][node_id]["props"]["text"], "متن واقعی")

            page.locator(f'[data-v4-layer="{root}"]').click()
            page.locator("#hudLayout").click()
            with page.expect_navigation():
                page.get_by_role("button", name="قرار دادن پیش از هدر").click()
            row = layer.locator("..")
            for label, field, expected in (
                ("قفل لایه", "locked", True),
                ("باز کردن قفل لایه", "locked", False),
                ("مخفی کردن لایه", "hidden", True),
                ("نمایش لایه", "hidden", False),
            ):
                row.hover()
                with page.expect_navigation():
                    row.get_by_role("button", name=label, exact=True).click()
                self.assertIs(state()["nodes"][node_id][field], expected)
                if field == "locked" and expected:
                    layer.click()
                    expect(page.locator("#hudEdit")).to_be_disabled()
                    node.locator(":scope > span").dblclick()
                    expect(node.locator('[contenteditable]')).to_have_count(0)
                if field == "hidden":
                    if expected:
                        expect(node).to_be_hidden()
                        expect(row).to_have_class(re.compile(r"\bis-hidden\b"))
                        page.locator("#btnStudioPreview").click()
                        preview = page.frame_locator("#previewFrame iframe")
                        preview.locator("body").wait_for()
                        expect(preview.get_by_text("متن واقعی", exact=True)).to_have_count(0)
                        page.locator("#btnExitPreview").click()
                    else:
                        expect(node).to_be_visible()

            node.locator(":scope > span").dblclick()
            editor.press("Control+a")
            page.keyboard.insert_text("لغو")
            editor.press("Escape")
            expect(node).to_have_text("متن واقعی")
            self.assertEqual(state()["nodes"][node_id]["props"]["text"], "متن واقعی")
            page.reload()
            expect(layer).to_have_text("برچسب مستقل")
            expect(node).to_have_text("متن واقعی")

            draft.refresh_from_db()
            page.locator("#btnStudioExport").click()
            with page.expect_response(lambda response: "v4_export=json" in response.url) as reply:
                page.get_by_role("button", name="دانلود Design JSON", exact=True).click()
            response = reply.value
            self.assertTrue(response.ok)
            self.assertIn("attachment;", response.headers["content-disposition"])
            export = response.json()
            self.assertEqual(export["format"], "rastisi-r4-design")
            self.assertEqual(export["revision"], draft.edit_revision)
            self.assertEqual(export["design"]["composition"], draft.composition)
            expect(page.locator("#modalBackdrop")).not_to_have_class(re.compile(r"\bopen\b"))

            canvas.locator(f'[data-composition-node="{cell}"]').click()
            insert("متن")
            children = state()["nodes"][cell]["children"]
            self.assertEqual(len(children), 2)
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{children[0]}"]').click()
            page.locator(f'[data-v4-layer="{children[1]}"]').click(modifiers=["Shift"])
            expect(page.locator('#leftPanelBody [aria-selected="true"]')).to_have_count(2)
            page.evaluate("window.groupingSession = true")
            page.locator("#hudEdit").click()
            page.get_by_role("button", name="گروه‌بندی عناصر انتخاب‌شده (Group)").click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            self.assertTrue(page.evaluate("window.groupingSession"))
            grouped = state()["nodes"]
            group = grouped[cell]["children"][0]
            self.assertEqual(grouped[group]["structure"], "group")
            expect(canvas.locator(f'[data-composition-node="{group}"]')).to_have_class(re.compile(r"\brs-selected\b"))
            self.assertEqual(grouped[grouped[group]["children"][0]]["children"], children)
            page.locator(f'[data-v4-layer="{group}"]').click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی").click()
            page.get_by_role("button", name="Ungroup (باز کردن)").click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            self.assertTrue(page.evaluate("window.groupingSession"))
            self.assertEqual(state()["nodes"][cell]["children"], children)
            expect(canvas.locator(f'[data-composition-node="{children[0]}"]')).to_have_class(re.compile(r"\brs-selected\b"))

            canvas.locator(f'[data-composition-node="{cell}"]').click()
            page.locator('[data-rail="elements"]').click()
            page.locator("#leftPanelBody").get_by_role("button", name="تصویر", exact=True).click()
            page.get_by_label("بارگذاری تصویر", exact=True).set_input_files(
                Path("tools/rasti_preview/fixtures/heritage-hero.png")
            )
            expect(page.locator("#storageQuotaInfo")).to_have_text("تصویر بارگذاری شد.")
            picker = page.get_by_label("تصویر موجود فروشگاه", exact=True)
            asset_id = int(picker.input_value())
            page.get_by_label("متن جایگزین", exact=True).fill("بنر آزمایشی")
            with page.expect_navigation():
                page.get_by_role("button", name="درج تصویر انتخاب‌شده", exact=True).click()
            region = state()
            image_id = next(identity for identity in region["nodes"][cell]["children"] if identity not in children)
            self.assertEqual(region["nodes"][image_id]["props"]["asset_id"], asset_id)
            expect(canvas.locator(f'[data-composition-node="{image_id}"] img')).to_have_attribute("alt", "بنر آزمایشی")
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{image_id}"]').click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="محتوا و لینک").click()
            page.get_by_label("نحوه نمایش تصویر", exact=True).select_option("contain")
            page.locator("#doneElementEditor").click()
            expect(canvas.locator(f'[data-composition-node="{image_id}"] img')).to_have_css("object-fit", "contain")
            self.assertEqual(state()["nodes"][image_id]["props"]["object_fit"], "contain")


            canvas.locator(f'[data-composition-node="{cell}"]').click()
            insert("قاب")
            region = state()
            free_frame = region["nodes"][cell]["children"][-1]
            free_cell = region["nodes"][free_frame]["children"][0]
            self.assertEqual(region["nodes"][free_frame]["layout"]["axis"], "free")
            canvas.locator(f'[data-composition-node="{free_cell}"]').click()
            insert("متن")
            free_node_id = state()["nodes"][free_cell]["children"][0]
            node = canvas.locator(f'[data-composition-node="{free_node_id}"]')
            expect(node).to_have_css("position", "absolute")
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{free_node_id}"]').click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="چیدمان و موقعیت").click()
            page.get_by_label("X", exact=True).fill("36")
            page.get_by_label("Y", exact=True).fill("48")
            page.locator("#doneElementEditor").click()
            expect(node).to_have_css("left", "36px")
            expect(node).to_have_css("top", "48px")
            page.locator("#hudMoveRight").click()
            expect(node).to_have_css("left", "44px")
            self.assertEqual(state()["nodes"][free_node_id]["style"]["x_px"], 44)
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            node.scroll_into_view_if_needed()
            box = node.bounding_box()
            scale = page.locator("#canvasRoot iframe").evaluate("(el) => el.getBoundingClientRect().width / el.offsetWidth")
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + 24 * scale, y + 32 * scale, steps=10)
            expect(canvas.locator(f'[data-composition-node="{free_cell}"]')).to_have_class(
                re.compile(r"\brs-drop-inside\b")
            )
            with page.expect_navigation():
                page.mouse.up()
            self.assertEqual(state()["nodes"][free_node_id]["style"]["x_px"], 68)
            self.assertEqual(state()["nodes"][free_node_id]["style"]["y_px"], 80)

            with page.expect_navigation():
                page.locator("#hudSaveComp").click()
            expect(page.locator("#leftPanelBody .insp-section-head")).to_have_count(1)
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{cell}"]').click()
            expect(canvas.locator(f'[data-composition-node="{cell}"]')).to_have_class(re.compile(r"\brs-selected\b"))
            page.locator('[data-rail="components"]').click()
            with page.expect_response(lambda response: response.request.method == "POST") as insertion:
                page.get_by_role("button", name="+ درج نمونه در بوم", exact=True).click()
            self.assertTrue(insertion.value.ok, f"HTTP {insertion.value.status}")
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            instances = state()["nodes"][cell]["children"]
            self.assertEqual(len(instances), 5)
            expect(canvas.locator(f'[data-composition-node="{instances[-1]}"]')).to_be_visible()

            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{free_frame}"]').click()
            expect(canvas.locator(f'[data-composition-node="{free_frame}"]')).to_have_class(
                re.compile(r"\brs-selected\b")
            )
            page.locator('[data-rail="sections"]').click()
            with page.expect_navigation():
                page.get_by_role("button", name="+ ذخیره انتخاب فعلی در Section Library", exact=True).click()
            expect(page.locator("#leftPanelBody").get_by_role("button", name=re.compile("ذخیره‌شده: قاب"))).to_be_visible()
            page.reload()
            expect(page.locator("#leftPanelBody").get_by_role("button", name=re.compile("ذخیره‌شده: قاب"))).to_be_visible()

        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_typed_inspector_fields_save_and_render(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.locator('#leftPanelBody [data-element-type="container"]').click()
            draft = layout_service.get_existing_draft(self.store)
            region = next(iter(draft.composition["regions"].values()))
            root = region["root"]
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{root}"]').click()
            page.locator("#modeProBtn").click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="چیدمان و موقعیت").click()
            page.get_by_label("نوع چیدمان", exact=True).select_option("grid")
            page.get_by_label("عرض ستون‌ها (اختیاری)", exact=True).fill("1fr 2fr")
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.get_by_label("فاصله داخلی بالا", exact=True).fill("14.5")
            page.get_by_label("نوع خط دور", exact=True).select_option("dashed")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            draft.refresh_from_db()
            style = next(iter(draft.composition["regions"].values()))["nodes"][root]["style"]
            self.assertEqual(style["grid_tracks"], ["1fr", "2fr"])
            self.assertEqual(style["padding_edges"], [14.5, 0, 0, 0])
            self.assertEqual(style["border_style"], "dashed")
            root_node = page.frame_locator("#canvasRoot iframe").locator(f'[data-composition-node="{root}"]')
            expect(root_node).to_have_css("padding-top", "14.5px")
            expect(root_node).to_have_css("border-top-style", "dashed")
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_exports_serve_draft_bytes(self):
        from bs4 import BeautifulSoup

        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            for kind, label in (
                ("json", "دانلود Design JSON"),
                ("html", "دانلود HTML ثابت صفحه (دسکتاپ)"),
            ):
                page.locator("#btnStudioExport").click()
                with page.expect_response(lambda response: f"v4_export={kind}" in response.url) as reply:
                    page.get_by_role("button", name=label, exact=True).click()
                response = reply.value
                self.assertTrue(response.ok, f"{kind}: HTTP {response.status}")
                self.assertIn("attachment;", response.headers["content-disposition"])
                if kind == "json":
                    self.assertEqual(response.json()["revision"], draft.edit_revision)
                else:
                    exported = BeautifulSoup(response.text(), "html.parser")
                    self.assertIsNotNone(exported.find("main"))
                    self.assertFalse(exported.select("script, iframe, form, [hx-post], [onclick], [name=csrfmiddlewaretoken]"))
                    self.assertIn("form-action 'none'", response.headers["content-security-policy"])
                expect(page.locator("#modalBackdrop")).not_to_have_class(re.compile(r"\bopen\b"))
        finally:
            context.close()

    @unittest.skipUnless(os.environ.get("SFB_BROWSER_DOWNLOADS") == "1", "requires full Chrome")
    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_export_files_saved_by_browser(self):
        import json
        import tempfile

        from bs4 import BeautifulSoup

        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            revision, composition = draft.edit_revision, draft.composition
            with tempfile.TemporaryDirectory() as folder:
                reference = context.new_page()
                reference.goto(Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve().as_uri())
                for kind, control in (("json", "#xJson"), ("html", "#xHtml")):
                    reference.locator("#btnStudioExport").click()
                    with reference.expect_download() as downloaded:
                        reference.locator(control).click()
                    path = Path(folder) / f"reference.{kind}"
                    downloaded.value.save_as(path)
                    content = path.read_text(encoding="utf-8")
                    if kind == "json":
                        self.assertTrue(json.loads(content)["pages"])
                    else:
                        self.assertTrue(BeautifulSoup(content, "html.parser").body.contents)
                reference.close()
                for kind, label in (
                    ("json", "دانلود Design JSON"),
                    ("html", "دانلود HTML ثابت صفحه (دسکتاپ)"),
                ):
                    page.locator("#btnStudioExport").click()
                    with page.expect_download() as downloaded:
                        page.get_by_role("button", name=label, exact=True).click()
                    path = Path(folder) / f"export.{kind}"
                    downloaded.value.save_as(path)
                    self.assertTrue(path.stat().st_size)
                    if kind == "json":
                        data = json.loads(path.read_bytes())
                        self.assertEqual(data["revision"], revision)
                        self.assertEqual(data["design"]["composition"], composition)
                    else:
                        html = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
                        self.assertFalse(html.select("script, iframe, form, [hx-post], [onclick], [name=csrfmiddlewaretoken]"))
                        self.assertNotIn(self.cookie["value"], path.read_text(encoding="utf-8"))
                        exported = context.new_page()
                        exported.goto(path.as_uri(), wait_until="domcontentloaded")
                        expect(exported.locator("main")).to_be_visible()
                        expect(exported.locator("body")).to_contain_text(self.store.name)
                        exported.close()
            draft.refresh_from_db()
            self.assertEqual(draft.edit_revision, revision)
            self.assertEqual(draft.composition, composition)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_customer_manages_page_and_region_modes(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            page.locator('[data-rail="pages"]').click()
            page.get_by_role("button", name="صفحه جدید").click()
            page.get_by_role("textbox", name="نام صفحه").fill("Customer page")
            page.get_by_role("textbox", name="مسیر صفحه").fill("/customer-page")
            with page.expect_navigation():
                page.get_by_role("button", name="ذخیره صفحه").click()
            expect(page.locator("#pageSelect")).to_have_value("/customer-page")
            for slot, label in (("header", "حالت هدر"), ("footer", "حالت فوتر")):
                for mode in ("override", "hidden", "shared", "override"):
                    with self.subTest(slot=slot, mode=mode):
                        select = page.get_by_role("combobox", name=label)
                        with page.expect_navigation():
                            select.select_option(mode)
                        expect(select).to_have_value(mode)
                        placement = f'page:/customer-page:{slot}'
                        frame = page.frame_locator("#canvasRoot iframe")
                        region = frame.locator(f'[data-composition-placement="{placement}"]')
                        expect(region).to_have_count(1 if mode == "override" else 0)
            page.get_by_role("button", name="ویرایش مشخصات صفحه").click()
            page.get_by_role("textbox", name="نام صفحه").fill("Updated page")
            page.get_by_role("textbox", name="مسیر صفحه").fill("/updated-page")
            with page.expect_navigation():
                page.get_by_role("button", name="ذخیره صفحه").click()
            expect(page.locator("#pageSelect")).to_have_value("/updated-page")
            expect(page.locator("#pageSelect option:checked")).to_have_text("Updated page")
            page.get_by_role("button", name="حذف صفحه").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید حذف صفحه").click()
            expect(page.locator("#pageSelect")).to_have_value("home")
            expect(page.locator('#pageSelect option[value="/updated-page"]')).to_have_count(0)
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_master_import_preserves_component_instances_and_raster_media(self):
        import base64
        from io import BytesIO
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from urllib.parse import quote

        from PIL import Image

        from apps.content.models import MediaAsset
        from apps.storefront_builder.models import MasterCompositionTemplate

        def node(identity, kind="container", **attributes):
            return {
                "id": identity, "name": identity, "type": kind, "layoutMode": "flex-col",
                "children": [], "props": {}, "styles": {}, **attributes,
            }

        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        image = BytesIO()
        Image.new("RGB", (4, 3), "red").save(image, format="PNG")
        source = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()
        artwork = "data:image/svg+xml;charset=utf-8," + quote(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 8">'
            '<defs><linearGradient id="hb"><stop offset="0%" stop-color="#000"/>'
            '<stop offset="100%" stop-color="#fff"/></linearGradient></defs>'
            '<rect width="16" height="8" fill="url(#hb)"/></svg>'
        )
        product = Product.objects.get(store=self.store, slug="parity-0")
        title = "قالب تصویری واردشده"
        draft = {
            "schemaVersion": "3.0-rastisi-universal-composition",
            "designSystem": {"colors": {}},
            "sharedRegions": {"header": node("header"), "footer": node("footer")},
            "components": [
                {"id": "photo", "name": "Photo", "node": node("source-photo", "image",
                    props={"assetSrc": source, "alt": "Source image"})},
                {"id": "card", "name": "Card", "node": node("source-card", children=[
                    node("nested", "image", componentId="photo", props={"assetSrc": source, "alt": "Nested image"}),
                ])},
            ],
            "pages": [{
                "id": "home", "slug": "/", "name": "Home", "headerMode": "shared", "footerMode": "shared",
                "body": node("body", children=[node("card-instance", componentId="card", productSlot=0, children=[
                    node("independent-photo", "image", componentId="photo",
                         props={"assetSrc": source, "alt": "Independent image", "objectFit": "contain"},
                         styles={"mobile": {"height": 42}}),
                    node("real-product", "product_title"),
                    node("artwork", "image", props={"assetSrc": artwork, "alt": "Prototype art"}),
                ])]),
            }],
        }
        upload = {"name": "components.json", "mimeType": "application/json"}
        from apps.stores.internal_store import get_or_create_platform_master_store

        context, page = self._platform_page(1440, "/template-factory/studio/")
        try:
            with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
                platform_store = get_or_create_platform_master_store()
                page.locator("#envBtnMaster").click()
                with page.expect_file_chooser() as picker:
                    page.locator("#btnImportTemplateJson").click()
                picker.value.set_files({**upload, "buffer": json.dumps({"name": title, "draftDoc": draft}).encode()})
                submit = page.get_by_role("button", name="وارد کردن قالب", exact=True)
                submit.click()
                card = page.locator("#masterTemplateGrid .tpl-market-card").filter(has_text=title)
                expect(card).to_be_visible()
                card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
                preview = page.frame_locator("#previewFrame iframe")
                expect(preview.locator('[data-unresolved-product-slot="0"]').first).to_be_visible()
                template = MasterCompositionTemplate.objects.get(store=platform_store, name=title)
                library = {item["name"]: key for key, item in template.draft["library"].items()}
                body = next(region for region in template.draft["regions"].values() if region["placement"] == "home_start")
                nodes = {item.get("name"): item for item in body["nodes"].values()}
                self.assertEqual(nodes["card-instance"]["product_slot"], 0)
                self.assertEqual(nodes["card-instance"]["component_source_id"], library["Card"])
                photo = nodes["independent-photo"]
                asset = MediaAsset.objects.get(store=platform_store, pk=photo["props"]["asset_id"])
                expect(preview.get_by_alt_text("Independent image")).to_have_attribute("src", asset.image.url)
                self.assertEqual(Path(asset.image.path).read_bytes(), image.getvalue())
                self.assertTrue(asset.is_referenced())
                svg_asset = MediaAsset.objects.get(store=platform_store, pk=nodes["artwork"]["props"]["asset_id"])
                expect(preview.get_by_alt_text("Prototype art")).to_have_attribute("src", svg_asset.image.url)
                with Image.open(svg_asset.image.path) as converted:
                    self.assertEqual((converted.format, converted.size), ("PNG", (16, 8)))
                self.assertEqual(photo["component_source_id"], library["Photo"])
                self.assertEqual(photo["props"]["object_fit"], "contain")
                self.assertEqual(photo["overrides"]["mobile"]["style"]["height"], {"mode": "fixed", "px": 42})
                nested = next(item for item in template.draft["library"][library["Card"]]["nodes"].values()
                              if item.get("name") == "nested")
                self.assertEqual(nested["component_source_id"], library["Photo"])
                self.assertEqual(nested["props"]["asset_id"], photo["props"]["asset_id"])

                page.locator("#btnExitPreview").click()
                draft["pages"][0]["body"]["children"].append(node(
                    "bad-image", "image", props={"assetSrc": "data:image/svg+xml;base64,PHN2Zy8+"},
                ))
                page.locator("#templateImportInput").set_input_files({
                    **upload, "buffer": json.dumps({"name": "Invalid image", "draftDoc": draft}).encode(),
                })
                submit.click()
                expect(page.locator("#masterImportError")).to_contain_text("v4_unsupported_image_source")
                self.assertEqual(set(MediaAsset.objects.filter(store=platform_store).values_list("pk", flat=True)),
                                 {asset.pk, svg_asset.pk})
                self.assertEqual({path for path in Path(media).rglob("*") if path.is_file()},
                                 {Path(asset.image.path), Path(svg_asset.image.path)})
                self.assertFalse(MasterCompositionTemplate.objects.filter(name="Invalid image").exists())
                page.locator("#modalClose").click()
                card.get_by_role("button", name="ویرایش Draft", exact=True).click()
                page.locator("#btnSavePublicTemplate").click()
                with page.expect_navigation():
                    page.get_by_role("button", name="تأیید انتشار نسخه", exact=True).click()

                alternate = Product.objects.get(store=self.store, slug="parity-1")
                page.goto(f"{self.base}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
                gp.settle(page)
                page.locator("#envBtnGallery").click()
                gallery_card = page.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text=title)
                gallery_card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
                page.locator("#modalBody select").select_option(str(alternate.pk))
                page.get_by_role("button", name="پیش‌نمایش قالب", exact=True).click()
                expect(preview.get_by_text(alternate.name, exact=True)).to_be_visible()
                expect(preview.get_by_text(product.name, exact=True)).to_have_count(0)
                expect(preview.get_by_alt_text("Independent image")).to_have_attribute("src", asset.image.url)
                page.locator("#btnExitPreview").click()

                gallery_card.get_by_role("button", name="شخصی‌سازی", exact=True).click()
                confirm = page.get_by_role("button", name="تأیید اعمال به پیش‌نویس", exact=True)
                expect(page.locator("#modalBody select")).to_be_visible()
                expect(confirm).to_be_enabled()
                page.locator("#modalBody select").select_option(str(alternate.pk))
                with page.expect_navigation():
                    confirm.click()
                canvas = page.frame_locator("#canvasRoot iframe")
                expect(canvas.locator(".sfb-composition-product_title").get_by_text(alternate.name, exact=True)).to_be_visible()
                customer = layout_service.get_existing_draft(self.store)
                customer_body = next(group for group in customer.composition["regions"].values() if group["placement"] == "home_start")
                customer_nodes = {item.get("name"): item for item in customer_body["nodes"].values()}
                self.assertEqual(customer_nodes["card-instance"]["product_id"], alternate.pk)
                self.assertNotEqual(customer_nodes["independent-photo"]["props"]["asset_id"], asset.pk)
                self.assertEqual(template.releases.get(number=1).document, template.draft)
                self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_original_v4_full_template_browser_download_imports_all_pages(self):
        import json
        from tempfile import TemporaryDirectory

        from apps.storefront_builder.models import MasterCompositionTemplate

        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        context, page = self._platform_page(1440, "/template-factory/studio/")
        try:
            with TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
                original = context.new_page()
                reference = Path(__file__).resolve().parents[3] / "docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html"
                original.goto(reference.as_uri())
                original.locator("#envBtnMaster").click()
                with original.expect_download() as downloaded:
                    original.locator('#masterTemplateGrid [data-a="exp"]').first.click()
                export = Path(folder) / "original-template.json"
                downloaded.value.save_as(export)
                source = json.loads(export.read_bytes())
                original.close()
                page.locator("#envBtnMaster").click()
                with page.expect_file_chooser() as picker:
                    page.locator("#btnImportTemplateJson").click()
                picker.value.set_files(export)
                products = list(Product.objects.filter(store=self.store).order_by("pk")[:4])
                page.get_by_role("button", name="وارد کردن قالب", exact=True).click()
                card = page.locator("#masterTemplateGrid .tpl-market-card").filter(has_text=source["name"])
                expect(card).to_be_visible(timeout=15000)
                template = MasterCompositionTemplate.objects.get(library=MasterCompositionTemplate.Library.PLATFORM, name=source["name"])
                self.assertEqual(set(template.draft["pages"]), {item["slug"] for item in source["draftDoc"]["pages"]})
                self.assertEqual(sum(len(region["nodes"]) for region in template.draft["regions"].values()), 303)
                card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
                page.locator("#previewPageSelect").select_option("/products")
                preview = page.frame_locator("#previewFrame iframe")
                expect(preview.locator(".sfb-composition-product_title").first).to_be_visible()
                page.locator("#btnExitPreview").click()
                card.get_by_role("button", name="ویرایش Draft", exact=True).click()
                page.locator("#btnSavePublicTemplate").click()
                with page.expect_navigation():
                    page.get_by_role("button", name="تأیید انتشار نسخه", exact=True).click()
                page.goto(f"{self.base}/admin-portal/storefront-builder/r4/v4/?env=gallery", wait_until="networkidle")
                gp.settle(page)
                gallery_card = page.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text=source["name"])
                gallery_card.get_by_role("button", name="استفاده مستقیم", exact=True).click()
                for index, product in enumerate(products):
                    page.locator("#modalBody select").nth(index).select_option(str(product.pk))
                with page.expect_navigation():
                    page.get_by_role("button", name="تأیید نصب و انتشار", exact=True).click()

                public = context.new_page()
                for item in source["draftDoc"]["pages"]:
                    url = "/products/" if item["slug"] == "/products" else item["slug"]
                    response = public.goto(self.public_base + url)
                    self.assertEqual(response.status, 200, url)
                    expect(public.locator(".sfb-composition").first).to_be_visible()
                public.goto(self.public_base + "/products/?q=" + products[0].slug)
                expect(public.locator(".sfb-composition").first).to_be_visible()
                expect(public.locator("#product-results")).to_be_attached()
                self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_master_imports_original_v4_document(self):
        import json
        from pathlib import Path

        from apps.storefront_builder.models import MasterCompositionTemplate

        def node(identifier, kind="container", **fields):
            return {
                "id": identifier, "name": identifier, "type": kind, "props": {},
                "styles": {"base": {}}, "layoutMode": "flex-col", "children": [],
                **fields,
            }

        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        title = "قالب اصلی برای آزمون وارد کردن"
        message = "محتوای سند اصلی برای آزمون"
        design = {
            "schemaVersion": "3.0-rastisi-universal-composition",
            "activePageId": "page_home",
            "designSystem": {"colors": {"text": "#123456"}, "typography": {}},
            "sharedRegions": {"header": node("header"), "footer": node("footer")},
            "pages": [{
                "id": "page_home", "name": "خانه", "slug": "/",
                "headerMode": "shared", "footerMode": "shared",
                "body": node("body", children=[
                    node("copy", "text", props={"text": message},
                         styles={"base": {"color": "token:text"}, "mobile": {"fontSize": 14}}),
                ]),
            }],
        }
        upload = {"name": "original-v4.json", "mimeType": "application/json",
                  "buffer": json.dumps({"name": title, "draftDoc": design}).encode()}
        from apps.stores.internal_store import get_or_create_platform_master_store

        context, page = self._platform_page(1440, "/template-factory/studio/")
        try:
            reference = context.new_page()
            path = Path(__file__).resolve().parents[3] / "docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html"
            reference.goto(path.as_uri())
            reference.locator("#envBtnMaster").click()
            with reference.expect_file_chooser() as picker:
                reference.locator("#btnImportTemplateJson").click()
            picker.value.set_files(upload)
            expect(reference.locator("#masterTemplateGrid")).to_contain_text(title)
            page.locator("#envBtnMaster").click()
            with page.expect_file_chooser() as picker:
                page.locator("#btnImportTemplateJson").click()
            picker.value.set_files(upload)
            card = page.locator("#masterTemplateGrid .tpl-market-card").filter(has_text=title)
            expect(card).to_be_visible()
            card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
            rendered = page.frame_locator("#previewFrame iframe").get_by_text(message, exact=True)
            expect(rendered).to_be_visible()
            expect(rendered).to_have_css("color", "rgb(18, 52, 86)")
            page.locator("#btnExitPreview").click()
            card.get_by_role("button", name="انتشار نسخه", exact=True).click()
            page.get_by_role("button", name="تأیید انتشار نسخه", exact=True).click()
            expect(card.locator(".status-pill")).to_have_text("نسخه 1")
            template = MasterCompositionTemplate.objects.get(name=title)
            self.assertEqual(template.store_id, get_or_create_platform_master_store().pk)
            regions = {region["placement"]: region for region in template.draft["regions"].values()}
            self.assertEqual(set(regions), {"shared_header", "home_start", "shared_footer"})
            copy = next(node for node in regions["home_start"]["nodes"].values() if node["type"] == "text")
            self.assertEqual(copy["overrides"]["mobile"]["style"]["font_size_px"], 14)
            self.assertEqual(template.releases.get(number=1).document, template.draft)
            for mode in ("override", "hidden"):
                design["pages"].append({
                    "id": f"page_{mode}", "name": mode, "slug": f"/{mode}",
                    "headerMode": mode, "footerMode": "shared",
                    "customHeader": node(f"header_{mode}", children=[
                        node("custom_title", "text", props={"text": "سربرگ اختصاصی"}),
                    ]) if mode == "override" else None,
                    "body": node(f"body_{mode}", children=[
                        node(f"copy_{mode}", "text", props={"text": f"محتوای {mode}"}),
                    ]),
                })
            design["pages"][0]["body"]["children"].append(node(
                "override_link", "link", props={"text": "رفتن به صفحهٔ اختصاصی", "pageTarget": "page_override"},
            ))
            title = "قالب چندصفحه‌ای آزمون"
            design["sharedRegions"]["header"]["children"] = [
                node("shared_title", "text", props={"text": "سربرگ مشترک"}),
            ]
            design["sharedRegions"]["footer"]["children"] = [
                node("shared_footer_text", "text", props={"text": "پاورقی مشترک"}),
            ]
            upload = {**upload, "buffer": json.dumps({"name": title, "draftDoc": design}).encode()}
            reference.locator("#templateImportInput").set_input_files(upload)
            expect(reference.locator("#masterTemplateGrid")).to_contain_text(title)
            page.locator("#templateImportInput").set_input_files(upload)
            card = page.locator("#masterTemplateGrid .tpl-market-card").filter(has_text=title)
            card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
            frame = page.frame_locator("#previewFrame iframe")
            ref_card = reference.locator("#masterTemplateGrid .tpl-market-card").filter(has_text=title)
            ref_card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
            imported = MasterCompositionTemplate.objects.get(name=title)
            home = next(region for region in imported.draft["regions"].values() if region["placement"] == "page:/:body")
            link = next(node for node in home["nodes"].values() if node["type"] == "link")
            self.assertEqual(link["props"]["link"], {"kind": "internal_path", "value": "/override"})
            for slug, source_id, body, header in (
                ("/", "page_home", message, "سربرگ مشترک"),
                ("/override", "page_override", "محتوای override", "سربرگ اختصاصی"),
                ("/hidden", "page_hidden", "محتوای hidden", None),
            ):
                with self.subTest(page=slug):
                    reference.locator("#previewPageSelect").select_option(source_id)
                    page.locator("#previewPageSelect").select_option(slug)
                    for preview in (reference.locator("#previewFrame"), frame):
                        expect(preview.get_by_text(body, exact=True)).to_be_visible()
                        expect(preview.get_by_text("پاورقی مشترک", exact=True)).to_be_visible()
                        for text in ("سربرگ مشترک", "سربرگ اختصاصی"):
                            expect(preview.get_by_text(text, exact=True)).to_have_count(int(text == header))
            page.locator("#btnExitPreview").click()
            card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
            page.locator("#previewPageSelect").select_option("/")
            frame.get_by_role("link", name="رفتن به صفحهٔ اختصاصی").click()
            expect(page.locator("#previewPageSelect")).to_have_value("/override")
            expect(frame.get_by_text("محتوای override", exact=True)).to_be_visible()
            page.locator("#btnExitPreview").click()
            design["pages"].append({"slug": "/unsupported"})
            page.locator("#templateImportInput").set_input_files({
                **upload, "buffer": json.dumps({"name": title, "draftDoc": design}).encode(),
            })
            expect(page.locator("#masterImportError")).to_contain_text("v4_invalid_page_id")
            self.assertEqual(MasterCompositionTemplate.objects.filter(name=title).count(), 1)
            card.get_by_role("button", name="ویرایش Draft", exact=True).click()
            page.locator("#pageSelect").select_option("/override")
            canvas = page.frame_locator("#canvasRoot iframe")
            canvas.get_by_text("محتوای override", exact=True).dblclick()
            editor = canvas.locator('[contenteditable="plaintext-only"]')
            editor.press("Control+a")
            page.keyboard.insert_text("ویرایش صفحهٔ اختصاصی")
            editor.press("Enter")
            expect(canvas.get_by_text("ویرایش صفحهٔ اختصاصی", exact=True)).to_be_visible()
            page.reload()
            expect(canvas.get_by_text("ویرایش صفحهٔ اختصاصی", exact=True)).to_be_visible()
            page.locator("#pageSelect").select_option("/")
            expect(canvas.get_by_text(message, exact=True)).to_be_visible()
            expect(canvas.get_by_text("ویرایش صفحهٔ اختصاصی", exact=True)).to_have_count(0)

            page.locator("#btnSavePublicTemplate").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار نسخه", exact=True).click()
            page.goto(f"{self.base}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
            gp.settle(page)
            page.locator("#envBtnGallery").click()
            gallery_card = page.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text=title)
            gallery_card.get_by_role("button", name="شخصی‌سازی", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید اعمال به پیش‌نویس", exact=True).click()

            expect(canvas.get_by_text(message, exact=True)).to_be_visible()
            page.locator("#pageSelect").select_option("/override")
            canvas.get_by_text("ویرایش صفحهٔ اختصاصی", exact=True).dblclick()
            editor = canvas.locator('[contenteditable="plaintext-only"]')
            editor.press("Control+a")
            page.keyboard.insert_text("نسخهٔ مستقل مشتری")
            editor.press("Enter")
            expect(canvas.get_by_text("نسخهٔ مستقل مشتری", exact=True)).to_be_visible()
            page.reload()
            expect(canvas.get_by_text("نسخهٔ مستقل مشتری", exact=True)).to_be_visible()

            customer = layout_service.get_existing_draft(self.store)
            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار", exact=True).click()
            public = context.new_page()
            public.goto(self.public_base + "/")
            expect(public.get_by_text(message, exact=True)).to_be_visible()
            public.get_by_role("link", name="رفتن به صفحهٔ اختصاصی").click()
            expect(public.get_by_text("نسخهٔ مستقل مشتری", exact=True)).to_be_visible()
            expect(public.get_by_text("سربرگ اختصاصی", exact=True)).to_be_visible()
            expect(public.get_by_text("پاورقی مشترک", exact=True)).to_be_visible()
            public.goto(self.public_base + "/hidden")
            expect(public.get_by_text("محتوای hidden", exact=True)).to_be_visible()
            expect(public.get_by_text("سربرگ مشترک", exact=True)).to_have_count(0)
            release = imported.releases.get(number=1)
            self.assertTrue(release.gallery_visible)
            self.assertNotEqual(customer.composition, release.document)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_registered_master_commercial_section_settings_are_independent(self):
        from apps.storefront_builder.models import MasterCompositionTemplate

        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        context, page = self._platform_page(1440, "/template-factory/studio/")
        try:
            page.locator("#envBtnMaster").click()
            page.locator("#btnNewTplFromExisting").click()
            page.locator("#modalBody select").select_option("registered:clean_minimal")
            page.get_by_role("button", name="ادامه", exact=True).click()
            name = "قالب تجاری مادر"
            page.get_by_label("نام قالب", exact=True).fill(name)
            page.get_by_role("button", name="ذخیرهٔ قالب", exact=True).click()
            page.locator("#masterTemplateGrid .tpl-market-card").filter(has_text=name).get_by_role(
                "button", name="ویرایش Draft", exact=True,
            ).click()
            canvas = page.frame_locator("#canvasRoot iframe")
            section = canvas.locator('[data-master-section][data-section-key="newest_products"]').first
            expect(section).to_be_visible()
            section.click()
            page.locator("#hudEdit").click()
            field = page.get_by_label("تعداد محصولات", exact=True)
            expect(field).to_be_visible()
            field.fill("3")
            page.get_by_role("tab", name="طراحی", exact=True).click()
            page.locator("#modalBody summary").filter(has_text="تصویر").click()
            page.get_by_label("نسبت قاب تصویر", exact=True).select_option("square")
            background = page.get_by_label("نوع پس‌زمینه", exact=True)
            expect(background.locator('option[value="image"]')).to_have_count(1)
            background.select_option("color")
            page.get_by_label("رنگ پس‌زمینه", exact=True).fill("#123456")
            with page.expect_navigation():
                page.get_by_role("button", name="ذخیره در پیش‌نویس").click()
            template = MasterCompositionTemplate.objects.get(library=MasterCompositionTemplate.Library.PLATFORM, name=name)
            slot = section.get_attribute("data-master-section")
            self.assertEqual(template.draft["registered_sections"][slot]["item_limit"], 3)
            self.assertEqual(template.draft["registered_sections"][slot]["design"]["image_ratio"], "square")
            self.assertEqual(template.draft["registered_sections"][slot]["background"]["color"], "#123456")
            with page.expect_navigation():
                page.locator("#btnUndo").click()
            template.refresh_from_db()
            self.assertNotIn("registered_sections", template.draft)
            with page.expect_navigation():
                page.locator("#btnRedo").click()
            section.click()
            page.locator("#hudEdit").click()
            expect(field).to_have_value("3")
            customer = layout_service.get_existing_draft(self.store)
            self.assertFalse(any(row.settings.get("item_limit") == 3 for row in customer.home_page().sections.filter(
                section_key="newest_products",
            )))
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_master_source_lifecycle(self):
        import json
        from uuid import uuid4

        from apps.storefront_builder.models import MasterCompositionTemplate

        from django.urls import reverse

        merchant_endpoint = reverse("dashboard:storefront-builder-v4-master")
        merchant_client = Client(HTTP_HOST=HOST)
        merchant_client.force_login(self.user)
        self.assertEqual(merchant_client.get(merchant_endpoint).status_code, 404)
        endpoint = "/template-factory/studio/master/"
        client = Client(HTTP_HOST=PLATFORM_HOST)
        client.force_login(self.user)
        self.assertNotEqual(client.get(endpoint).status_code, 200)
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        # Even a superuser cannot access Master authoring on a merchant host
        self.assertEqual(merchant_client.get(merchant_endpoint).status_code, 404)
        client.force_login(self.user)
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        r4_mutation_service.apply_mutation(
            store=self.store, actor=self.user, base_revision=draft.edit_revision,
            mutation={"type": "composition.create", "draft_id": draft.pk,
                      "operation_id": str(uuid4()), "placement": "before_header"},
        )
        draft.refresh_from_db()
        region_id, region = next(iter(draft.composition["regions"].items()))
        cell_id = region["nodes"][region["root"]]["children"][0]
        r4_mutation_service.apply_mutation(
            store=self.store, actor=self.user, base_revision=draft.edit_revision,
            mutation={"type": "composition.insert", "draft_id": draft.pk,
                      "operation_id": str(uuid4()), "region_id": region_id,
                      "parent_cell_id": cell_id, "element_type": "text",
                      "props": {"text": "پیش‌نمایش قالب آزمون"}},
        )
        draft.refresh_from_db()
        baseline = draft.composition
        revision = draft.edit_revision
        other = Store.objects.create(name="فروشگاه دیگر", slug="master-isolation-check")
        private = MasterCompositionTemplate.objects.create(
            store=other, name="قالب خصوصی", library=MasterCompositionTemplate.Library.PRIVATE,
        )
        self.assertEqual(client.get(endpoint, {"preview": private.pk}).status_code, 404)
        context, page = self._platform_page(1440, "/template-factory/studio/")
        try:
            page.locator("#envBtnMaster").click()
            page.locator("#btnNewTplScratch").click()
            page.get_by_label("نام قالب", exact=True).fill("قالب خالی آزمون")
            page.get_by_role("button", name="ذخیرهٔ قالب", exact=True).click()
            expect(page.locator("#masterTemplateGrid")).to_contain_text("قالب خالی آزمون")
            page.locator("#templateImportInput").set_input_files({
                "name": "template.json", "mimeType": "application/json",
                "buffer": json.dumps({"format": "rastisi-r4-master", "version": 1,
                    "metadata": {"name": "قالب واردشده", "industry": "پوشاک", "style": "مدرن"},
                    "document": baseline}).encode(),
            })
            card = page.locator("#masterTemplateGrid .tpl-market-card").filter(has_text="قالب واردشده")
            expect(card).to_be_visible()
            card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
            expect(page.frame_locator("#previewFrame iframe").get_by_text("پیش‌نمایش قالب آزمون", exact=True)).to_be_visible()
            page.locator("#btnExitPreview").click()
            card.get_by_role("button", name="انتشار نسخه", exact=True).click()
            page.get_by_role("button", name="تأیید انتشار نسخه", exact=True).click()
            expect(card.locator(".status-pill")).to_have_text("نسخه 1")
            card.get_by_role("button", name="ویرایش مشخصات", exact=True).click()
            page.get_by_label("سبک", exact=True).fill("مینیمال")
            page.get_by_role("button", name="ذخیرهٔ قالب", exact=True).click()
            expect(card).to_contain_text("مینیمال")
            card.get_by_role("button", name="انتشار نسخه", exact=True).click()
            page.get_by_role("button", name="تأیید انتشار نسخه", exact=True).click()
            expect(card.locator(".status-pill")).to_have_text("نسخه 2")
            page.locator("#envBtnGallery").click()
            published_card = page.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text="قالب واردشده")
            expect(published_card).to_have_count(1)
            expect(published_card.locator(".status-pill")).to_have_text("v2")
            page.locator("#envBtnMaster").click()
            card.get_by_role("button", name="نسخه‌ها", exact=True).click()
            page.get_by_role("button", name="پیش‌نمایش نسخه 1", exact=True).click()
            expect(page.frame_locator("#previewFrame iframe").get_by_text("پیش‌نمایش قالب آزمون", exact=True)).to_be_visible()
            page.locator("#btnExitPreview").click()
            card.get_by_role("button", name="آرشیو", exact=True).click()
            expect(card.locator(".status-pill")).to_have_text("آرشیو")
            card.get_by_role("button", name="بازگردانی", exact=True).click()
            expect(card.locator(".status-pill")).to_have_text("نسخه 2")
            with page.expect_download() as downloaded:
                card.get_by_role("link", name="JSON", exact=True).click()
            self.assertEqual(json.loads(downloaded.value.path().read_bytes())["document"], baseline)
            with page.expect_download() as downloaded_html:
                card.get_by_role("link", name="HTML", exact=True).click()
            exported = downloaded_html.value.path().read_text(encoding="utf-8")
            self.assertIn("پیش‌نمایش قالب آزمون", exported)
            self.assertNotIn("<script", exported)
            card.get_by_role("button", name="کپی", exact=True).click()
            expect(page.locator("#masterTemplateGrid")).to_contain_text("قالب واردشده (کپی)")
            template = MasterCompositionTemplate.objects.get(library=MasterCompositionTemplate.Library.PLATFORM, name="قالب واردشده")
            self.assertEqual(template.releases.get(number=1).metadata["style"], "مدرن")
            self.assertEqual(template.releases.get(number=1).document, baseline)
            self.assertEqual(template.releases.get(number=2).metadata["style"], "مینیمال")
            stale = client.post(endpoint, {"action": "archive", "id": template.pk, "revision": 0},
                                content_type="application/json")
            self.assertEqual(stale.status_code, 409)
            card = page.locator("#masterTemplateGrid .tpl-market-card").filter(
                has=page.get_by_text("قالب واردشده", exact=True),
            )
            card.get_by_role("button", name="ویرایش Draft", exact=True).click()
            canvas = page.frame_locator("#canvasRoot iframe")
            text = canvas.get_by_text("پیش‌نمایش قالب آزمون", exact=True)
            page.locator('[data-rail="meta"]').click()
            metadata = page.locator("#leftPanelBody")
            metadata.get_by_label("سبک", exact=True).fill("سبک بازبینی")
            with page.expect_navigation():
                metadata.get_by_role("button", name="ذخیرهٔ مشخصات قالب").click()
            expect(metadata.get_by_label("سبک", exact=True)).to_have_value("سبک بازبینی")
            template.refresh_from_db()
            self.assertEqual(template.style, "سبک بازبینی")
            self.assertEqual(template.releases.get(number=2).metadata["style"], "مینیمال")
            text.dblclick()
            editor = canvas.locator('[contenteditable="plaintext-only"]')
            editor.press("Control+a")
            page.keyboard.insert_text("تغییر مستقل Master")
            editor.press("Enter")
            expect(canvas.get_by_text("تغییر مستقل Master", exact=True)).to_be_visible()
            page.locator("#btnUndo").click()
            expect(text).to_be_visible()
            page.locator("#btnRedo").click()
            expect(canvas.get_by_text("تغییر مستقل Master", exact=True)).to_be_visible()
            node_id = next(node_id for node_id, node in baseline["regions"][region_id]["nodes"].items()
                           if node["type"] == "text")
            page.locator('[data-rail="layers"]').click()
            layer = page.locator(f'[data-v4-layer="{node_id}"]')
            layer.click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی").click()
            page.get_by_label("نام لایه", exact=True).fill("لایه مستقل Master")
            page.locator("#doneElementEditor").click()
            expect(layer).to_have_text("لایه مستقل Master")
            page.get_by_role("button", name="نسخه منتشرشده", exact=True).click()
            page.get_by_role("button", name="بازگردانی نسخه 1", exact=True).click()
            page.get_by_role("button", name="جایگزینی پیش‌نویس با این نسخه", exact=True).click()
            expect(text).to_be_visible()
            template.refresh_from_db()
            self.assertEqual(template.draft, baseline)
            draft.refresh_from_db()
            self.assertEqual(draft.edit_revision, revision)
            self.assertEqual(draft.composition, baseline)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
    def test_master_gallery_installs_independent_documents_for_three_stores(self):
        from django.urls import reverse

        from apps.storefront_builder.models import MasterCompositionTemplate
        from apps.storefront_builder.services.composition_commands import transform_document

        source = Store.objects.create(name="منبع گالری", slug="master-gallery-source")
        document = transform_document(store=source, source={}, mutation={
            "type": "composition.create", "placement": "before_header",
        })
        region_id, region = next(iter(document["regions"].items()))
        cell_id = region["nodes"][region["root"]]["children"][0]
        document = transform_document(store=source, source=document, mutation={
            "type": "composition.insert", "region_id": region_id, "parent_cell_id": cell_id,
            "element_type": "text", "props": {"text": "نمونهٔ قابل نصب Master"},
        })
        template = MasterCompositionTemplate.objects.create(store=source, name="قالب مستقل", draft=document)
        release = template.releases.create(
            number=1, document=document, gallery_visible=True,
            metadata={"name": template.name, "industry": "پوشاک", "style": "مدرن"},
        )
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            page.locator("#envBtnGallery").click()
            page.locator("#galleryIndustryFilter").select_option("پوشاک")
            page.locator("#galleryStyleFilter").select_option("مدرن")
            card = page.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text=template.name)
            expect(card).to_have_count(1)
            card.scroll_into_view_if_needed()
            expect(card.frame_locator(".tpl-thumb iframe").get_by_text("نمونهٔ قابل نصب Master")).to_be_visible()
            card.get_by_role("button", name="پیش‌نمایش", exact=True).click()
            expect(page.frame_locator("#previewFrame iframe").get_by_text("نمونهٔ قابل نصب Master")).to_be_visible()
            page.locator("#btnExitPreview").click()
            card.get_by_role("button", name="شخصی‌سازی", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید اعمال به پیش‌نویس", exact=True).click()
            expect(page.frame_locator("#canvasRoot iframe").get_by_text("نمونهٔ قابل نصب Master")).to_be_visible()
            draft = layout_service.get_existing_draft(self.store)
            self.assertEqual(draft.composition, document)
            client = Client(HTTP_HOST=HOST)
            client.force_login(self.user)
            duplicate = client.post(reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk]), {
                "draft_id": draft.pk, "base_revision": draft.edit_revision, "confirm_replace": True,
            }, content_type="application/json")
            self.assertEqual(duplicate.status_code, 400)
            draft.refresh_from_db()
            self.assertEqual(draft.composition, document)
            if not page.locator("#btnSavePrivateTemplate").is_visible():
                page.locator("#btnTemplateOpsMenu").click()
            page.locator("#btnSavePrivateTemplate").click()
            page.get_by_label("نام قالب", exact=True).fill("قالب خصوصی آزمون")
            page.get_by_label("دسته‌بندی", exact=True).fill("پوشاک")
            page.get_by_role("button", name="ذخیرهٔ قالب", exact=True).click()
            modal = page.locator("#modalBody")
            private = modal.locator(".tpl-market-card").filter(has_text="قالب خصوصی آزمون")
            private.get_by_role("button", name="کپی", exact=True).click()
            copy = modal.locator(".tpl-market-card").filter(has_text="قالب خصوصی آزمون (کپی)")
            copy.get_by_role("button", name="اعمال به پیش‌نویس", exact=True).click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید اعمال به پیش‌نویس", exact=True).click()
            expect(page.frame_locator("#canvasRoot iframe").get_by_text("نمونهٔ قابل نصب Master")).to_be_visible()
        finally:
            context.close()

        for index, publish in enumerate((True, False)):
            store = Store.objects.create(
                name=f"مقصد {index}", slug=f"master-gallery-destination-{index}", status=Store.Status.ACTIVE,
                platform_code=generate_unique_platform_code(), admin_subdomain=f"master-customer-{index}",
            )
            ShopSettings.provision_for(store)
            StoreMembership.objects.create(
                store=store, user=self.user, role=StoreMembership.Role.OWNER,
                status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
            )
            layout_service.get_or_create_draft(store, user=self.user)
            host = f"{store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
            client = Client(HTTP_HOST=host)
            client.force_login(self.user)
            destination = self.browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
            try:
                destination.add_cookies([{
                    "name": "sessionid", "value": client.cookies["sessionid"].value, "domain": host, "path": "/",
                }])
                studio = destination.new_page()
                port = self.live_server_url.rsplit(":", 1)[1]
                studio.goto(f"http://{host}:{port}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
                studio.locator("#envBtnGallery").click()
                gallery_card = studio.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text=template.name)
                gallery_card.get_by_role("button", name="استفاده مستقیم" if publish else "شخصی‌سازی", exact=True).click()
                with studio.expect_navigation():
                    studio.get_by_role("button", name=(
                        "تأیید نصب و انتشار" if publish else "تأیید اعمال به پیش‌نویس"
                    ), exact=True).click()
                canvas = studio.frame_locator("#canvasRoot iframe")
                copy = canvas.get_by_text("نمونهٔ قابل نصب Master", exact=True)
                expect(copy).to_be_visible()
                if publish:
                    published = layout_service.get_or_create_layout(store).published_version
                    self.assertEqual(published.composition, document)
                else:
                    copy.dblclick()
                    editor = canvas.locator('[contenteditable="plaintext-only"]')
                    editor.press("Control+a")
                    studio.keyboard.insert_text("تغییر مستقل فروشگاه سوم")
                    editor.press("Enter")
                    expect(canvas.get_by_text("تغییر مستقل فروشگاه سوم", exact=True)).to_be_visible()
                    studio.reload()
                    expect(canvas.get_by_text("تغییر مستقل فروشگاه سوم", exact=True)).to_be_visible()
                    self.assertNotEqual(layout_service.get_existing_draft(store).composition, document)
            finally:
                destination.close()
        published.refresh_from_db()
        self.assertEqual(published.composition, document)
        release.refresh_from_db()
        template.refresh_from_db()
        self.assertEqual(release.document, document)
        self.assertEqual(template.draft, document)
        self.assertEqual(layout_service.get_existing_draft(self.store).composition, document)

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_gallery_uses_read_only_merchant_preview(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            revision = draft.edit_revision
            assets = []
            script_pattern = "**/r4_v4_adapter.js*"

            def capture_adapter(route):
                assets.append(route)

            page.route(script_pattern, capture_adapter)
            try:
                with page.expect_request(script_pattern):
                    page.reload(wait_until="commit")
                expect(page.locator("#app")).to_have_attribute("inert", "")
                self.assertEqual(len(assets), 1)
                assets.pop().continue_()
                expect(page.locator("#app")).not_to_have_attribute("inert", "")
            finally:
                for route in assets:
                    route.abort()
                page.unroute(script_pattern, capture_adapter)
            page.locator("#envBtnGallery").click()
            preview = page.locator("#galleryTemplateGrid .tpl-market-card").first.get_by_role(
                "button", name="پیش‌نمایش", exact=True
            )
            with page.expect_response(re.compile(r"/templates/[^/]+/preview/\?data=merchant")) as response:
                preview.click()
            self.assertTrue(response.value.ok)
            expect(page.locator("#previewOverlay")).to_have_class(re.compile(r"\bopen\b"))
            page.locator("#btnExitPreview").click()
            expect(preview).to_be_focused()
            draft.refresh_from_db()
            self.assertEqual(draft.edit_revision, revision)
            layout = layout_service.get_or_create_layout(self.store)
            old_version = layout.published_version_id
            direct = page.locator("#galleryTemplateGrid .tpl-market-card").first.get_by_role(
                "button", name="استفاده مستقیم", exact=True
            )
            direct.click()
            page.locator("#modalClose").click()
            layout.refresh_from_db()
            self.assertEqual(layout.published_version_id, old_version)
            direct.click()
            with page.expect_response(lambda response: response.request.method == "POST", timeout=6000) as installation:
                page.get_by_role("button", name="تأیید نصب و انتشار", exact=True).click()
            self.assertTrue(installation.value.ok, f"HTTP {installation.value.status}")
            expect(page.locator("#previewOverlay")).to_have_class(re.compile(r"\bopen\b"))
            layout.refresh_from_db()
            self.assertNotEqual(layout.published_version_id, old_version)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_keyboard_and_workspace_preferences(self):
        from apps.storefront_builder.models import StorefrontSection

        reference = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve()
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            prototype = context.new_page()
            prototype.goto(reference.as_uri())
            for studio in (prototype, page):
                studio.locator("#btnToggleTheme").click()
                studio.locator("#btnToggleLang").click()
                expect(studio.locator("html")).to_have_attribute("data-theme", "dark")
                expect(studio.locator("html")).to_have_attribute("dir", "ltr")
            prototype.locator('[data-rail="elements"]').click()
            prototype.locator('[data-element-type="text"]').click()
            reference_nodes = prototype.locator("#canvasRoot [data-node-id]")
            baseline_nodes = reference_nodes.count()
            prototype.keyboard.press("Control+d")
            expect(reference_nodes).to_have_count(baseline_nodes + 1)
            duplicate = prototype.locator("#canvasRoot .rs-selected").get_attribute("data-node-id")
            prototype.keyboard.press("Control+z")
            expect(reference_nodes).to_have_count(baseline_nodes)
            prototype.keyboard.press("Control+Shift+z")
            expect(reference_nodes).to_have_count(baseline_nodes + 1)
            prototype.locator(f'#canvasRoot [data-node-id="{duplicate}"]').click()
            prototype.keyboard.press("Delete")
            expect(reference_nodes).to_have_count(baseline_nodes)

            page.reload()
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            expect(page.locator("html")).to_have_attribute("dir", "ltr")
            page.locator("#btnToggleLang").click()
            expect(page.locator("html")).to_have_attribute("dir", "rtl")

            draft = layout_service.get_or_create_draft(self.store)
            sections = StorefrontSection.objects.filter(page__version=draft, section_key="newest_products")
            before = sections.count()
            page.locator('[data-rail="sections"]').click()
            with page.expect_navigation():
                page.get_by_role("button", name="جدیدترین محصولات + درج", exact=True).click()
            self.assertEqual(sections.count(), before + 1)
            section = sections.order_by("pk").last()

            def select_section():
                canvas = page.frame_locator("#canvasRoot iframe")
                canvas.locator(f'[data-section-id="{section.pk}"]').click()
                expect(page.locator("#selectionHud")).to_have_class(re.compile(r"\bvisible\b"))

            select_section()
            for chord, endpoint, expected in (
                ("Control+d", "/mutate/", before + 2),
                ("Control+z", "/history/", before + 1),
                ("Control+Shift+z", "/history/", before + 2),
                ("Control+z", "/history/", before + 1),
                ("Control+y", "/history/", before + 2),
            ):
                with page.expect_navigation(), page.expect_response(
                    lambda response: response.request.method == "POST" and endpoint in response.url,
                ) as reply:
                    page.keyboard.press(chord)
                self.assertTrue(reply.value.ok, reply.value.status)
                expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
                self.assertEqual(sections.count(), expected)

            select_section()
            page.keyboard.press("Delete")
            expect(page.locator("#modalBackdrop")).to_have_class(re.compile(r"\bopen\b"))
            self.assertEqual(sections.count(), before + 2)
            page.keyboard.press("Escape")
            expect(page.locator("#modalBackdrop")).not_to_have_class(re.compile(r"\bopen\b"))
            self.assertEqual(sections.count(), before + 2)
            page.keyboard.press("Escape")
            expect(page.locator("#selectionHud")).not_to_have_class(re.compile(r"\bvisible\b"))

            page.locator('[data-rail="elements"]').click()
            with page.expect_navigation():
                page.get_by_role("button", name="کانتینر", exact=True).click()
            draft.refresh_from_db()
            root = next(iter(draft.composition["regions"].values()))["root"]
            page.locator('[data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{root}"]').click()
            page.locator("#modeSimpleBtn").click()
            page.locator("#hudEdit").click()
            expect(page.get_by_label("عرض", exact=True)).to_have_count(0)
            expect(page.get_by_label("جهت چیدمان", exact=True)).to_be_visible()
            page.keyboard.press("Escape")
            page.locator("#modeProBtn").click()
            page.locator("#hudEdit").click()
            expect(page.get_by_label("عرض", exact=True)).to_be_visible()

        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_working_v4_template_views_use_reference_cards(self):
        reference = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve()
        context, working = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            prototype = context.new_page()
            prototype.goto(reference.as_uri())
            folder = os.environ.get("SFB_SCREENSHOT_DIR")
            for width in ("1440", "1024", "768", "390", "360"):
                for page in (prototype, working):
                    page.locator("#deviceSelect").select_option(width)
                    page.locator("#zoomVal").click()
                self.assertEqual(working.locator("#zoomVal").inner_text(), prototype.locator("#zoomVal").inner_text())
                self.assertEqual(working.locator("#artboardDimsText").inner_text(), width + "px")
                if folder:
                    for label, page in (("reference", prototype), ("working", working)):
                        page.mouse.move(0, 0)
                        page.evaluate("document.fonts.ready")
                        page.screenshot(path=Path(folder) / f"canvas-{width}-{label}.png", animations="disabled")
            # Merchant host hides Master switcher completely; Master cards live on independent Platform Admin host
            expect(working.locator("#envBtnMaster")).to_have_count(0)
            for label, page in (("reference", prototype), ("working", working)):
                page.locator("#envBtnGallery").click()
                card = page.locator("#galleryTemplateGrid .tpl-market-card").first
                expect(card.locator(".tpl-thumb")).to_be_visible()
                expect(card.locator(".tpl-card-body .status-pill")).to_be_visible()
                expect(card.locator(".tpl-card-actions button")).to_have_count(3)
                page.mouse.move(0, 0)
                page.evaluate("document.fonts.ready")
                if folder:
                    page.screenshot(path=Path(folder) / f"gallery-{label}.png", animations="disabled")
            from io import BytesIO

            from PIL import Image, ImageChops

            # Give the reference thumbnail the same title and palette as a
            # registry-backed gallery card. The surrounding catalogues differ.
            item = working.locator("#r4-v4-data").evaluate("(el) => JSON.parse(el.textContent).templates[0]")
            prototype.locator("#btnToggleTheme").click()
            prototype.locator("#btnToggleTheme").click()
            prototype.evaluate(
                """item => new Promise((resolve, reject) => {
                    const key = 'rastisi_final_prototype_v1';
                    const fixture = JSON.parse(localStorage.getItem(key));
                    const tpl = fixture.templates.find(t => t.status === 'published' && t.publishedDoc);
                    tpl.name = item.label;
                    tpl.publishedDoc.designSystem.colors = item.colors;
                    localStorage.setItem(key, JSON.stringify(fixture));
                    const open = indexedDB.open(key, 1);
                    open.onerror = () => reject(open.error);
                    open.onsuccess = () => {
                        const db = open.result;
                        const tx = db.transaction('documents', 'readwrite');
                        tx.objectStore('documents').put(JSON.stringify(fixture), 'snapshot');
                        tx.oncomplete = () => { db.close(); resolve(); };
                        tx.onerror = () => reject(tx.error);
                    };
                })""", item,
            )
            prototype.reload()
            vazirmatn_path = Path("apps/core/static/fonts/Vazirmatn-Variable.woff2").resolve().as_uri()
            prototype.add_style_tag(content=(
                f"@font-face{{font-family:'Vazirmatn';src:url('{vazirmatn_path}') format('woff2-variations'),"
                f"url('{vazirmatn_path}') format('woff2');font-weight:100 900;font-style:normal;font-display:swap;}}"
                ":root{--ui-font:'Vazirmatn','Segoe UI',Tahoma,sans-serif;}"
                "html,body,#app,button,input,select,textarea{font-family:var(--ui-font);}"
                "body{line-height:1.7;-webkit-font-smoothing:antialiased;}"
            ))
            prototype.evaluate("document.fonts.ready")
            working.evaluate("document.fonts.ready")
            prototype.locator("#envBtnGallery").click()
            thumbnails = []
            for label, page in (("reference", prototype), ("working", working)):
                path = Path(folder) / f"matched-gallery-thumbnail-{label}.png" if folder else None
                thumbnails.append(page.locator("#galleryTemplateGrid .tpl-thumb").first.screenshot(
                    path=path, animations="disabled"
                ))
            with Image.open(BytesIO(thumbnails[0])) as expected, Image.open(BytesIO(thumbnails[1])) as actual:
                self.assertEqual(expected.size, actual.size)
                diff = ImageChops.difference(expected.convert("RGB"), actual.convert("RGB"))
                if folder:
                    diff.save(Path(folder) / "matched-gallery-thumbnail-diff.png")
                self.assertLessEqual(max(high for _, high in diff.getextrema()), 1)
                red, green, blue = diff.split()
                changed = expected.width * expected.height - ImageChops.lighter(
                    ImageChops.lighter(red, green), blue
                ).histogram()[0]
                self.assertLessEqual(changed, 4)
            expect(working.get_by_role("button", name="شخصی‌سازی").first).to_be_enabled()
            self.assertEqual(working.evaluate("async () => (await fetch('master/')).status"), 404)
            working.locator("#btnGoToActiveStore").click()
            expect(working.locator("#viewStudio")).to_be_visible()
        finally:
            context.close()

    @override_settings(DEBUG=True)
    def test_v4_isolated_visual_preview_matches_reference(self):
        from io import BytesIO

        from PIL import Image, ImageChops

        path = "/admin-portal/storefront-builder/r4/v4-visual-preview/"
        reference = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve()
        client = Client()
        self.assertNotEqual(client.get(path, HTTP_HOST=HOST).status_code, 200)
        client.cookies["sessionid"] = self.cookie["value"]
        with override_settings(DEBUG=False):
            self.assertEqual(client.get(path, HTTP_HOST=HOST).status_code, 404)

        context, preview = self._page(1440, path, authed=True)
        try:
            response = preview.reload()
            self.assertEqual(response.body(), reference.read_bytes())
            self.assertIn("sandbox allow-scripts", response.headers["content-security-policy"])
            self.assertEqual(preview.evaluate("self.origin"), "null")
            direct = context.new_page()
            direct.goto(reference.as_uri())
            folder = os.environ.get("SFB_SCREENSHOT_DIR")
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)

            for state, ready in (
                ("customer", "#canvasRoot [data-node-id]"),
                ("master", "#viewMasterManager .tpl-market-card"),
                ("gallery", "#viewGallery .tpl-market-card"),
            ):
                shots = []
                for label, page in (("reference", direct), ("django", preview)):
                    if state != "customer":
                        page.locator("#envBtnMaster" if state == "master" else "#envBtnGallery").click()
                    page.locator(ready).first.wait_for()
                    page.mouse.move(0, 0)
                    page.evaluate("document.fonts.ready")
                    screenshot_path = str(Path(folder) / f"isolated-{state}-{label}.png") if folder else None
                    shots.append(page.screenshot(path=screenshot_path, animations="disabled"))
                with Image.open(BytesIO(shots[0])) as expected, Image.open(BytesIO(shots[1])) as actual:
                    self.assertIsNone(ImageChops.difference(expected.convert("RGB"), actual.convert("RGB")).getbbox(), state)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_v4_shared_master_comparison_fixture(self):
        import base64
        import json
        from hashlib import sha256
        from io import BytesIO
        from tempfile import TemporaryDirectory

        from PIL import Image, ImageChops

        from apps.storefront_builder.models import MasterCompositionTemplate

        def node(name, kind="container", *, props=None, styles=None, children=(), **extra):
            return {
                "id": name, "name": name, "type": kind, "props": props or {},
                "styles": styles or {"base": {}}, "layoutMode": "flex-col",
                "children": list(children), **extra,
            }

        text_style = {"base": {"fontSize": 16, "fontFamily": "Arial, sans-serif"}, "mobile": {"fontSize": 14}}
        raster = BytesIO()
        Image.new("RGB", (80, 48), "#326264").save(raster, format="PNG")
        source = "data:image/png;base64," + base64.b64encode(raster.getvalue()).decode("ascii")
        image_label = "تصویر نمونهٔ قالب"

        def assert_comparison_image(target):
            image = target.get_by_alt_text(image_label, exact=True)
            expect(image).to_be_visible()
            expect(image).to_have_js_property("naturalWidth", 80)
            expect(image).to_have_js_property("naturalHeight", 48)

        def assert_comparison_catalog(target, name):
            expect(target.get_by_text(name, exact=True)).to_be_visible()
            expect(target.get_by_text(re.compile(r"^۴۸۰[٬,]۰۰۰ تومان$"))).to_be_visible()

        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))
        draft = layout_service.get_or_create_draft(self.store)
        appearance = draft.effective_appearance_config()
        draft.appearance_config = {
            **appearance,
            "color_overrides": {**appearance.get("color_overrides", {}), "background": "#FFFFFF"},
        }
        draft.save(update_fields=["appearance_config"])
        announcement = "ارسال رایگان برای سفارش‌های امروز"
        product = Product.objects.get(store=self.store, slug="parity-0")
        product.name = "محصول نمایشی ۱"
        product.price = 480000
        product.discount_percent = 0
        product.save(update_fields=["name", "price", "discount_percent"])
        fixture = {
            "schemaVersion": "3.0-rastisi-universal-composition", "activePageId": "home",
            "designSystem": {"colors": {"text": "#123456"}, "typography": {}},
            "sharedRegions": {
                "footer": node("footer"),
                "header": node("announcement", props={"splitAxis": "col"}, styles={
                    "base": {"splitWeights": [20, 20, 60], "gap": 8},
                    "mobile": {"splitStack": True},
                }, children=[
                    node("offer", "text", props={"text": "پیشنهاد امروز"}, styles=text_style),
                    node("nested", props={"splitAxis": "row"}, styles={"base": {"splitWeights": [50, 50], "height": 120, "heightMode": "fixed"}},
                         children=[node("delivery", "text", props={"text": "ارسال"}),
                                   node("support", "text", props={"text": "پشتیبانی"})]),
                    node("message", "text", props={"text": announcement}, styles=text_style),
                ]),
            },
            "pages": [{
                "id": "home", "slug": "/", "name": "خانه",
                "headerMode": "shared", "footerMode": "hidden",
                "body": node("body", children=[
                    node("bound-product", "product_title", productSlot=0, styles=text_style),
                    node("bound-price", "product_price", productSlot=0, styles=text_style),
                    node("fixture-image", "image", props={"assetSrc": source, "alt": image_label},
                         styles={"base": {"width": 80, "height": 48}}),
                ]),
            }],
        }
        title = "قالب مقایسه V4"
        upload = {"name": "v4-comparison.json", "mimeType": "application/json",
                  "buffer": json.dumps({"name": title, "draftDoc": fixture}).encode()}
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        context, working = self._platform_page(1440, "/template-factory/studio/")
        reference = context.new_page()
        path = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve()
        expected_hash = "df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24"
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), expected_hash)
        output = os.environ.get("SFB_SCREENSHOT_DIR")
        metrics = []

        def capture(state, screenshots=None):
            if screenshots is None:
                screenshots = []
                for page in (reference, working):
                    page.mouse.move(0, 0)
                    page.evaluate("document.fonts.ready")
                    screenshots.append(page.screenshot(animations="disabled"))
            with Image.open(BytesIO(screenshots[0])) as ref, Image.open(BytesIO(screenshots[1])) as actual:
                self.assertEqual(ref.size, actual.size)
                ref, actual = ref.convert("RGB"), actual.convert("RGB")
                diff = ImageChops.difference(ref, actual)
                mask = ImageChops.lighter(ImageChops.lighter(*diff.split()[:2]), diff.getchannel("B"))
                metrics.append(f"{state}: {ref.width * ref.height - mask.histogram()[0]} / {ref.width * ref.height}")
                if output:
                    folder = Path(output)
                    folder.mkdir(parents=True, exist_ok=True)
                    for label, image in (("reference", ref), ("r4", actual), ("diff", diff),
                                         ("overlay", Image.blend(ref, actual, 0.5))):
                        image.save(folder / f"shared-master-{state}-{label}.png")

        def capture_previews(scope, product_name):
            for preview_width in ("1024", "390"):
                for page in (reference, working):
                    device = page.locator(f'#previewOverlay [data-prev-w="{preview_width}"]')
                    device.click()
                    expect(device).to_have_class("active")
                    expect(page.locator("#previewFrame")).to_have_css("width", f"{preview_width}px")
                for target in (reference.locator("#previewFrame"), working.frame_locator("#previewFrame iframe")):
                    assert_comparison_catalog(target, product_name)
                    assert_comparison_image(target)
                expect(reference.locator("#toastStack .toast")).to_have_count(0)
                capture(f"{scope}-preview-{preview_width}")

        try:
            reference.goto(path.as_uri())
            working.wait_for_selector("#viewMasterManager.active")
            for page in (reference, working):
                if page is reference:
                    page.locator("#envBtnMaster").click()
                with page.expect_file_chooser() as picker:
                    page.locator("#btnImportTemplateJson").click()
                picker.value.set_files(upload)
                if page is working:
                    page.get_by_role("button", name="وارد کردن قالب", exact=True).click()
                card = page.locator("#masterTemplateGrid .tpl-market-card").filter(has_text=title)
                card.get_by_role("button", name="ویرایش Draft", exact=True).click()
                expect(page.locator("#viewStudio")).to_be_visible()
                page.locator('[data-rail="layers"]').click()

            expect(reference.locator("#toastStack .toast")).to_have_count(0)
            for page in (reference, working):
                self.assertEqual(page.locator("html").evaluate("el => getComputedStyle(el).direction"), "rtl")
            design = MasterCompositionTemplate.objects.get(library=MasterCompositionTemplate.Library.PLATFORM, name=title).draft
            header = next(region for region in design["regions"].values() if region["placement"] == "shared_header")
            root = header["nodes"][header["root"]]
            self.assertEqual([track["weight"] for track in root["layout"]["tracks"]], [2000, 2000, 6000])
            self.assertEqual(root["overrides"]["mobile"]["layout"]["axis"], "block")
            nested = next(node for node in header["nodes"].values() if node.get("name") == "nested")
            self.assertEqual(nested["layout"]["axis"], "block")
            self.assertEqual(len(nested["layout"]["tracks"]), 2)
            canvas = working.frame_locator("#canvasRoot iframe")
            expect(canvas.locator("body")).to_have_css("margin", "0px")
            for width in ("1440", "1024", "768", "390", "360"):
                for page in (reference, working):
                    page.locator("#deviceSelect").select_option(width)
                    expect(page.locator("#deviceSelect")).to_have_value(width)
                working.locator("#zoomVal").click()
                zoom = working.locator("#zoomVal").inner_text()
                reference.locator("#zoomVal").click()
                expect(reference.locator("#zoomVal")).to_have_text(zoom)
                reference.wait_for_function(
                    "width => document.querySelector('#artboardWrapper').offsetWidth === width", arg=int(width),
                )
                working.wait_for_function(
                    "width => document.querySelector('#canvasRoot iframe').contentWindow.innerWidth === width",
                    arg=int(width),
                )
                assert_comparison_catalog(reference.locator("#canvasRoot"), product.name)
                expect(canvas.locator('[data-unresolved-product-slot="0"]').first).to_be_visible()
                for target in (reference.locator("#canvasRoot"), canvas.locator("body")):
                    assert_comparison_image(target)
                    expect(target.get_by_text(announcement, exact=True)).to_have_css(
                        "font-size", "14px" if int(width) <= 480 else "16px",
                    )
                reference.locator("#canvasRoot").get_by_text(announcement, exact=True).click()
                canvas.get_by_text(announcement, exact=True).click()
                expect(reference.locator("#canvasRoot .rs-selected")).to_have_text(announcement)
                expect(canvas.locator(".rs-selected")).to_have_text(announcement)
                expect(working.locator("#hudTag")).to_have_text(reference.locator("#hudTag").inner_text())
                capture(f"{width}-selected")
            for page in (reference, working):
                page.locator("#hudEdit").click()
                expect(page.locator("#elementEditor")).to_be_visible()
            capture("360-text-inspector")
            for page in (reference, working):
                page.locator("#closeElementEditor").click()
            reference.locator("#leftPanelBody").get_by_text("announcement", exact=True).click()
            working.locator(f'[data-v4-layer="{header["root"]}"]').click()
            for page in (reference, working):
                page.locator("#hudLayout").click()
                expect(page.locator("#modalBody .v4-layout-options button")).to_have_count(6)
            capture("360-announcement-layout")
            for page in (reference, working):
                page.locator("#modalClose").click()

            customer_product = Product.objects.get(store=self.store, slug="parity-1")
            customer_product.name = "شمع کهربا و وانیل لِلفی"
            customer_product.price = 480000
            customer_product.save(update_fields=["name", "price"])
            reference.locator("#btnSavePublicTemplate").click()
            reference.get_by_role("button", name="انتشار نسخه جدید", exact=True).click()
            working.locator("#btnSavePublicTemplate").click()
            with working.expect_navigation():
                working.get_by_role("button", name="تأیید انتشار نسخه", exact=True).click()
            working.goto(f"{self.base}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
            gp.settle(working)
            for page in (reference, working):
                page.locator("#envBtnGallery" if page is reference else "#ctxGoGal").click()
                gallery = page.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text=title)
                gallery.get_by_role("button", name="پیش‌نمایش", exact=True).click()
                if page is working:
                    page.locator("#modalBody select").select_option(str(customer_product.pk))
                    page.get_by_role("button", name="پیش‌نمایش قالب", exact=True).click()
            capture_previews("gallery", customer_product.name)
            for page in (reference, working):
                page.locator("#btnExitPreview").click()
                gallery = page.locator("#galleryTemplateGrid .tpl-market-card").filter(has_text=title)
                if page is reference:
                    page.once("dialog", lambda dialog: dialog.accept())
                gallery.get_by_role("button", name="شخصی‌سازی", exact=True).click()
                if page is working:
                    page.locator("#modalBody select").select_option(str(customer_product.pk))
                    with page.expect_navigation():
                        page.get_by_role("button", name="تأیید اعمال به پیش‌نویس", exact=True).click()
                page.locator('[data-rail="layers"]').click()
                page.locator("#deviceSelect").select_option("1024")
                page.locator("#zoomVal").click()
            expect(reference.locator("#zoomVal")).to_have_text(working.locator("#zoomVal").inner_text())
            for page, target in ((reference, reference.locator("#canvasRoot")), (working, canvas.locator("body"))):
                assert_comparison_catalog(target, customer_product.name)
                assert_comparison_image(target)
                page.locator("#leftPanelBody").get_by_text("message", exact=True).click()
                expect(target.locator(".rs-selected")).to_have_text(announcement)
            expect(reference.locator("#toastStack .toast")).to_have_count(0)
            attribution = "ساخته شده توسط راستی سی"
            expect(canvas.get_by_text(attribution, exact=True)).to_have_count(0)
            expect(canvas.locator("body")).to_have_css("background-color", "rgb(255, 255, 255)")
            capture("customer-1024-selected")
            working.locator("#modeProBtn").click()
            for page in (reference, working):
                expect(page.locator("#artboardFrame")).to_have_css("min-height", "700px")
                page.locator("#btnToggleGrid").click()
                grid = page.locator("#gridOverlay")
                expect(grid).to_be_visible()
                expect(grid).to_have_css("pointer-events", "none")
                expect(grid.locator(".grid-overlay-col")).to_have_count(12)
                self.assertEqual(grid.evaluate("element => element.offsetHeight"), 700)
            self.assertEqual(canvas.locator("body").evaluate("element => element.ownerDocument.defaultView.innerHeight"), 700)
            capture("customer-1024-grid")
            for page in (reference, working):
                page.locator("#btnToggleGrid").click()
            body = canvas.locator("body")
            body.evaluate("""element => {
                const probe = element.ownerDocument.createElement('div');
                probe.id = 'artboard-height-probe';
                probe.style.height = '1100px';
                element.append(probe);
            }""")
            working.locator("#zoomVal").click()
            self.assertGreaterEqual(working.locator("#artboardFrame").evaluate("element => element.offsetHeight"), 1100)
            canvas.locator("#artboard-height-probe").evaluate("element => element.remove()")
            working.locator("#zoomVal").click()
            expect(working.locator("#artboardFrame")).to_have_css("height", "700px")
            drag_screenshots = []
            for page, handle, leading in (
                (reference, reference.locator("#artboardFrame .v4-boundary.col").first,
                 reference.locator("#canvasRoot [data-node-id=offer]")),
                (working, canvas.locator('[data-v4-track-handle][data-axis="inline"]').first,
                 canvas.get_by_text("پیشنهاد امروز", exact=True).locator("xpath=ancestor::div[contains(@class, 'sfb-composition-cell')][1]")),
            ):
                expect(handle.locator("span")).to_have_text("20% ↔ 20%")
                handle.scroll_into_view_if_needed()
                box = handle.bounding_box()
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                initial_width = leading.bounding_box()["width"]
                page.mouse.move(x, y)
                page.mouse.down()
                try:
                    page.mouse.move(x + 40, y, steps=4)
                    self.assertLess(leading.bounding_box()["width"], initial_width)
                    expect(handle.locator("span")).to_have_text("16% ↔ 24%")
                    drag_screenshots.append(page.screenshot(animations="disabled"))
                    page.mouse.move(x + 170, y, steps=4)
                    expect(handle.locator("span")).to_have_text("5% ↔ 35%")
                finally:
                    page.mouse.move(x, y, steps=4)
                    page.mouse.up()
            capture("customer-1024-held-boundary", drag_screenshots)
            nested_shots = []
            for page, handle, first, second in (
                (reference, reference.locator("#artboardFrame .v4-boundary.row"),
                 reference.locator("#canvasRoot [data-node-id=delivery]"),
                 reference.locator("#canvasRoot [data-node-id=support]")),
                (working, canvas.locator('[data-v4-track-handle][data-axis="block"]'),
                 canvas.get_by_text("ارسال", exact=True).locator("xpath=ancestor::div[contains(@class, 'sfb-composition-cell')][1]"),
                 canvas.get_by_text("پشتیبانی", exact=True).locator("xpath=ancestor::div[contains(@class, 'sfb-composition-cell')][1]")),
            ):
                page.locator("#leftPanelBody").get_by_text("nested", exact=True).click()
                expect(handle.locator("span")).to_have_text("50% ↔ 50%")
                handle.scroll_into_view_if_needed()
                box, leading, trailing = handle.bounding_box(), first.bounding_box(), second.bounding_box()
                overlap_start = max(leading["x"], trailing["x"])
                overlap_end = min(leading["x"] + leading["width"], trailing["x"] + trailing["width"])
                self.assertAlmostEqual(box["x"], overlap_start, delta=1)
                self.assertAlmostEqual(box["width"], overlap_end - overlap_start, delta=1)
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                self.assertAlmostEqual(y, (leading["y"] + leading["height"] + trailing["y"]) / 2, delta=1)
                page.mouse.move(x, y)
                page.mouse.down()
                try:
                    page.mouse.move(x, y + (leading["height"] + trailing["height"]) / 10, steps=4)
                    expect(handle.locator("span")).to_have_text("60% ↔ 40%")
                    self.assertGreater(first.bounding_box()["height"], leading["height"])
                    nested_shots.append(page.screenshot(animations="disabled"))
                finally:
                    page.mouse.move(x, y, steps=4)
                    page.mouse.up()
                page.locator("#leftPanelBody").get_by_text("message", exact=True).click()
            capture("customer-1024-held-nested-row", nested_shots)
            for page in (reference, working):
                page.locator("#hudEdit").click()
                expect(page.locator("#elementEditor")).to_be_visible()
            capture("customer-1024-text-inspector")
            for page in (reference, working):
                page.locator("#closeElementEditor").click()
                page.locator("#leftPanelBody").get_by_text("announcement" if page is reference else "سربرگ", exact=True).click()
                page.locator("#hudLayout").click()
                expect(page.locator("#modalBody .v4-layout-options button")).to_have_count(6)
            capture("customer-1024-announcement-layout")
            for page in (reference, working):
                page.locator("#modalClose").click()
            for width in ("1440", "768", "390", "360"):
                for page in (reference, working):
                    page.locator("#deviceSelect").select_option(width)
                    page.locator("#zoomVal").click()
                expect(reference.locator("#zoomVal")).to_have_text(working.locator("#zoomVal").inner_text())
                reference.wait_for_function(
                    "width => document.querySelector('#artboardWrapper').offsetWidth === width", arg=int(width),
                )
                working.wait_for_function(
                    "width => document.querySelector('#canvasRoot iframe').contentWindow.innerWidth === width",
                    arg=int(width),
                )
                for page in (reference, working):
                    expect(page.locator("#artboardDimsText")).to_have_text(width + "px")
                    caption = page.locator("#artboardDimsText").locator("..").bounding_box()
                    artboard = page.locator("#artboardFrame").bounding_box()
                    self.assertAlmostEqual(caption["x"] + caption["width"], artboard["x"] + artboard["width"], delta=1)
                for page, target in ((reference, reference.locator("#canvasRoot")), (working, canvas.locator("body"))):
                    expect(target.get_by_text(announcement, exact=True)).to_have_css(
                        "font-size", "14px" if int(width) <= 480 else "16px",
                    )
                    page.locator("#leftPanelBody").get_by_text("message", exact=True).click()
                    expect(target.locator(".rs-selected")).to_have_text(announcement)
                capture(f"customer-{width}-selected")
            for page in (reference, working):
                page.locator("#btnStudioPreview").click()
                expect(page.locator("#previewOverlay")).to_be_visible()
            capture_previews("customer-draft", customer_product.name)
            expect(working.frame_locator("#previewFrame iframe").get_by_text(attribution, exact=True)).to_be_visible()
            for page in (reference, working):
                page.locator("#btnExitPreview").click()
                page.locator("#btnCustomerPublish").click()
                if page is reference:
                    page.get_by_role("button", name="انتشار نسخه محلی", exact=True).click()
                    page.locator("#finalPublishedPreview").click()
                else:
                    with page.expect_navigation():
                        page.get_by_role("button", name="تأیید انتشار", exact=True).click()
                    versions = page.get_by_role("button", name="نسخه منتشرشده", exact=True)
                    versions.click()
                    page.get_by_role("button", name="پیش‌نمایش نسخه منتشرشده", exact=True).click()
                expect(page.locator("#previewOverlay")).to_be_visible()
            capture_previews("customer-published", customer_product.name)
            expect(working.frame_locator("#previewFrame iframe").get_by_text(attribution, exact=True)).to_be_visible()
            working.locator("#btnExitPreview").click()
            expect(versions).to_be_focused()
            if output:
                (Path(output) / "shared-master-metrics.txt").write_text("\n".join(metrics) + "\n", encoding="utf-8")
        finally:
            context.close()

    @unittest.skipUnless(os.environ.get("SFB_SCREENSHOT_DIR"), "requires a visual evidence directory")
    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_v4_visual_baseline_capture(self):
        """Collect diagnostic pixels before the fixture and state adapters exist."""
        from hashlib import sha256
        from io import BytesIO

        from PIL import Image, ImageChops

        output = Path(os.environ["SFB_SCREENSHOT_DIR"])
        output.mkdir(parents=True, exist_ok=True)
        reference = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html").resolve()
        contract = reference.with_name("STUDIO_V4_VISUAL_ACCEPTANCE.md")
        digest = sha256(reference.read_bytes()).hexdigest()
        self.assertIn(digest, contract.read_text(encoding="utf-8"))

        context, r4 = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        metrics = ["# V4 visual baseline", "", f"Reference SHA-256: `{digest}`", "",
                   "Chromium 1440×900, device scale 1, Persian RTL, both layers panels closed,",
                   "selection cleared and zoom aligned. Storefront data differ. Whole-frame pixel",
                   "counts diagnose differences and do not close any acceptance item.", "",
                   "| State | Nonmatching pixels | Total pixels |", "| --- | ---: | ---: |"]
        def capture_pair(state, description):
            v4_png = v4.screenshot(animations="disabled")
            r4_png = r4.screenshot(animations="disabled")
            (output / f"{state}-v4.png").write_bytes(v4_png)
            (output / f"{state}-r4.png").write_bytes(r4_png)
            with Image.open(BytesIO(v4_png)) as left, Image.open(BytesIO(r4_png)) as right:
                self.assertEqual(left.size, right.size)
                reference_pixels = left.convert("RGB")
                studio_pixels = right.convert("RGB")
                Image.blend(reference_pixels, studio_pixels, 0.5).save(output / f"{state}-overlay.png")
                diff = ImageChops.difference(reference_pixels, studio_pixels)
                red, green, blue = diff.split()
                mask = ImageChops.lighter(ImageChops.lighter(red, green), blue)
                total = left.width * left.height
                changed = total - mask.histogram()[0]
                diff.save(output / f"{state}-diff.png")
                metrics.append(f"| {description} | {changed} | {total} |")

        try:
            v4 = context.new_page()
            v4.goto(reference.as_uri(), wait_until="load")
            v4.locator("#canvasRoot [data-node-id]").first.wait_for()
            v4.locator("#hudClose").click()
            v4.locator(".hud-toolbar").wait_for(state="hidden")
            v4.locator("#btnCloseLeft").click()
            self.assertEqual(v4.locator(".hud-toolbar.is-visible").count(), 0)
            # The live V4 panel can already be collapsed. The reference's
            # hard-coded close ID is not a reliable selector for the live shell.
            live_panel = r4.locator("#leftPanel")
            expect(live_panel).to_have_count(1)
            if not re.search(r"\bcollapsed\b", live_panel.get_attribute("class") or ""):
                close = r4.locator('#btnCloseLeft')
                expect(close).to_have_count(1)
                close.click()
            expect(live_panel).to_have_class(re.compile(r"\bcollapsed\b"))
            for device, width in (
                ("desktop", "1440"), ("laptop", "1024"), ("tablet", "768"),
                ("mobile", "390"), ("compact", "360"),
            ):
                v4.locator("#deviceSelect").select_option(width)
                r4.locator("#deviceSelect").select_option(width)
                v4.wait_for_function(
                    "width => document.querySelector('#artboardWrapper').offsetWidth === width", arg=int(width)
                )
                r4.wait_for_function(
                    "width => document.querySelector('#canvasRoot iframe').contentWindow.innerWidth === width", arg=int(width)
                )
                v4.locator("#zoomVal").click()
                r4.locator("#zoomVal").click()
                zoom = int(v4.locator("#zoomVal").inner_text().removesuffix("%"))
                self.assertEqual(r4.locator("#zoomVal").inner_text(), v4.locator("#zoomVal").inner_text())
                self.assertEqual(r4.locator("#artboardDimsText").inner_text(), v4.locator("#artboardDimsText").inner_text())
                self.assertEqual(r4.locator("#dragHintLabel").inner_text(), v4.locator("#dragHintLabel").inner_text())
                capture_pair(width, f"Customer {width} ({zoom}%)")

            self.assertEqual(r4.locator("#envBtnMaster").count(), 0)
            v4.locator("#envBtnGallery").click()
            v4.locator("#viewGallery .tpl-market-card").first.wait_for()
            r4.locator("#envBtnGallery").click()
            r4.locator("#galleryTemplateGrid .tpl-market-card").first.wait_for()
            capture_pair("gallery", "Gallery (different catalog and capabilities)")
            r4.locator("#btnGoToActiveStore").click()

            # Master visual comparison runs on the independent Platform Admin host
            self.user.is_superuser = True
            self.user.save(update_fields=["is_superuser"])
            context.add_cookies([self._platform_cookie()])
            v4.locator("#envBtnMaster").click()
            v4.locator("#viewMasterManager .tpl-market-card").first.wait_for()
            master_r4 = context.new_page()
            master_r4.goto(f"{self.platform_base}/template-factory/studio/", wait_until="networkidle")
            gp.settle(master_r4)
            master_r4.locator("#viewMasterManager.active").wait_for()
            v4.mouse.move(0, 0)
            master_r4.mouse.move(0, 0)
            v4.evaluate("document.fonts.ready")
            master_r4.evaluate("document.fonts.ready")
            m_ref_png = output / "master-reference.png"
            m_r4_png = output / "master-r4.png"
            v4.screenshot(path=str(m_ref_png), animations="disabled")
            master_r4.screenshot(path=str(m_r4_png), animations="disabled")
            with Image.open(m_ref_png) as left, Image.open(m_r4_png) as right:
                self.assertEqual(left.size, right.size)
                left_rgb, right_rgb = left.convert("RGB"), right.convert("RGB")
                diff = ImageChops.difference(left_rgb, right_rgb)
                red, green, blue = diff.split()
                mask = ImageChops.lighter(ImageChops.lighter(red, green), blue)
                total = left.width * left.height
                changed = total - mask.histogram()[0]
                diff.save(output / "master-diff.png")
                metrics.append(f"| Master (independent platform host) | {changed} | {total} |")
            master_r4.close()
            (output / "metrics.md").write_text("\n".join(metrics) + "\n", encoding="utf-8")
        finally:
            context.close()


    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_stage2_audit_defects_layers_dnd_inspector_override_and_store_data(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            # DEF-01: Read-only Store Data rail is enabled and shows real store catalog products
            store_data_btn = page.locator('.rail [data-rail="store_data"]')
            expect(store_data_btn).to_be_enabled()
            store_data_btn.click()
            expect(page.locator("#leftPanelBody")).to_contain_text("فقط‌خواندنی")
            expect(page.locator("#leftPanelBody input")).to_have_count(0)

            # DEF-06: Gallery preview exposes #btnPreviewAction
            page.locator("#envBtnGallery").click()
            page.locator("#galleryTemplateGrid .tpl-market-card").first.wait_for()
            page.locator('#galleryTemplateGrid .tpl-market-card button:has-text("پیش‌نمایش")').first.click()
            expect(page.locator("#previewOverlay")).to_have_class(re.compile(r"\bopen\b"))
            expect(page.locator("#btnPreviewAction")).to_be_visible()
            page.locator("#btnExitPreview").click()
            page.locator("#envBtnCustomer").click()

            # Insert root container + social_link + nested container + text
            page.locator('.rail [data-rail="elements"]').click()
            page.locator('[data-element-type="container"]').click()
            page.wait_for_load_state("networkidle")
            page.locator('.rail [data-rail="layers"]').click()
            cell_layer = page.locator('[data-v4-layer]').nth(1)
            cell_layer.click()
            page.locator('.rail [data-rail="elements"]').click()
            page.locator('[data-element-type="social_link"]').click()
            page.wait_for_load_state("networkidle")

            # DEF-05: social_link platform dropdown + internal page link mode
            page.locator('.rail [data-rail="layers"]').click()
            social_layer = page.locator('[data-v4-layer]', has_text="پیوند اجتماعی").first
            social_layer.click()
            page.locator("#hudEdit").click()
            expect(page.locator("#elementEditor")).to_have_class(re.compile(r"\bopen\b"))
            page.get_by_label("شبکه اجتماعی").select_option("instagram")
            expect(page.get_by_label("آیکون همراه لینک")).to_have_value("instagram")
            page.get_by_label("نوع مقصد پیوند").select_option("internal_path")
            expect(page.get_by_label("صفحه داخلی مقصد")).to_be_visible()
            page.locator("#doneElementEditor").click()
            page.wait_for_timeout(400)

            # DEF-06: #btnToggleRight toggles rightPanel collapsed state
            page.evaluate("document.getElementById('btnToggleRight').click()")
            expect(page.locator("#rightPanel")).to_have_class(re.compile(r"\bcollapsed\b"))
            page.evaluate("document.getElementById('btnToggleRight').click()")
            expect(page.locator("#rightPanel")).not_to_have_class(re.compile(r"\bcollapsed\b"))

            # DEF-03: Mobile breakpoint override + one-click reset button
            page.locator("#deviceSelect").select_option("390")
            page.locator('.rail [data-rail="layers"]').click()
            page.locator('[data-v4-layer]', has_text="پیوند اجتماعی").first.click()
            page.locator("#hudEdit").wait_for(state="visible")
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.locator("#elementEditor input[type=number] >> visible=true").first.fill("18")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            page.locator("#hudEdit").wait_for(state="visible")
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی").click()
            reset_btn = page.locator('[data-v4-reset-override="1"]')
            expect(reset_btn).to_be_visible()
            reset_btn.click()
            expect(page.locator("#elementEditor")).not_to_have_class(re.compile(r"\bopen\b"))
            page.locator("#hudEdit").wait_for(state="visible")
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی").click()
            expect(page.locator('[data-v4-reset-override="1"]')).to_have_count(0)
            page.locator("#closeElementEditor").click()
            page.locator("#deviceSelect").select_option("1440")

            # DEF-15: Layers tree rows are draggable
            page.locator('.rail [data-rail="layers"]').click()
            expect(page.locator('[data-v4-layer-draggable="1"]').first).to_have_attribute("draggable", "true")
        finally:
            context.close()


    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_stage2_e2e_inspector_reparent_design_system_delete_and_publish(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            # 1. Build root container -> nested container -> text
            page.locator('.rail [data-rail="elements"]').click()
            page.locator('[data-element-type="container"]').click()
            page.wait_for_load_state("networkidle")
            page.locator('.rail [data-rail="layers"]').click()
            root_cell = page.locator('[data-v4-layer]').nth(1)
            root_cell_id = root_cell.get_attribute("data-v4-layer")
            root_cell.click()
            page.locator('.rail [data-rail="elements"]').click()
            page.locator('[data-element-type="container"]').click()
            page.wait_for_load_state("networkidle")
            page.locator('.rail [data-rail="layers"]').click()
            nested_cell = page.locator('[data-v4-layer]').nth(3)
            nested_cell.click()
            page.locator('.rail [data-rail="elements"]').click()
            page.locator('[data-element-type="text"]').click()
            page.wait_for_load_state("networkidle")

            # 2. DEF-04: Lift Out of Parent moves text from nested cell to root cell
            page.locator('.rail [data-rail="layers"]').click()
            text_layer = page.locator('[data-v4-layer]', has_text="متن جدید").first
            text_id = text_layer.get_attribute("data-v4-layer")
            text_layer.click()
            page.locator("#hudEdit").wait_for(state="visible")
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی").click()
            lift_btn = page.get_by_role("button", name="بیرون آوردن از والد")
            expect(lift_btn).to_be_visible()
            lift_btn.click()
            page.wait_for_load_state("networkidle")
            # Verify persisted parent in server draft
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            regions = draft.composition["regions"]
            region = next(iter(regions.values()))
            self.assertIn(text_id, region["nodes"][root_cell_id]["children"])

            # 3. Design System rail color token persistence
            page.locator('.rail [data-rail="design_system"]').click()
            color_input = page.locator('#leftPanelBody input[type="color"]').first
            expect(color_input).to_be_visible()
            color_input.fill("#123456")
            color_input.dispatch_event("change")
            page.wait_for_load_state("networkidle")
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            self.assertIn("#123456", draft.composition.get("design_system", {}).get("colors", {}).values())

            # 4. Delete confirmation -> Cancel -> Confirm -> Undo -> Redo
            page.locator('.rail [data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{text_id}"]').click()
            page.locator("#hudDelete").wait_for(state="visible")
            page.locator("#hudDelete").click()
            expect(page.locator("#modalBackdrop")).to_have_class(re.compile(r"\bopen\b"))
            page.locator("#modalClose").click()
            expect(page.locator(f'[data-v4-layer="{text_id}"]')).to_have_count(1)
            page.locator("#hudDelete").click()
            page.get_by_role("button", name="حذف از پیش‌نویس").click()
            page.wait_for_load_state("networkidle")
            expect(page.locator(f'[data-v4-layer="{text_id}"]')).to_have_count(0)
            page.locator("#btnUndo").click()
            page.wait_for_load_state("networkidle")
            expect(page.locator(f'[data-v4-layer="{text_id}"]')).to_have_count(1)
            page.locator("#btnRedo").click()
            page.wait_for_load_state("networkidle")
            expect(page.locator(f'[data-v4-layer="{text_id}"]')).to_have_count(0)

            # 5. Customer Publish + Published Snapshot Overlay
            page.locator("#btnCustomerPublish").click()
            page.get_by_role("button", name="تأیید انتشار").click()
            page.wait_for_load_state("networkidle")
            draft.layout.refresh_from_db()
            self.assertIsNotNone(draft.layout.published_version)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_stage2_e2e_master_back_pubnote_and_customer_upgrade_banner(self):
        self.user.is_staff = True
        self.user.is_superuser = True
        self.user.save(update_fields=["is_staff", "is_superuser"])
        context, page = self._platform_page(1440, "/template-factory/studio/")
        try:
            # 1. Create Master template from scratch on Platform Admin host
            page.locator("#envBtnMaster").click()
            page.locator("#btnNewTplScratch").click()
            page.locator("#modalBody input").first.fill("E2E Upgrade Master")
            page.get_by_role("button", name="ذخیرهٔ قالب").click()
            page.wait_for_timeout(500)
            card = page.locator("#masterTemplateGrid .tpl-market-card", has_text="E2E Upgrade Master").first
            card.wait_for(state="visible")
            card.get_by_role("button", name="ویرایش Draft").click()
            page.wait_for_load_state("networkidle")

            # 2. DEF-08: #ctxBackM returns directly to Master Manager
            expect(page.locator("#ctxBackM")).to_be_visible()
            page.locator("#ctxBackM").click()
            expect(page.locator("#viewMasterManager")).to_have_class(re.compile(r"\bactive\b"))
            page.locator("#masterTemplateGrid .tpl-market-card", has_text="E2E Upgrade Master").first.get_by_role("button", name="ویرایش Draft").click()
            page.wait_for_load_state("networkidle")

            # 3. Edit Master draft (add a container so document is non-empty) and publish v1 with #pubVerInp
            page.locator('.rail [data-rail="elements"]').click()
            page.locator('[data-element-type="container"]').click()
            page.wait_for_load_state("networkidle")
            page.locator('.rail [data-rail="layers"]').click()
            page.locator('[data-v4-layer]').first.click()
            page.locator("#hudLayout").wait_for(state="visible")
            page.locator("#hudLayout").click()
            page.get_by_role("button", name="قرار دادن در ابتدای صفحهٔ اصلی").click()
            page.wait_for_load_state("networkidle")
            page.locator("#btnSavePublicTemplate").click()
            expect(page.locator("#pubVerInp")).to_be_visible()
            page.locator("#pubVerInp").fill("v1 initial release")
            page.get_by_role("button", name="تأیید انتشار نسخه").click()
            page.wait_for_load_state("networkidle")

            # 4. Open Merchant Customer Studio and install v1 from Gallery
            merchant_page = context.new_page()
            merchant_page.on("pageerror", lambda e: self.errors.append(str(e)))
            merchant_page.goto(f"{self.base}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
            gp.settle(merchant_page)
            merchant_page.locator("#envBtnGallery").click()
            gcard = merchant_page.locator("#galleryTemplateGrid .tpl-market-card", has_text="E2E Upgrade Master").first
            gcard.wait_for(state="visible")
            gcard.get_by_role("button", name="شخصی‌سازی").click()
            merchant_page.get_by_role("button", name="تأیید اعمال به پیش‌نویس").click()
            merchant_page.wait_for_load_state("networkidle")

            # 5. Publish v2 on the Master template via Platform Admin Master Manager card
            page.locator("#envBtnMaster").click()
            mcard = page.locator("#masterTemplateGrid .tpl-market-card", has_text="E2E Upgrade Master").first
            mcard.wait_for(state="visible")
            mcard.get_by_role("button", name="انتشار نسخه").click()
            page.get_by_role("button", name="تأیید انتشار نسخه").click()
            page.wait_for_timeout(500)

            # 6. DEF-07: Reload Customer Studio and verify #ctxApplyUp upgrades to v2
            page = merchant_page
            page.reload(wait_until="networkidle")
            expect(page.locator("#ctxApplyUp")).to_be_visible()
            expect(page.locator("#ctxApplyUp")).to_contain_text("v2")
            page.locator("#ctxApplyUp").click()
            with page.expect_navigation(wait_until="networkidle"):
                page.get_by_role("button", name="تأیید به‌روزرسانی قالب").click()
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            self.assertEqual(draft.template_provenance["master_release"]["number"], 2)
        finally:
            context.close()


    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_stage2_all_29_elements_inspector_validation_responsive_and_publish(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from apps.content.models import MediaAsset
        simple = Product.objects.get(store=self.store, slug="parity-0")
        image_path = Path("tools/rasti_preview/fixtures/heritage-hero.png").resolve()
        MediaAsset.objects.create(store=self.store, image=SimpleUploadedFile("base.png", image_path.read_bytes()))
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            # 1. Create root container placed in before_header
            page.locator('.rail [data-rail="elements"]').click()
            page.locator('[data-element-type="container"]').click()
            page.wait_for_load_state("networkidle")
            page.locator('.rail [data-rail="layers"]').click()
            root_layer = page.locator('[data-v4-layer]').first
            root_id = root_layer.get_attribute("data-v4-layer")
            root_layer.click()
            page.locator("#hudLayout").click()
            with page.expect_navigation(wait_until="networkidle"):
                page.get_by_role("button", name="قرار دادن پیش از هدر").click()

            # Bind product on root container
            page.locator('.rail [data-rail="layers"]').click()
            page.locator(f'[data-v4-layer="{root_id}"]').click()
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="عمومی").click()
            page.get_by_label("اتصال به محصول", exact=True).select_option(str(simple.pk))
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")

            # 2. Insert all remaining 28 V4 element types inside root cell
            all_28 = [
                "frame", "group", "section", "menu",
                "heading", "text", "image", "icon", "divider", "spacer", "shape",
                "logo", "link", "social_link", "button", "menu_item", "search", "account", "cart",
                "product_image", "product_title", "product_price", "product_old_price",
                "product_discount", "product_stock", "product_variants", "add_to_cart", "wishlist",
            ]
            for kind in all_28:
                page.locator('.rail [data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{root_id}"]').click()
                page.locator('.rail [data-rail="elements"]').click()
                if kind == "image":
                    page.locator(f'#leftPanelBody [data-element-type="{kind}"]').click()
                    page.locator("#modalBody select").first.select_option(index=1)
                    with page.expect_navigation(wait_until="networkidle"):
                        page.get_by_role("button", name="درج تصویر انتخاب‌شده", exact=True).click()
                else:
                    with page.expect_navigation(wait_until="networkidle"):
                        page.locator(f'#leftPanelBody [data-element-type="{kind}"]').click()

            # 3. Verify Inspector for heading (level + text + invalid font size rejection + valid mobile override + undo/redo)
            page.locator('.rail [data-rail="layers"]').click()
            page.locator('[data-v4-layer]', has_text="عنوان جدید").first.click()
            page.locator("#hudEdit").wait_for(state="visible")
            page.locator("#hudEdit").click()
            expect(page.locator("#elementEditor")).to_have_class(re.compile(r"\bopen\b"))
            expect(page.get_by_label("سطح عنوان")).to_have_value("h2")
            page.get_by_label("سطح عنوان").select_option("h1")
            page.locator("#elementEditor .field-col", has_text="متن").locator("input, textarea >> visible=true").first.fill("تیتر تاییدشده ۲۹ عنصر")
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            font_input = page.locator("#elementEditor input[type=number] >> visible=true").first
            font_input.fill("999")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#elementEditor")).to_have_class(re.compile(r"\bopen\b"))
            font_input.fill("24")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")

            # Mobile responsive override on heading + reopen persistence
            page.locator("#deviceSelect").select_option("390")
            page.locator('.rail [data-rail="layers"]').click()
            page.locator('[data-v4-layer]', has_text="تیتر تاییدشده ۲۹ عنصر").first.click()
            page.locator("#hudEdit").wait_for(state="visible")
            page.locator("#hudEdit").click()
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.locator("#elementEditor input[type=number] >> visible=true").first.fill("16")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            page.locator("#deviceSelect").select_option("1440")

            # 4. Media upload + replacement + alt + object_fit on image element
            page.locator('.rail [data-rail="layers"]').click()
            page.locator('[data-v4-layer]', has_text="تصویر").first.click()
            page.locator("#hudEdit").click()
            upload_input = page.locator('#elementEditor input[type="file"]').first
            with page.expect_response(lambda r: "media" in r.url and r.request.method == "POST", timeout=8000) as up1:
                upload_input.set_input_files(str(image_path))
            self.assertTrue(up1.value.ok)
            page.get_by_label("متن جایگزین").fill("بنر اول")
            page.get_by_label("نحوه نمایش تصویر").select_option("contain")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")

            # Replace image via second upload + verify persistence after reload
            page.locator('.rail [data-rail="layers"]').click()
            page.locator('[data-v4-layer]', has_text="تصویر").first.click()
            page.locator("#hudEdit").wait_for(state="visible")
            page.locator("#hudEdit").click()
            with page.expect_response(lambda r: "media" in r.url and r.request.method == "POST", timeout=8000) as up2:
                page.locator('#elementEditor input[type="file"]').first.set_input_files(str(image_path))
            self.assertTrue(up2.value.ok)
            page.get_by_label("متن جایگزین").fill("بنر جایگزین")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")

            # 5. Button link invalid URL rejection (javascript:) + valid internal path
            page.locator('.rail [data-rail="layers"]').click()
            page.locator('[data-v4-layer]', has_text="دکمه").first.click()
            page.locator("#hudEdit").click()
            page.get_by_label("نشانی پیوند").fill("javascript:alert(1)")
            with page.expect_response(lambda r: r.request.method == "POST", timeout=8000) as bad_link:
                page.locator("#doneElementEditor").click()
            self.assertEqual(bad_link.value.status, 400)
            page.get_by_label("نوع مقصد پیوند").select_option("internal_path")
            page.get_by_label("صفحه داخلی مقصد").select_option("/")
            page.locator("#elementEditor .field-col", has_text="متن").locator("input, textarea >> visible=true").first.fill("مشاهده محصولات")
            page.locator("#doneElementEditor").click()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")

            # 6. Undo / Redo check + Reload reopen + Publish + Public Storefront rendering
            page.locator("#btnUndo").click()
            page.wait_for_load_state("networkidle")
            page.locator("#btnRedo").click()
            page.wait_for_load_state("networkidle")
            page.reload(wait_until="networkidle")
            canvas = page.frame_locator("#canvasRoot iframe")
            expect(canvas.locator("h1", has_text="تیتر تاییدشده ۲۹ عنصر")).to_be_visible()
            expect(canvas.locator('img[alt="بنر جایگزین"]')).to_be_visible()

            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation():
                page.get_by_role("button", name="تأیید انتشار").click()
            public = context.new_page()
            public.goto(self.public_base, wait_until="networkidle")
            expect(public.locator("h1", has_text="تیتر تاییدشده ۲۹ عنصر")).to_be_visible()
            expect(public.locator('img[alt="بنر جایگزین"]')).to_be_visible()
            expect(public.locator('a', has_text="مشاهده محصولات")).to_have_attribute("href", "/")
            expect(public.locator(".sfb-composition-product_title")).to_contain_text(simple.name)
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[HOST, PUBLIC_HOST, PLATFORM_HOST, "heritage-b.rastisi.localhost", "heritage-c.rastisi.localhost", "127.0.0.1", "localhost", "testserver"])
    def test_stage2_heritage_full_15_step_lifecycle(self):
        import json
        from uuid import uuid4
        from django.urls import reverse
        from apps.storefront_builder.models import MasterCompositionTemplate

        self.user.is_staff = True
        self.user.is_superuser = True
        self.user.save(update_fields=["is_staff", "is_superuser"])

        # Isolated Store B and Store C
        store_b = Store.objects.create(
            name="فروشگاه میراث ب", slug="heritage-b", admin_subdomain="heritage-b",
            status=Store.Status.ACTIVE, platform_code=generate_unique_platform_code(),
        )
        store_c = Store.objects.create(
            name="فروشگاه میراث ج", slug="heritage-c", admin_subdomain="heritage-c",
            status=Store.Status.ACTIVE, platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=store_b, user=self.user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        StoreMembership.objects.create(
            store=store_c, user=self.user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        vendor_b = Vendor.objects.create(store=store_b, name="فروشنده ب", slug="vendor-b", is_active=True)
        vendor_c = Vendor.objects.create(store=store_c, name="فروشنده ج", slug="vendor-c", is_active=True)
        cat_b = Category.objects.create(store=store_b, name="دسته ب", slug="cat-b", order=0, is_active=True)
        cat_c = Category.objects.create(store=store_c, name="دسته ج", slug="cat-c", order=0, is_active=True)
        prod_b = Product.objects.create(store=store_b, vendor=vendor_b, category=cat_b, name="کالای میراث ب", slug="heritage-b-prod", sku="HER-B-1", price=Decimal(150000), stock=5, status=Product.Status.ACTIVE)
        prod_c = Product.objects.create(store=store_c, vendor=vendor_c, category=cat_c, name="کالای میراث ج", slug="heritage-c-prod", sku="HER-C-1", price=Decimal(250000), stock=5, status=Product.Status.ACTIVE)
        prod_a = Product.objects.get(store=self.store, slug="parity-0")

        context, page = self._platform_page(1440, "/template-factory/studio/")
        try:
            # 1-5. Master creation + announcement, header, hero, footer, nested container, product binding, save & reopen
            page.locator("#envBtnMaster").click()
            page.locator("#btnNewTplScratch").click()
            page.get_by_label("نام قالب", exact=True).fill("میراث کامل ۱۵ مرحله")
            page.get_by_label("صنف", exact=True).fill("دکوراسیون و بوتیک")
            page.get_by_label("سبک", exact=True).fill("لوکس و نشریه‌ای")
            page.get_by_role("button", name="ذخیرهٔ قالب", exact=True).click()
            mcard = page.locator("#masterTemplateGrid .tpl-market-card", has_text="میراث کامل ۱۵ مرحله").first
            mcard.wait_for(state="visible")
            mcard.get_by_role("button", name="ویرایش Draft", exact=True).click()
            page.wait_for_load_state("networkidle")

            tpl = MasterCompositionTemplate.objects.get(name="میراث کامل ۱۵ مرحله")
            # Build announcement, header, hero, footer & nested responsive layout via R4 Master API on Platform Admin host
            endpoint = "/template-factory/studio/master/"
            client = Client(HTTP_HOST=PLATFORM_HOST)
            client.force_login(self.user)

            def master_edit(mutation):
                tpl.refresh_from_db()
                res = client.post(endpoint, data=json.dumps({
                    "action": "edit", "id": tpl.pk, "revision": tpl.revision, "mutation": mutation,
                }), content_type="application/json")
                self.assertEqual(res.status_code, 200, res.content)

            for placement, txt in (
                ("before_header", "ارسال رایگان میراث"),
                ("shared_header", "هدر میراث"),
                ("home_start", "هیرو میراث"),
                ("shared_footer", "پاورقی میراث"),
            ):
                master_edit({"type": "composition.create", "operation_id": str(uuid4()), "placement": placement})
                tpl.refresh_from_db()
                rid, reg = next((k, v) for k, v in tpl.draft["regions"].items() if v["placement"] == placement)
                cid = reg["nodes"][reg["root"]]["children"][0]
                master_edit({"type": "composition.insert", "operation_id": str(uuid4()), "region_id": rid,
                             "parent_cell_id": cid, "element_type": "text", "props": {"text": txt}})
                if placement == "home_start":
                    master_edit({"type": "composition.update", "operation_id": str(uuid4()), "region_id": rid,
                                 "node_id": reg["root"], "product_slot": 0})
                    master_edit({"type": "composition.insert", "operation_id": str(uuid4()), "region_id": rid,
                                 "parent_cell_id": cid, "element_type": "product_title", "props": {}})

            # 6. Master publication v1
            tpl.refresh_from_db()
            pub = client.post(endpoint, data=json.dumps({
                "action": "publish", "id": tpl.pk, "revision": tpl.revision, "gallery": True, "note": "Heritage v1",
            }), content_type="application/json")
            self.assertEqual(pub.status_code, 200, pub.content)
            rel1 = tpl.releases.get(number=1)

            # 7-8. Gallery discovery & installation into 3 isolated stores (Store A via Merchant UI, Store B & C via Gallery API)
            page.goto(f"{self.base}/admin-portal/storefront-builder/r4/v4/", wait_until="networkidle")
            gp.settle(page)
            page.locator("#envBtnGallery").click()
            gcard = page.locator("#galleryTemplateGrid .tpl-market-card", has_text="میراث کامل ۱۵ مرحله").first
            gcard.wait_for(state="visible")
            gcard.get_by_role("button", name="پیش‌نمایش", exact=True).click()
            page.locator("#modalBody select").first.select_option(str(prod_a.pk))
            page.get_by_role("button", name="پیش‌نمایش قالب", exact=True).click()
            expect(page.locator("#previewOverlay")).to_have_class(re.compile(r"\bopen\b"))
            page.locator("#btnExitPreview").click()

            # Install into Store A via Customer Gallery button
            gcard = page.locator("#galleryTemplateGrid .tpl-market-card", has_text="میراث کامل ۱۵ مرحله").first
            gcard.get_by_role("button", name="شخصی‌سازی", exact=True).click()
            page.locator("#modalBody select").first.select_option(str(prod_a.pk))
            with page.expect_navigation(wait_until="networkidle"):
                page.get_by_role("button", name="تأیید اعمال به پیش‌نویس", exact=True).click()
            if page.locator("#previewOverlay.open").count():
                page.locator("#btnExitPreview").click()

            # Install into Store B and Store C independently
            for st, pr in ((store_b, prod_b), (store_c, prod_c)):
                st_client = Client(HTTP_HOST=f"{st.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
                st_client.force_login(self.user)
                st_draft = layout_service.get_or_create_draft(st, user=self.user)
                r = st_client.post(
                    reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel1.pk]),
                    data=json.dumps({
                        "draft_id": st_draft.pk, "base_revision": st_draft.edit_revision,
                        "confirm_replace": True, "replace_composition": True, "product_slots": {"0": pr.pk},
                    }),
                    content_type="application/json",
                )
                self.assertEqual(r.status_code, 200, r.content)

            # 9-12. Store A personalization, private template creation, customer publication, public storefront check
            page.locator('.rail [data-rail="layers"]').click()
            expect(page.locator("#leftPanelBody")).to_contain_text("ارسال رایگان میراث")
            if not page.locator("#btnSavePrivateTemplate").is_visible():
                page.locator("#btnTemplateOpsMenu").click()
            page.locator("#btnSavePrivateTemplate").click()
            page.get_by_label("نام قالب", exact=True).fill("نسخه خصوصی میراث الف")
            page.get_by_role("button", name="ذخیرهٔ قالب", exact=True).click()
            page.wait_for_timeout(400)
            if page.locator("#modalBackdrop.open").count():
                page.locator("#modalClose").click()

            page.locator("#btnCustomerPublish").click()
            with page.expect_navigation(wait_until="networkidle"):
                page.get_by_role("button", name="تأیید انتشار").click()

            public = context.new_page()
            public.goto(self.public_base, wait_until="networkidle")
            expect(public.locator("body")).to_contain_text("ارسال رایگان میراث")
            expect(public.locator("body")).to_contain_text("هیرو میراث")
            expect(public.locator("body")).to_contain_text(prod_a.name)

            # 14-15. Master v2 release + Customer Store A upgrade + Version restoration keeping published snapshot intact
            tpl.refresh_from_db()
            pub2 = client.post(endpoint, data=json.dumps({
                "action": "publish", "id": tpl.pk, "revision": tpl.revision, "gallery": True, "note": "Heritage v2",
            }), content_type="application/json")
            self.assertEqual(pub2.status_code, 200)
            page.reload(wait_until="networkidle")
            expect(page.locator("#ctxApplyUp")).to_be_visible()

            # Verify Store B and Store C still retain their own bound products independently
            self.assertEqual(
                next(v for v in layout_service.get_or_create_draft(store_b).composition["regions"].values() if v["placement"] == "home_start")["nodes"][
                    next(v for v in layout_service.get_or_create_draft(store_b).composition["regions"].values() if v["placement"] == "home_start")["root"]
                ]["product_id"],
                prod_b.pk,
            )
            self.assertEqual(
                next(v for v in layout_service.get_or_create_draft(store_c).composition["regions"].values() if v["placement"] == "home_start")["nodes"][
                    next(v for v in layout_service.get_or_create_draft(store_c).composition["regions"].values() if v["placement"] == "home_start")["root"]
                ]["product_id"],
                prod_c.pk,
            )

            # Restore Store A to prior snapshot while keeping published storefront intact
            page.get_by_role("button", name="نسخه منتشرشده").click()
            page.locator("#modalBody button", has_text="بازگردانی نسخه").first.click()
            with page.expect_navigation(wait_until="networkidle"):
                page.get_by_role("button", name="جایگزینی پیش‌نویس با این نسخه").click()
            public.reload(wait_until="networkidle")
            expect(public.locator("body")).to_contain_text("هیرو میراث")
        finally:
            context.close()
