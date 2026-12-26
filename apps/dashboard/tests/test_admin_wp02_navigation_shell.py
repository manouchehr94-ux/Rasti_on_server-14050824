"""Automated regression tests for Mission 02B — WP-02 V2 (R01–R05)."""

from pathlib import Path

from bs4 import BeautifulSoup
from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse

from apps.dashboard import navigation
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase


class WP02ShellContractTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = Path(settings.BASE_DIR)

    def _read(self, relpath: str) -> str:
        return (self.root / relpath).read_text(encoding="utf-8")

    # R01 — Root-cause overflow fix (no overflow-x: clip masking on .main)
    def test_r01_no_overflow_clip_masking_on_main(self):
        css = self._read("apps/dashboard/static/css/admin_v2.css")
        self.assertNotIn("overflow-x:clip", css)
        self.assertNotIn("overflow-x: clip", css)
        self.assertIn(".table-wrap{overflow-x:auto", css)
        self.assertIn("flex-wrap:wrap", css)

    def test_r01_collections_table_uses_table_wrap(self):
        tpl = self._read("apps/dashboard/templates/dashboard/collections.html")
        self.assertIn('class="card-body table-wrap" id="collectionsTableWrap"', tpl)

    # R02 — Mobile drawer accessibility (focus trap, inert, Escape/Ctrl+K, reduced motion)
    def test_r02_drawer_focus_trap_inert_and_reduced_motion(self):
        js = self._read("apps/dashboard/static/js/admin_v2.js")
        css = self._read("apps/dashboard/static/css/admin_v2.css")
        base = self._read("apps/dashboard/templates/dashboard/base_admin.html")
        self.assertIn("getFocusableElements", js)
        self.assertIn("setBackgroundInert", js)
        self.assertIn("el.setAttribute('inert'", js)
        self.assertIn("requestCloseDrawer", js)
        self.assertIn("@admin-drawer-close.window=\"sidebarOpen = false\"", base)
        self.assertIn("prefers-reduced-motion:reduce", css)
        self.assertIn("body.admin-v2-body .admin-mobile-drawer", css)

    # R03 — Breakpoint resize handling (390 -> 861 -> 390)
    def test_r03_resize_handler_closes_drawer_on_desktop_cross(self):
        js = self._read("apps/dashboard/static/js/admin_v2.js")
        self.assertIn("min-width: 861px", js)
        self.assertIn("handleDesktopCross", js)
        self.assertIn("admin-drawer-close", js)

    # R04 — Single permitted L2 tab with multiple permitted L3 subtabs
    def test_r04_single_tab_with_multiple_subtabs_preserves_all_children_in_mobile_nav(self):
        # User with ONLY Import + Export permissions: settings has 1 tab (data-transfer) with 2 children (imports, exports)
        flags = {"can_view_imports": True, "can_view_exports": True}
        nav = navigation.build_navigation(flags=flags, url_name="import-list")
        settings_sec = next(s for s in nav.sections if s.key == "settings")
        self.assertEqual(len(settings_sec.tabs), 1)
        self.assertEqual([c.key for c in settings_sec.tabs[0].children], ["imports", "exports"])

        mobile_html = render_to_string("dashboard/partials/_admin_mobile_nav.html", {"nav": nav})
        soup = BeautifulSoup(mobile_html, "html.parser")
        sub_hrefs = {a["href"] for a in soup.select('[data-mt-section="settings"] a[data-mt-subtab]')}
        self.assertIn(reverse("dashboard:import-list"), sub_hrefs)
        self.assertIn(reverse("dashboard:export-list"), sub_hrefs)
        self.assertIsNotNone(soup.select_one('[data-mt-section="settings"] button[aria-expanded="true"]'))

        loc_html = render_to_string("dashboard/partials/_admin_section_tabs.html", {"nav": nav, "settings_index": []})
        loc_soup = BeautifulSoup(loc_html, "html.parser")
        loc_hrefs = {a["href"] for a in loc_soup.select("#adminMobileLocPanel a[href]")}
        self.assertIn(reverse("dashboard:import-list"), loc_hrefs)
        self.assertIn(reverse("dashboard:export-list"), loc_hrefs)

    def test_r04_single_tab_single_child_remains_flat_link(self):
        # User with ONLY import permission (1 tab, 1 child) — no redundant sub-level
        flags = {"can_view_imports": True}
        nav = navigation.build_navigation(flags=flags, url_name="import-list")
        mobile_html = render_to_string("dashboard/partials/_admin_mobile_nav.html", {"nav": nav})
        soup = BeautifulSoup(mobile_html, "html.parser")
        flat_link = soup.select_one('[data-mt-section="settings"] a.mt-sec-link')
        self.assertIsNotNone(flat_link)
        self.assertEqual(flat_link["href"], reverse("dashboard:import-list"))

    # R05 — Vertical scroll resilience (no flex-shrink clipping on expanded groups)
    def test_r05_mobile_tree_groups_do_not_shrink_and_support_landscape_scroll(self):
        css = self._read("apps/dashboard/static/css/admin_v2.css")
        self.assertIn("flex-shrink:0", css)
        self.assertIn("min-height:0", css)
        self.assertIn("overflow-y:auto", css)
        self.assertIn("max-height:500px", css)


class WP02MobilePermissionParityTests(PermissionEnforcementTestCase):
    """Every link rendered in #adminMobileDrawer and #adminMobileLoc must respect role permissions (never 403)."""

    def test_r04_mobile_drawer_links_never_return_403_for_any_role(self):
        for user in (
            self.owner,
            self.administrator,
            self.catalog_manager,
            self.order_manager,
            self.content_editor,
            self.analyst,
        ):
            self._login(user)
            response = self.client.get(reverse("dashboard:dashboard"))
            self.assertEqual(response.status_code, 200)
            soup = BeautifulSoup(response.content.decode(), "html.parser")
            drawer_hrefs = {
                a["href"]
                for a in soup.select("#adminMobileDrawer nav#adminMobileTree a[href]")
            }
            self.assertTrue(drawer_hrefs, f"{user.username} should have at least dashboard link")
            for href in sorted(drawer_hrefs):
                res = self.client.get(href)
                self.assertNotEqual(res.status_code, 403, f"{user.username}: mobile drawer link {href} returned 403")
