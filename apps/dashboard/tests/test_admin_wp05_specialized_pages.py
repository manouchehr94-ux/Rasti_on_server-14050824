"""WP-05 V2 regression tests: Specialized Store Admin pages redesign, R01 A4 invoice
print styling & WCAG AA print contrast, R04 context-based zero-order donut Empty State
across all 3 timeframe scenarios, R05 tightly scoped SVG chart selectors, Campaign Wizard
& Rule Builder Light/Dark token alignment, role permissions, and Domain Management boundary.
"""

from datetime import timedelta
from pathlib import Path
import re

from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from apps.core.tests.css_tokens import contrast_ratio
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.orders.models import Order


REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_ADMIN_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/base_admin.html"
DASHBOARD_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/dashboard.html"
REPORTS_BODY_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/partials/reports_body.html"
ADMIN_WP05_CSS = REPO_ROOT / "apps/dashboard/static/css/admin_wp05.css"
CAMPAIGN_WIZARD_CSS = REPO_ROOT / "apps/dashboard/static/css/campaign_wizard.css"
RULE_BUILDER_JS = REPO_ROOT / "apps/dashboard/static/js/rule_builder.js"
CAMPAIGN_FORM_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/campaign_form.html"
INVOICE_DETAIL_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/invoice_detail.html"
STAFF_LIST_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/staff_list.html"
STAFF_FORM_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/staff_form.html"

FORBIDDEN_LEGACY_PURPLE_RE = re.compile(
    r"#(?:4f46e5|6366f1|7c3aed|6d28d9|6455d8|eef2ff|e0e7ff|ede9fe|f5f3ff)\b",
    re.IGNORECASE,
)


class WP05StaticContractTests(SimpleTestCase):
    def test_wp05_v2_static_assets_loaded_with_cache_busting(self):
        base_html = BASE_ADMIN_HTML.read_text(encoding="utf-8")
        self.assertIn("admin_wp05.css' %}?v=20261226-wp05-v2", base_html)

        campaign_html = CAMPAIGN_FORM_HTML.read_text(encoding="utf-8")
        self.assertIn("campaign_wizard.css' %}?v=20261226-wp05-v2", campaign_html)
        self.assertIn("rule_builder.js' %}?v=20261226-wp05-v2", campaign_html)

    def test_r05_svg_selectors_strictly_scoped_to_dashboard_and_reports_sales_charts(self):
        css = ADMIN_WP05_CSS.read_text(encoding="utf-8")
        css_no_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.S)

        for marker in (
            ":where(.admin-body) #salesChartBody svg linearGradient stop",
            ':where(.admin-body) .wp05-sales-chart svg linearGradient stop[stop-color="#4f46e5" i]',
            ':where(.admin-body) .wp05-sales-chart svg path[stroke="#7c3aed" i]',
            "stroke: var(--accent, #0E5E63)",
            "stop-color: var(--accent, #0E5E63)",
            ":where(.admin-body) .wp05-donut-empty",
            ":where(.admin-body) .rb-group",
            ":where(.admin-body) .rb-group--or",
        ):
            self.assertIn(marker, css_no_comments, f"Missing WP-05 CSS marker: {marker}")

        # R05: Must NOT use broad .card-body svg selector
        self.assertNotIn(".card-body svg", css_no_comments)
        # Must NEVER leak into Domain Management (.domain-*) or mask overflow
        self.assertNotIn(".domain-", css_no_comments)
        self.assertNotIn("overflow-x: clip", css_no_comments)

        reports_html = REPORTS_BODY_HTML.read_text(encoding="utf-8")
        self.assertIn('class="card-body wp05-sales-chart"', reports_html)

    def test_r01_invoice_print_rules_force_light_tokens_unclipped_table_and_aa_contrast(self):
        css = ADMIN_WP05_CSS.read_text(encoding="utf-8")
        for marker in (
            "@page {",
            "@media print {",
            ':root[data-theme="dark"]',
            "#printArea .invoice {",
            "#printArea .table-wrap {",
            "overflow: visible !important;",
            "#printArea .wp05-invoice-table {",
            "#printArea .wp05-invoice-title,",
            "#printArea .wp05-invoice-grand {",
            "#printArea .wp05-gift-tag {",
            "#printArea .wp05-text--err {",
        ):
            self.assertIn(marker, css, f"Missing R01 print CSS marker: {marker}")

        # Verify all print ink colors meet WCAG AA (>= 4.5:1) on white paper (#FFFFFF) and header (#F1F5F9)
        for fg in ("#111827", "#1F2937", "#4B5563", "#0E5E63", "#92400E", "#991B1B", "#166534"):
            self.assertGreaterEqual(contrast_ratio(fg, "#FFFFFF"), 4.5, f"Print contrast fail on white: {fg}")
        self.assertGreaterEqual(contrast_ratio("#111827", "#F1F5F9"), 4.5)
        self.assertGreaterEqual(contrast_ratio("#FFFFFF", "#0E5E63"), 4.5)

    def test_no_legacy_purple_hex_in_wp05_refactored_files(self):
        for path in (
            CAMPAIGN_WIZARD_CSS,
            RULE_BUILDER_JS,
            INVOICE_DETAIL_HTML,
            STAFF_LIST_HTML,
            STAFF_FORM_HTML,
        ):
            content = path.read_text(encoding="utf-8")
            self.assertIsNone(
                FORBIDDEN_LEGACY_PURPLE_RE.search(content),
                f"Legacy purple hex found in {path.name}",
            )

    def test_campaign_wizard_css_uses_palette_b_tokens_and_dark_mode(self):
        css = CAMPAIGN_WIZARD_CSS.read_text(encoding="utf-8")
        self.assertIn("--violet:#0E5E63;", css)
        self.assertIn(':root[data-theme="dark"] .cw', css)
        self.assertIn("var(--accent,#66C7C4)", css)
        self.assertIn("var(--bg-surface,#132325)", css)

    def test_rule_builder_js_uses_semantic_css_classes_and_preserves_json_contract(self):
        js = RULE_BUILDER_JS.read_text(encoding="utf-8")
        for marker in (
            "rb-group",
            "rb-group--and",
            "rb-group--or",
            "rb-leaf",
            "rb-field",
            "rb-actions",
            "input.value = JSON.stringify(root.children.length ? root : {})",
            "nextFocus",
        ):
            self.assertIn(marker, js, f"Missing Rule Builder marker: {marker}")

    def test_invoice_detail_table_wrapped_for_mobile_overflow_safety(self):
        html = INVOICE_DETAIL_HTML.read_text(encoding="utf-8")
        self.assertIn('<div class="table-wrap">', html)

    def test_r04_dashboard_zero_order_check_uses_numeric_context_not_svg_text(self):
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        self.assertIn("wp05-donut-empty", html)
        self.assertIn("not donut_legend.0.value", html)
        self.assertNotIn('">۰</text>" in donut_svg', html)


class WP05SpecializedPagesRuntimeTests(PermissionEnforcementTestCase):
    def test_r04_donut_empty_state_all_three_timeframe_scenarios_without_setup_checklist(self):
        self._login(self.owner)

        # Scenario 1: Store with order in current month -> populated donut SVG, NOT empty state
        resp_current = self.client.get(reverse("dashboard:dashboard"))
        self.assertEqual(resp_current.status_code, 200)
        body_current = resp_current.content.decode("utf-8")
        self.assertIn("admin_wp05.css?v=20261226-wp05-v2", body_current)
        self.assertNotIn("wp05-donut-empty", body_current)
        self.assertNotIn("setup-checklist-card", body_current)

        # Scenario 2: Store with orders ONLY in past months (45 days ago) -> current month has 0 orders -> Empty State
        past_dt = timezone.now() - timedelta(days=45)
        Order.objects.filter(pk=self.order.pk).update(created_at=past_dt)
        resp_past = self.client.get(reverse("dashboard:dashboard"))
        self.assertEqual(resp_past.status_code, 200)
        body_past = resp_past.content.decode("utf-8")
        self.assertIn("wp05-donut-empty", body_past)
        self.assertIn("سفارشی در این ماه ثبت نشده است", body_past)
        self.assertIn("در این ماه", body_past)
        self.assertNotIn("setup-checklist-card", body_past)

        # Scenario 3: Store with zero orders ever -> Empty State for current month
        self.order.delete()
        resp_zero = self.client.get(reverse("dashboard:dashboard"))
        self.assertEqual(resp_zero.status_code, 200)
        body_zero = resp_zero.content.decode("utf-8")
        self.assertIn("wp05-donut-empty", body_zero)
        self.assertIn("سفارشی در این ماه ثبت نشده است", body_zero)
        self.assertNotIn("setup-checklist-card", body_zero)

    def test_specialized_pages_render_200_for_owner_and_domain_boundary_intact(self):
        self._login(self.owner)
        specialized_urls = [
            "dashboard:order-list",
            "dashboard:return-list",
            "dashboard:invoice-list",
            "dashboard:payment-list",
            "dashboard:customer-list",
            "dashboard:segment-list",
            "dashboard:segment-add",
            "dashboard:campaign-list",
            "dashboard:campaign-add",
            "dashboard:coupon-list",
            "dashboard:category-list",
            "dashboard:brand-list",
            "dashboard:attribute-list",
            "dashboard:inventory-list",
            "dashboard:warehouse-list",
            "dashboard:collection-list",
            "dashboard:journal-list",
            "dashboard:report-list",
            "dashboard:audit-log-list",
            "dashboard:settings",
            "dashboard:settings-messaging",
            "dashboard:notification-templates",
            "dashboard:import-list",
            "dashboard:export-list",
            "dashboard:staff-list",
            "dashboard:subscription-overview",
            "dashboard:billing-overview",
        ]
        for url_name in specialized_urls:
            with self.subTest(url=url_name):
                resp = self.client.get(reverse(url_name))
                self.assertEqual(resp.status_code, 200, f"Expected 200 for {url_name}")
                self.assertIn("admin_wp05.css?v=20261226-wp05-v2", resp.content.decode("utf-8"))

        # Verify domain settings page renders cleanly with zero regression
        domain_resp = self.client.get(reverse("dashboard:settings") + "?section=domain")
        self.assertEqual(domain_resp.status_code, 200)

    def test_role_permissions_still_enforced_on_specialized_pages(self):
        # Catalog manager cannot access staff list, billing, or orders
        self._login(self.catalog_manager)
        for restricted in ("dashboard:staff-list", "dashboard:billing-overview", "dashboard:order-list"):
            with self.subTest(role="catalog_manager", url=restricted):
                resp = self.client.get(reverse(restricted))
                self.assertIn(resp.status_code, (302, 403), f"Expected denial for {restricted}")

        # Order manager can access orders & customers, cannot access staff list
        self._login(self.order_manager)
        self.assertEqual(self.client.get(reverse("dashboard:order-list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("dashboard:customer-list")).status_code, 200)
        self.assertIn(self.client.get(reverse("dashboard:staff-list")).status_code, (302, 403))

        # Content editor cannot access customers, reports, or staff list
        self._login(self.content_editor)
        for restricted in ("dashboard:customer-list", "dashboard:report-list", "dashboard:staff-list"):
            with self.subTest(role="content_editor", url=restricted):
                resp = self.client.get(reverse(restricted))
                self.assertIn(resp.status_code, (302, 403), f"Expected denial for {restricted}")

        # Analyst can view reports & customers, cannot access staff list
        self._login(self.analyst)
        self.assertEqual(self.client.get(reverse("dashboard:report-list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("dashboard:customer-list")).status_code, 200)
        self.assertIn(self.client.get(reverse("dashboard:staff-list")).status_code, (302, 403))
