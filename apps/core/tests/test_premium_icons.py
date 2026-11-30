"""Regression coverage for the approved SVG registry and its template consumers."""

import re
from pathlib import Path
from xml.etree import ElementTree

from django.contrib.staticfiles import finders
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from apps.core.premium_icons import ASSET_DIR, CANONICAL_IDS, icon_url, render_icon, resolve_icon
from apps.dashboard.navigation import SECTIONS
from apps.storefront_builder import icon_registry

SVG_NS = "{http://www.w3.org/2000/svg}"
ELEMENTS = {"svg", "defs", "linearGradient", "stop", "path", "ellipse", "g", "circle", "rect", "polygon"}
ATTRIBUTES = set("""
    viewBox fill fill-opacity stroke stroke-width stroke-opacity stroke-linecap
    stroke-linejoin gradientUnits id x1 x2 y1 y2 offset stop-color stop-opacity
    d cx cy r rx ry x y width height transform points
""".split())
DEFINITION = re.compile(r"[a-zA-Z][\w-]*")
PAINT_REF = re.compile(r"url\(#([a-zA-Z][\w-]*)\)")


class PremiumIconsTests(SimpleTestCase):
    def test_approved_assets_are_local_inert_svg_and_all_references_resolve(self):
        self.assertEqual(len(CANONICAL_IDS), 335)
        for canonical in sorted(CANONICAL_IDS):
            with self.subTest(icon=canonical):
                path = finders.find(f"{ASSET_DIR}/{canonical}.svg")
                self.assertIsNotNone(path)
                source = Path(path).read_text(encoding="utf-8")
                self.assertNotIn("<!", source)
                self.assertNotIn("<?", source)
                root = ElementTree.fromstring(source)
                self.assertEqual(root.tag, SVG_NS + "svg")
                dimensions = [float(part) for part in root.attrib["viewBox"].split()]
                self.assertEqual(len(dimensions), 4)
                self.assertGreater(min(dimensions[2:]), 0)
                ids, refs = set(), set()
                for element in root.iter():
                    self.assertIn(element.tag, {SVG_NS + name for name in ELEMENTS})
                    self.assertLessEqual(set(element.attrib), ATTRIBUTES)
                    self.assertFalse((element.text or "").strip())
                    self.assertFalse((element.tail or "").strip())
                    for name, value in element.attrib.items():
                        if name == "id":
                            self.assertRegex(value, DEFINITION)
                            self.assertNotIn(value, ids)
                            ids.add(value)
                        if name in {"fill", "stroke", "stop-color"}:
                            match = PAINT_REF.fullmatch(value)
                            if match:
                                refs.add(match[1])
                            else:
                                self.assertRegex(value, r"^(?:none|currentColor|#[a-fA-F0-9]{3,8}|white|black)$")
                self.assertLessEqual(refs, ids)

    def test_lookup_resolves_ids_aliases_exact_unicode_and_namespaced_keys(self):
        self.assertEqual(resolve_icon("RS-0003"), "RS-0003")
        self.assertEqual(resolve_icon("RS-0340"), "RS-0003")
        self.assertEqual(resolve_icon("🌐"), "RS-0003")
        self.assertEqual(resolve_icon("🛠️"), "RS-0187")
        self.assertEqual(resolve_icon("☀︎"), "RS-0254")
        self.assertEqual(resolve_icon("☀️"), "RS-0254")
        self.assertIsNone(resolve_icon("⌨"))
        self.assertEqual(resolve_icon("tag", namespace="platform-admin"), "RS-0060")
        self.assertEqual(resolve_icon("i-sun", namespace="public"), "RS-0254")
        self.assertIsNone(resolve_icon("🌐 label"))
        self.assertIsNone(resolve_icon("RS-0411"))
        self.assertIsNone(resolve_icon("RS-0446"))
        self.assertIsNone(resolve_icon("RS-0447"))

    def test_merchant_sidebar_uses_the_verified_composite_slots(self):
        expected = {
            "dashboard": "RS-0322", "orders": "RS-0182", "products": "RS-0119",
            "finance": "RS-0339", "customers": "RS-0078", "marketing": "RS-0039",
            "store": "RS-0317", "reports": "RS-0104", "studio": "RS-0289",
            "settings": "RS-0267",
        }
        self.assertEqual(
            {section.key: resolve_icon(section.icon, namespace="merchant-sidebar") for section in SECTIONS},
            expected,
        )

    def test_unknown_keys_and_field_values_have_safe_fallbacks(self):
        unknown = '<svg onload="alert(1)"></svg>'
        self.assertEqual(icon_url(unknown), icon_url("RS-0102"))
        self.assertEqual(icon_url("../../foo", fallback=None), "")
        self.assertIn('data-premium-icon="RS-0102"', render_icon(unknown))
        output = Template("{% load premium_icons %}{{ value|field_icon }}").render(Context({"value": unknown}))
        self.assertEqual(output, "&lt;svg onload=&quot;alert(1)&quot;&gt;&lt;/svg&gt;")
        self.assertNotIn('class="" onload=', render_icon("RS-0003", css_class='" onload="bad'))

    def test_duplicate_and_alias_instances_have_separate_gradients(self):
        instances = [render_icon(key) for key in ("RS-0003", "RS-0003", "RS-0340")]
        ids = set()
        for instance in instances:
            fragment = ElementTree.fromstring(instance)
            gradient = fragment.find(".//" + SVG_NS + "linearGradient")
            own_id = gradient.attrib["id"]
            self.assertNotIn(own_id, ids)
            self.assertIn(f"url(#{own_id})", instance)
            ids.add(own_id)

    def test_wishlist_state_follows_the_existing_product_membership(self):
        for selected, state in ((False, "outline"), (True, "filled")):
            page = render_to_string("customers/partials/wishlist_button.html", {
                "product": {"id": 1, "slug": "preview"},
                "wishlisted_product_ids": {1} if selected else set(),
            })
            self.assertIn(f'data-premium-icon="RS-0445-{state}"', page)
            self.assertIn(f'aria-pressed="{str(selected).lower()}"', page)

    def test_directional_geometry_and_automatic_theme_contrast(self):
        left = ElementTree.fromstring(render_icon("RS-0299"))
        right = ElementTree.fromstring(render_icon("RS-0304"))
        self.assertIn("L8.5 12", left.find(".//" + SVG_NS + "path").attrib["d"])
        self.assertIn("L15.5 12", right.find(".//" + SVG_NS + "path").attrib["d"])
        auto = ElementTree.fromstring(render_icon("i-auto", namespace="public"))
        self.assertEqual(auto.attrib["stroke"], "currentColor")
        self.assertEqual(auto.find(SVG_NS + "path").attrib["fill"], "currentColor")

    def test_existing_merchant_color_contract_and_unknown_key(self):
        self.assertIn('stroke="currentColor"', icon_registry.icon_svg("gift"))
        self.assertEqual(icon_registry.icon_svg("unregistered"), "")


class PremiumIconConsumerTests(SimpleTestCase):
    def test_studio_server_and_javascript_share_approved_static_urls(self):
        from apps.storefront_builder.studio_icons import icon_svg, studio_icon_urls

        urls = studio_icon_urls()
        self.assertEqual(urls["chevron"], icon_url("RS-0311"))
        self.assertIn(urls["columns"], icon_svg("columns"))
        self.assertNotIn("<path", icon_svg("columns"))

    def test_storefront_header_is_deterministic_and_isolates_icon_paint(self):
        template = "storefront_builder/partials/global_header/_shared/icon.html"
        context = {"name": "search"}
        first = render_to_string(template, context)
        self.assertEqual(render_to_string(template, context), first)
        self.assertIn('<image href="/static/rastisi/icons/v3/RS-0131.svg"', first)
        self.assertNotIn("<path", first)
