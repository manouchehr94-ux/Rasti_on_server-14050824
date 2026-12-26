"""WP-04 V2 regression tests: Dashboard & standalone Setup Checklist separation (R01),
static asset cache-busting (R02), role permission enforcement (R03), keyboard/focus/CKEditor
dirty-state contracts (R04), and Product Management / Variant Engine parity (R05).
"""

from decimal import Decimal
from pathlib import Path
import re

from bs4 import BeautifulSoup
from django.test import SimpleTestCase
from django.urls import reverse

from apps.catalog.models import Category, Product, Vendor
from apps.catalog.services.variant_engine_service import (
    add_option_value,
    add_product_option,
    generate_variants,
)
from apps.core.tests.css_tokens import iter_rules
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase


REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_ADMIN_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/base_admin.html"
ADMIN_V2_JS = REPO_ROOT / "apps/dashboard/static/js/admin_v2.js"
ADMIN_WP04_CSS = REPO_ROOT / "apps/dashboard/static/css/admin_wp04.css"
PRODUCT_LIST_CSS = REPO_ROOT / "apps/dashboard/static/css/merchant_product_list.css"
PRODUCT_ENTRY_CSS = REPO_ROOT / "apps/dashboard/static/css/product_entry_prototype.css"
PRODUCT_FORM_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/partials/product_form.html"
PRODUCT_OPTIONS_BODY = REPO_ROOT / "apps/dashboard/templates/dashboard/partials/product_options_body.html"
PRODUCT_VARIANTS_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/product_variants.html"


class WP04StaticContractTests(SimpleTestCase):
    def test_r02_modified_static_assets_carry_v2_cache_busting_versions(self):
        html = BASE_ADMIN_HTML.read_text(encoding="utf-8")
        self.assertIn("product_entry_prototype.css' %}?v=20261226-wp04-v3", html)
        self.assertIn("admin_wp04.css' %}?v=20261226-wp04-v3", html)
        self.assertIn("admin_v2.js' %}?v=20261226-wp04-v3", html)

    def test_r04_ctrl_k_layout_independence_focused_enter_and_focus_trap(self):
        js = ADMIN_V2_JS.read_text(encoding="utf-8")
        for marker in (
            "function isPaletteShortcut(event)",
            "event.altKey || event.shiftKey",
            "event.code === 'KeyK'",
            "key === 'ن'",
            "let previouslyFocused = null;",
            "function canFocusNode(el)",
            "event.key === 'Tab'",
            "#adminV2CommandResults [data-index]",
            "document.querySelector('dialog[open], .overlay.open')",
            "}, true);",
        ):
            self.assertIn(marker, js, f"Missing R04 Ctrl+K / palette accessibility marker: {marker}")

    def test_r04_ckeditor_dispatches_input_event_and_stepper_transfers_focus(self):
        base_html = BASE_ADMIN_HTML.read_text(encoding="utf-8")
        self.assertIn('this.$refs.source.dispatchEvent(new Event("input", { bubbles: true }));', base_html)

        form_html = PRODUCT_FORM_HTML.read_text(encoding="utf-8")
        self.assertIn("focusStep(index)", form_html)
        self.assertIn(':tabindex="tab === key ? 0 : -1"', form_html)
        self.assertIn('@keydown.arrow-down.prevent="focusStep(i + 1)"', form_html)
        self.assertIn('@keydown.arrow-up.prevent="focusStep(i - 1)"', form_html)
        self.assertIn('@keydown.home.prevent="focusStep(0)"', form_html)
        self.assertIn('@keydown.end.prevent="focusStep(tabs.length - 1)"', form_html)

    def test_admin_wp04_css_respects_no_overflow_masking_and_disabled_wcag_contract(self):
        css = ADMIN_WP04_CSS.read_text(encoding="utf-8")
        for marker in (
            ":where(.admin-body) .wp04-kpi-grid",
            ":where(.admin-body) .sidebar-setup-link",
            ":where(.admin-body) .mobile-setup-link",
            ":where(.admin-body) .wp04-setup-page-bar",
            ":where(.admin-body) .wp04-ops-grid",
            ":where(.admin-body) .variant-detail-panel",
            ":where(.admin-body) .variant-default-pill",
            ":where(.admin-body) .variant-protected-btn",
            "@media (prefers-reduced-motion: reduce)",
        ):
            self.assertIn(marker, css)
        for selector, decls in iter_rules(css):
            if re.search(r"(^|[\s,])(\.main|\.content|body|html)([\s,]|$)", selector):
                for prop in ("overflow-x", "overflow"):
                    val = decls.get(prop, "")
                    self.assertNotIn("hidden", val)
                    self.assertNotIn("clip", val)
            if re.search(r":disabled|\[disabled\]|variant-protected-btn", selector):
                opacity = decls.get("opacity")
                if opacity is not None:
                    self.assertGreaterEqual(float(opacity), 0.9)

    def test_r05_product_options_and_variants_have_no_hardcoded_light_colors_or_opacity_fade(self):
        opts_html = PRODUCT_OPTIONS_BODY.read_text(encoding="utf-8")
        self.assertNotIn("background:#f8fafc", opts_html)
        self.assertNotIn("background:#dcfce7", opts_html)
        self.assertIn('class="variant-detail-panel"', opts_html)
        self.assertIn("variant-default-pill", opts_html)

        vars_html = PRODUCT_VARIANTS_HTML.read_text(encoding="utf-8")
        self.assertNotIn("opacity:.55", vars_html)
        self.assertIn("variant-protected-btn", vars_html)

    def test_product_entry_css_provides_v3_vertical_desktop_stepper_and_mobile_fallback(self):
        css = PRODUCT_ENTRY_CSS.read_text(encoding="utf-8")
        self.assertIn("grid-template-columns:215px minmax(0,1fr)", css)
        self.assertIn("position:sticky;top:76px", css)
        self.assertIn(".pe-prototype .pe-dirty-flag", css)
        self.assertIn("@media(max-width:1024px)", css)
        self.assertIn("@media(prefers-reduced-motion:reduce)", css)

    def test_merchant_product_list_css_preserves_container_query_card_mode(self):
        css = PRODUCT_LIST_CSS.read_text(encoding="utf-8")
        self.assertIn("@container product-list (width <= 800px)", css)
        self.assertIn("display: grid;", css)
        self.assertIn(".products-toolbar", css)


class WP04RenderedScreensTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        self.vendor = Vendor.objects.create(store=self.store, name="فروشنده WP04", slug="wp04-vendor")
        self.cat_root = Category.objects.create(store=self.store, name="پوشاک", slug="wp04-cat-root")
        self.cat_leaf = Category.objects.create(store=self.store, name="پیراهن", slug="wp04-cat-leaf", parent=self.cat_root)
        self.var_product = Product.objects.create(
            store=self.store,
            vendor=self.vendor,
            category=self.cat_leaf,
            name="پیراهن کتان تست WP04",
            slug="wp04-linen-shirt",
            sku="WP04-SKU-001",
            price=Decimal("1200000"),
            product_type=Product.ProductType.VARIABLE,
            status=Product.Status.ACTIVE,
        )
        opt = add_product_option(self.var_product, label="رنگ")
        add_option_value(opt, "سبز نفتی")
        generate_variants(self.var_product)

    def test_r01_main_dashboard_excludes_checklist_and_orders_operational_sections(self):
        self._login(self.owner)
        resp = self.client.get(reverse("dashboard:dashboard"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("admin_wp04.css?v=20261226-wp04-v3", html)
        # Main dashboard must NOT embed setup checklist at all
        self.assertNotIn('data-testid="setup-checklist"', html)
        self.assertNotIn("چک‌لیست راه‌اندازی فروشگاه", html)
        # Visual priority order: KPIs -> Charts -> Recent Orders -> Catalog Health -> Top Products -> Low Stock
        pos_kpi = html.index('class="wp04-kpi-grid"')
        pos_chart = html.index('id="salesChartBody"')
        pos_orders = html.index("آخرین سفارشات")
        pos_health = html.index('class="wp04-health-grid"')
        pos_top = html.index("پرفروش‌ترین کالاها")
        pos_low = html.index("هشدار موجودی کم")
        self.assertLess(pos_kpi, pos_chart)
        self.assertLess(pos_chart, pos_orders)
        self.assertLess(pos_orders, pos_health)
        self.assertLess(pos_health, pos_top)
        self.assertLess(pos_top, pos_low)

    def test_r01_standalone_setup_page_and_sidebar_active_state(self):
        self._login(self.owner)
        resp = self.client.get(reverse("dashboard:dashboard") + "?checklist=all")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('data-testid="setup-page-header"', html)
        self.assertIn('data-testid="setup-back-dashboard"', html)
        self.assertIn('data-testid="setup-checklist"', html)
        self.assertIn('data-testid="sidebar-setup-link"', html)
        self.assertIn('data-testid="mobile-setup-link"', html)
        # Active state on both desktop sidebar and mobile drawer
        soup = BeautifulSoup(html, "html.parser")
        desktop_btn = soup.select_one('[data-testid="sidebar-setup-link"]')
        mobile_btn = soup.select_one('[data-testid="mobile-setup-link"]')
        self.assertIn("active", desktop_btn.get("class", []))
        self.assertEqual(desktop_btn.get("aria-current"), "page")
        self.assertIn("is-active", mobile_btn.get("class", []))
        self.assertEqual(mobile_btn.get("aria-current"), "page")

    def test_r03_dashboard_and_setup_buttons_respect_all_six_roles(self):
        expectations = [
            # (user, can_setup, can_manage_products, can_add_product)
            (self.owner, True, True, True),
            (self.administrator, True, True, True),
            (self.catalog_manager, False, True, True),
            (self.order_manager, False, False, False),
            (self.content_editor, False, False, False),
            (self.analyst, False, True, False),
        ]
        for user, expect_setup, expect_list, expect_add in expectations:
            with self.subTest(role=user.username):
                self._login(user)
                resp = self.client.get(reverse("dashboard:dashboard"))
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode("utf-8")
                self.assertEqual('data-testid="sidebar-setup-link"' in html, expect_setup)
                self.assertEqual('data-testid="mobile-setup-link"' in html, expect_setup)
                self.assertEqual('data-testid="dash-manage-products"' in html, expect_list)
                self.assertEqual('data-testid="dash-add-product"' in html, expect_add)

                # Every rendered dashboard action/setup link must be authorized (never 403)
                soup = BeautifulSoup(html, "html.parser")
                for testid in ("sidebar-setup-link", "dash-manage-products", "dash-add-product"):
                    el = soup.select_one(f'[data-testid="{testid}"]')
                    if el and el.get("href"):
                        check = self.client.get(el["href"])
                        self.assertNotEqual(check.status_code, 403, f"{user.username} got 403 on {el['href']}")

    def test_products_list_renders_kpi_strip_unified_actions_and_filter_contracts(self):
        self._login(self.owner)
        resp = self.client.get(reverse("dashboard:product-list"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("products-kpi-strip", html)
        self.assertIn("products-toolbar", html)
        self.assertIn('id="prodSearch"', html)
        self.assertIn('id="prodCatFilter"', html)
        self.assertIn('id="prodStatusFilter"', html)
        self.assertIn('id="prodTypeFilter"', html)
        self.assertIn('id="prodSortSelect"', html)
        self.assertIn(reverse("dashboard:product-stock-alerts"), html)
        self.assertNotIn("color:var(--warning,#b58105)", html)

    def test_product_edit_renders_five_step_aria_stepper_dirty_guard_and_variant_engine(self):
        self._login(self.owner)
        resp = self.client.get(reverse("dashboard:product-edit", args=[self.var_product.pk]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('role="tablist" aria-label="مراحل ثبت کالا"', html)
        self.assertIn('class="pe-dirty-flag"', html)
        self.assertIn("beforeunload", html)
        self.assertIn('class="variant-detail-panel"', html)
        self.assertIn("variant-default-pill", html)
        self.assertNotIn("background:#f8fafc", html)
        self.assertNotIn("background:#dcfce7", html)

    def test_r06_setup_page_marks_app_is_setup_page_and_no_js_links_stay_on_setup(self):
        self._login(self.owner)
        # Main dashboard must NOT have is-setup-page class
        main_html = self.client.get(reverse("dashboard:dashboard")).content.decode("utf-8")
        self.assertNotIn("is-setup-page", main_html)
        self.assertNotIn('data-testid="setup-checklist"', main_html)

        # Standalone ?checklist=all page MUST have is-setup-page class
        setup_html = self.client.get(reverse("dashboard:dashboard") + "?checklist=all").content.decode("utf-8")
        self.assertIn('class="app is-setup-page"', setup_html)
        self.assertIn('data-testid="setup-checklist"', setup_html)

        # No-JS link contract in setup_checklist.html template
        checklist_tpl = (
            Path(__file__).resolve().parents[1]
            / "templates" / "dashboard" / "partials" / "setup_checklist.html"
        ).read_text(encoding="utf-8")
        self.assertIn('href="?checklist=all#setup-checklist"', checklist_tpl)
        self.assertIn('href="?checklist=all#setup-group-growth"', checklist_tpl)

    def test_r07_command_palette_guards_native_dialog_and_image_upload(self):
        js = (
            Path(__file__).resolve().parents[1] / "static" / "js" / "admin_v2.js"
        ).read_text(encoding="utf-8")
        self.assertIn("function hasOpenNativeDialog()", js)
        self.assertIn("if (hasOpenNativeDialog()) return;", js)
        self.assertIn("data-product-image-uploading", js)
        self.assertIn("function initSetupChecklistRouting()", js)
