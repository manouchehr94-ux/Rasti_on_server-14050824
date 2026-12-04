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
@override_settings(ALLOWED_HOSTS=[HOST, PUBLIC_HOST, "127.0.0.1", "localhost", "testserver"])
class EngineGeometryParityBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pw = sync_playwright().start()
        launch = {"args": ["--no-sandbox", "--no-proxy-server", f"--host-resolver-rules=MAP {HOST} 127.0.0.1, MAP {PUBLIC_HOST} 127.0.0.1"],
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
        user = get_user_model().objects.create_user(username="09125550777", password="pass12345", is_staff=True)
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
        client.login(username="09125550777", password="pass12345")
        port = self.live_server_url.rsplit(":", 1)[1]
        self.base = f"http://{HOST}:{port}"
        self.public_base = f"http://{PUBLIC_HOST}:{port}"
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
            page.get_by_role("button", name="۱. Master Studio").click()
            page.get_by_role("heading", name="RastiSi Master Studio").wait_for()
            evidence("00b-master-read-only")
            page.keyboard.press("Escape")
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
    def test_direct_v4_workspace_uses_r4_section_and_composition_apis(self):
        from apps.storefront_builder.models import StorefrontSection

        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            self.assertEqual(page.locator("#artboardWrapper").count(), 1)
            self.assertEqual(page.locator('script[src$="r4_v4_adapter.js"]').count(), 1)
            self.assertEqual(page.evaluate("localStorage.length"), 0)
            draft = layout_service.get_or_create_draft(self.store)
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
            with page.expect_navigation():
                page.get_by_role("button", name="3 ستون", exact=True).click()
            for index in (1, 2):
                layer("کانتینر")
                page.locator("#hudLayout").click()
                page.get_by_label(f"درصد مسیر {index}", exact=True).fill("20")
                with page.expect_navigation():
                    page.get_by_role("button", name="اعمال نسبت", exact=True).nth(index - 1).click()
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            self.assertEqual(
                [track["weight"] for track in region["nodes"][region["root"]]["layout"]["tracks"]],
                [2000, 2000, 6000],
            )
            last_cell = region["nodes"][region["root"]]["children"][-1]
            select_layer(last_cell)
            page.locator("#hudLayout").click()
            with page.expect_navigation():
                page.get_by_role("button", name="2 ردیف", exact=True).click()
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
            page.mouse.up()
            expect(page.locator("#storageQuotaInfo")).to_have_text("تغییرات ذخیره شد.")
            draft.refresh_from_db()
            region = next(iter(draft.composition["regions"].values()))
            text_node = next(node for node in region["nodes"].values() if node["type"] == "button")
            self.assertEqual(text_node["style"]["width"], {"mode": "fixed", "px": 112})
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
        finally:
            context.close()

    @override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_direct_v4_a01_complete_announcement(self):
        context, page = self._page(1440, "/admin-portal/storefront-builder/r4/v4/", authed=True)
        try:
            draft = layout_service.get_or_create_draft(self.store)
            frame = page.frame_locator("#canvasRoot iframe")
            folder = os.environ.get("SFB_SCREENSHOT_DIR")

            def state():
                draft.refresh_from_db()
                return next(iter(draft.composition["regions"].values()))

            def layer(identity):
                page.locator('[data-rail="layers"]').click()
                page.locator(f'[data-v4-layer="{identity}"]').click()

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
            layer(root)
            page.locator("#hudLayout").click()
            expect(page.locator("#modalBody .v4-layout-options button > svg")).to_have_count(6)
            if folder:
                page.screenshot(path=str(Path(folder) / "workspace-layout-working.png"))
            with page.expect_navigation():
                page.get_by_role("button", name="3 ستون", exact=True).click()
            cells = state()["nodes"][root]["children"]
            root_element = frame.locator(f'[data-composition-node="{root}"]')
            for index in (0, 1):
                handle = frame.locator(f'[data-composition-node="{cells[index]}"] > [data-v4-track-handle]')
                x, y = center(handle)
                rendered = root_element.bounding_box()["width"]
                weight = state()["nodes"][root]["layout"]["tracks"][index]["weight"]
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + (weight - 2000) * rendered / 10000, y, steps=6)
                with page.expect_navigation():
                    page.mouse.up()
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
            with page.expect_navigation():
                page.get_by_role("button", name="3 ستون", exact=True).click()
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
                with page.expect_navigation():
                    page.mouse.up()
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
            expect(working.locator('[data-element-type="product_price"]')).to_have_attribute("aria-disabled", "true")
            expect(working.locator('[data-element-type="container"]')).to_be_enabled()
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
            for environment, grid in (("Master", "masterTemplateGrid"), ("Gallery", "galleryTemplateGrid")):
                for label, page in (("reference", prototype), ("working", working)):
                    page.locator(f"#envBtn{environment}").click()
                    card = page.locator(f"#{grid} .tpl-market-card").first
                    expect(card.locator(".tpl-thumb")).to_be_visible()
                    expect(card.locator(".tpl-card-body .status-pill")).to_be_visible()
                    expect(card.locator(".tpl-card-actions button")).to_have_count(5 if environment == "Master" else 3)
                    page.mouse.move(0, 0)
                    page.evaluate("document.fonts.ready")
                    if folder:
                        page.screenshot(path=Path(folder) / f"{environment.lower()}-{label}.png", animations="disabled")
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
            working.locator("#envBtnMaster").click()
            expect(working.get_by_role("button", name="ویرایش Draft").first).to_be_disabled()
            working.locator("#envBtnCustomer").click()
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

    @unittest.skipUnless(os.environ.get("SFB_SCREENSHOT_DIR"), "requires a visual evidence directory")
    @override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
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

        context, r4 = self._page(1440, "/admin-portal/storefront-builder/r4/", authed=True)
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
            r4.locator("[data-cmp-panel-close]").click()
            r4.locator("[data-cmp-panel]").wait_for(state="hidden")
            for device, width in (
                ("desktop", "1440"), ("laptop", "1024"), ("tablet", "768"),
                ("mobile", "390"), ("compact", "360"),
            ):
                v4.locator("#deviceSelect").select_option(width)
                r4.locator("[data-r4-device-preset]").select_option(device)
                v4.wait_for_function(
                    "width => document.querySelector('#artboardWrapper').offsetWidth === width", arg=int(width)
                )
                r4.wait_for_function(
                    "width => document.querySelector('#r4PreviewFrame').contentWindow.innerWidth === width", arg=int(width)
                )
                v4.locator("#zoomVal").click()
                zoom = int(v4.locator("#zoomVal").inner_text().removesuffix("%"))
                r4.evaluate("zoom => RastiSiR4.setZoom(zoom / 100)", zoom)
                self.assertEqual(int(r4.locator("[data-r4-zoom-fit]").inner_text().removesuffix("٪")), zoom)
                label = r4.locator(".r4-v4-artboard-label")
                self.assertEqual(label.evaluate("el => getComputedStyle(el).direction"), "rtl")
                self.assertLessEqual(label.evaluate("el => el.getBoundingClientRect().right - el.firstElementChild.getBoundingClientRect().right"), 1)
                self.assertEqual(label.locator("[data-r4-artboard-width]").inner_text(),
                                 v4.locator("#artboardDimsText").inner_text())
                self.assertEqual(label.locator(".r4-v4-artboard-drag").inner_text(),
                                 v4.locator("#dragHintLabel").inner_text())
                capture_pair(width, f"Customer {width} ({zoom}%)")

            for button, pane, state, r4_action, heading in (
                ("envBtnMaster", "viewMasterManager", "master", "master-studio", "RastiSi Master Studio"),
                ("envBtnGallery", "viewGallery", "gallery", "templates", "گالری عمومی قالب‌های فروشگاهی RastiSi"),
            ):
                v4.locator(f"#{button}").click()
                v4.locator(f"#{pane} .tpl-market-card").first.wait_for()
                r4.locator(f'.env-switcher [data-rastisi-action="{r4_action}"]').click()
                r4.get_by_role("heading", name=heading, exact=True).wait_for()
                if state == "gallery":
                    r4.locator("[data-rs-gallery-grid] .tpl-market-card").first.wait_for()
                capture_pair(state, f"{state.title()} (different catalog and capabilities)")
                r4.keyboard.press("Escape")
            (output / "metrics.md").write_text("\n".join(metrics) + "\n", encoding="utf-8")
        finally:
            context.close()
