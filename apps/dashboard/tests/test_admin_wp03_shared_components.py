"""WP-03 V2 regression tests: Store Admin Shared UI Components & Design System.

Verifies Palette B component unification, disabled-state WCAG AA contract
(no element opacity fade on disabled controls), semantic alert classes,
R01 form-wrapped & direct modal scrolling layout, R02 topmost modal/focus
coordination & reduced-motion support, R03 shared CSS scoping (:where(.admin-body)
and exclusions for .pe-prototype, .ck, .invoice), pager markup, and live
rendered screens without altering backend business logic or contracts.
"""

from pathlib import Path
import re
import hashlib

from django.test import SimpleTestCase
from django.urls import reverse

from apps.core.tests.css_tokens import iter_rules
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase


REPO_ROOT = Path(__file__).resolve().parents[3]
ADMIN_UI_CSS = REPO_ROOT / "apps/dashboard/static/css/admin_ui.css"
ADMIN_UI_JS = REPO_ROOT / "apps/dashboard/static/js/admin_ui.js"
BASE_ADMIN_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/base_admin.html"
PAGER_HTML = REPO_ROOT / "apps/dashboard/templates/dashboard/partials/pager.html"


class WP03StaticDesignSystemTests(SimpleTestCase):
    def test_admin_ui_css_unifies_shared_components_on_palette_b_tokens(self):
        css = ADMIN_UI_CSS.read_text(encoding="utf-8")
        for token in (
            "--bg-surface",
            "--bg-subtle",
            "--bg-input",
            "--bg-hover",
            "--border-strong",
            "--accent-btn",
            "--accent-btn-hover",
            "--ok-bg",
            "--ok-text",
            "--warn-bg",
            "--warn-text",
            "--err-bg",
            "--err-text",
            "--info-bg",
            "--info-text",
            "--disabled-bg",
            "--disabled-ink",
            "--r-sm",
            "--r-md",
            "--r-lg",
        ):
            self.assertIn(token, css, f"Missing Palette B token {token} in admin_ui.css")

    def test_no_disabled_control_fades_text_with_element_opacity(self):
        css = ADMIN_UI_CSS.read_text(encoding="utf-8")
        offenders = []
        for selector, decls in iter_rules(css):
            if not re.search(r":disabled|\[disabled\]|\[aria-disabled", selector):
                continue
            opacity = decls.get("opacity")
            if opacity is not None and float(opacity) < 0.9:
                offenders.append(f"{selector} {{opacity:{opacity}}}")
        self.assertFalse(offenders, f"Disabled rules must use explicit tokens, not opacity: {offenders}")

    def test_no_page_level_overflow_masking_in_admin_ui_css(self):
        css = ADMIN_UI_CSS.read_text(encoding="utf-8")
        for selector, decls in iter_rules(css):
            if re.search(r"(^|[\s,])(\.main|\.content|body|html)([\s,]|$)", selector):
                for prop in ("overflow-x", "overflow"):
                    val = decls.get(prop, "")
                    if "au-management-open" in selector:
                        continue
                    self.assertNotIn("hidden", val, f"Disallowed page overflow hiding on {selector}")
                    self.assertNotIn("clip", val, f"Disallowed page overflow clipping on {selector}")

    def test_shared_component_states_and_r01_modal_form_scroll_rules(self):
        css = ADMIN_UI_CSS.read_text(encoding="utf-8")
        for selector_fragment in (
            ":where(.admin-body) .btn-primary",
            ":where(.admin-body) .btn-danger",
            ':where(.admin-body) .btn[aria-busy="true"]',
            ":where(.admin-body) .bulk-toolbar",
            ":where(.admin-body) .pagination",
            ":where(.admin-body) .alert-info",
            ":where(.admin-body) .alert-warning",
            ":where(.admin-body) .alert-error",
            ":where(.admin-body) .alert-success",
            ":where(.admin-body) .toast",
            ":where(.admin-body) .empty-state",
            ":where(.admin-body) .au-loading",
            ":where(.admin-body) .au-error-state",
            "font-variant-numeric: tabular-nums",
            # R01: form-wrapped & direct modal scrolling + compact landscape
            ":where(.admin-body) #admin-modal-content > form",
            ":where(.admin-body) .modal > form",
            "overscroll-behavior: contain",
            "@media (max-height: 500px)",
            # R02: reduced-motion support for spinners and transitions
            "@media (prefers-reduced-motion: reduce)",
        ):
            self.assertIn(selector_fragment, css)

    def test_r03_shared_css_uses_low_specificity_and_protects_specialized_surfaces(self):
        css = ADMIN_UI_CSS.read_text(encoding="utf-8")
        # Ensure broad .admin-body .btn / .card / .table-wrap do not carry 0,2,0 specificity
        # that would clobber .pe-prototype / .cw scoped rules.
        for forbidden in (
            "\n.admin-body .btn ",
            "\n.admin-body .btn,",
            "\n.admin-body .card ",
            "\n.admin-body .card,",
            "\n.admin-body .table-wrap",
        ):
            self.assertNotIn(forbidden, css, f"Found high-specificity selector {forbidden!r} in admin_ui.css")
        for exclusion in (".pe-prototype", ".ck-content", ".invoice"):
            self.assertIn(exclusion, css, f"Expected R03 scope exclusion for {exclusion} in admin_ui.css")

    def test_r02_admin_ui_js_provides_topmost_modal_coordination_and_focus_restore(self):
        js = ADMIN_UI_JS.read_text(encoding="utf-8")
        for marker in (
            "function getGenericOverlayHost(",
            "function getTopmostModal(",
            "function setBackgroundInertForGenericModal(",
            "function resolveFallbackFocusTarget(",
            "function trapTab(",
            "function restoreFocus(",
            "function initGenericModalHost(",
            "window.RastiAdminUI",
            "details.products-more[open]",
            "htmx:beforeRequest",
            "htmx:afterRequest",
            "aria-busy",
        ):
            self.assertIn(marker, js)

    def test_base_admin_uses_semantic_alerts_v2_assets_and_modal_escape_guard(self):
        html = BASE_ADMIN_HTML.read_text(encoding="utf-8")
        self.assertIn("{% static_v 'css/admin_ui.css' %}", html)
        self.assertIn("admin_ui.js' %}?v=20261225-wp03-v2", html)
        self.assertIn('class="alert alert-info" data-testid="trial-banner"', html)
        self.assertNotIn("background:#e8f3ff;color:#0b3d75", html)
        self.assertNotIn("#fde8e8;color:#9b1c1c", html)
        self.assertIn('class="overlay" role="dialog" aria-modal="true"', html)
        self.assertIn("data-product-image-uploading", html)
        self.assertIn("!document.querySelector('dialog[open], #adminV2CommandPalette.open')", html)

    def test_pager_partial_uses_shared_pagination_class(self):
        html = PAGER_HTML.read_text(encoding="utf-8")
        self.assertIn('<nav class="pagination" aria-label="صفحه‌بندی">', html)
        self.assertIn('class="pagination-summary"', html)


class WP03RenderedPagesTests(PermissionEnforcementTestCase):
    def test_key_admin_screens_render_with_wp03_v2_assets_and_modal_shell(self):
        self._login(self.owner)
        urls = [
            reverse("dashboard:product-list"),
            reverse("dashboard:order-list"),
            reverse("dashboard:customer-list"),
            reverse("dashboard:brand-list"),
            reverse("dashboard:attribute-list"),
            reverse("dashboard:settings"),
            reverse("dashboard:settings") + "?section=integrations&view=analytics",
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Unexpected status on {url}")
            body = resp.content.decode("utf-8")
            self.assertIn("admin_ui.css?v=" + hashlib.sha1(ADMIN_UI_CSS.read_bytes()).hexdigest()[:10], body)
            self.assertIn("admin_ui.js?v=20261225-wp03-v2", body)
            self.assertIn('class="overlay" role="dialog" aria-modal="true"', body)
