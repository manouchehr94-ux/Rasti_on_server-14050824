from django.template import Context
from django.test import SimpleTestCase, override_settings

from apps.stores.models import Store
from apps.storefront_builder.composition_design import (
    design_declarations, merge_design_system, style_color,
)
from apps.storefront_builder.composition_schema import CompositionError, validate_composition
from apps.storefront_builder.services.composition_commands import transform_document
from apps.storefront_builder.services.v4_composition_import import convert_v4_template
from apps.storefront_builder.templatetags.sfb_composition import composition_document_region


@override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
class CompositionDesignTests(SimpleTestCase):
    def setUp(self):
        self.store = Store(pk=1)

    def convert_design(self, *, extra_nodes=(), detached=False):
        def region(identity, children=()):
            return {
                "id": identity, "type": "container", "name": identity,
                "layoutMode": "flex-col", "props": {}, "children": list(children),
                "styles": {"base": {"backgroundColor": "token:surface"}},
            }

        return convert_v4_template({
            "schemaVersion": "3.0-rastisi-universal-composition",
            "activePageId": "home",
            "designSystem": {
                "colors": {"text": "#123", "surface": "#abcdef", "accent": "rgba(16, 23, 42, .5)"},
                "typography": {"bodyFont": "'Vazirmatn', 'Segoe UI', Tahoma, sans-serif", "headingFont": "Georgia, serif"},
            },
            "sharedRegions": {"header": region("header"), "footer": region("footer")},
            "pages": [{
                "id": "home", "slug": "/", "name": "Home", "headerMode": "shared", "footerMode": "shared",
                "body": region("body", [{
                    "id": "message", "name": "Message", "type": "text", "children": [],
                    "props": {"text": "Design token fixture"},
                    "styles": {"base": {"color": "token:text"}, "mobile": {"color": "token:accent"}},
                }, *extra_nodes]),
                **({"customHeader": region("detached")} if detached else {}),
            }],
        })[1]

    def test_imported_palette_typography_and_responsive_references_survive_rendering(self):
        imported = self.convert_design()
        validate_composition(imported)
        for placement in ("shared_header", "home_start", "shared_footer"):
            with self.subTest(placement=placement):
                for mode in ("editor", "draft", "published"):
                    rendered = composition_document_region(Context({}), self.store, imported, mode, placement)
                    self.assertIn("--sfb-r4-token-surface:#abcdef", rendered)
                    self.assertIn("--sfb-r4-token-text:#112233", rendered)
                    self.assertIn("--sfb-r4-token-accent:#10172a80", rendered)
                    self.assertIn("--sfbc-system-heading-font:Georgia, serif", rendered)
                    self.assertIn(style_color("token:surface"), rendered)
                    if placement == "home_start":
                        self.assertIn("--sfbc-color-base:" + style_color("token:text"), rendered)
                        self.assertIn("--sfbc-color-mobile:" + style_color("token:accent"), rendered)

    def test_import_preserves_heading_levels_safe_links_and_detached_regions(self):
        for level in ("h1", "h2", "h3", "h4"):
            with self.subTest(level=level):
                nodes = [
                    {"id": "heading", "name": "Heading", "type": "heading", "children": [],
                     "props": {"text": "Semantics", "level": level}, "styles": {}},
                    {"id": "link", "name": "Link", "type": "link", "children": [],
                     "props": {"label": "External", "href": "https://example.com/", "target": "_blank"}, "styles": {}},
                ]
                document = self.convert_design(extra_nodes=nodes, detached=True)
                validate_composition(document)
                self.assertEqual(document["pages"]["/"]["header"], "shared")
                detached = next(region for region in document["regions"].values()
                                if region["placement"] == "page:/:header")
                self.assertEqual(detached["nodes"][detached["root"]]["name"], "detached")
                html = composition_document_region(Context({}), self.store, document, "published", "page:/:body")
                self.assertIn(f"<{level}>Semantics</{level}>", html)
                self.assertIn('target="_blank" rel="noopener noreferrer"', html)
                nodes[1]["props"]["href"] = "javascript:alert(1)"
                with self.assertRaisesRegex(CompositionError, "unsafe_url"):
                    validate_composition(self.convert_design(extra_nodes=nodes))

    def test_shared_edit_preserves_source_and_accepts_typography_reset(self):
        imported = self.convert_design()
        for field, patch, declaration in (
            ("colors", {"text": "#071122"}, "--sfb-r4-token-text:#071122"),
            ("typography", {"body": "georgia"}, "font-family:Georgia, serif"),
        ):
            with self.subTest(field=field):
                updated = transform_document(store=self.store, source=imported, mutation={
                    "type": "composition.design_system", "field": field, "patch": patch,
                })
                self.assertEqual(imported["regions"], updated["regions"])
                self.assertIn(declaration, design_declarations(updated))
                self.assertNotIn(declaration, design_declarations(imported))
        reset = transform_document(store=self.store, source=imported, mutation={
            "type": "composition.design_system", "field": "typography", "patch": {"heading": None},
        })
        self.assertNotIn("--sfbc-system-heading-font:", design_declarations(reset))

    def test_unsafe_properties_fail_before_css_rendering(self):
        base = {"schema_version": 1, "regions": {}}
        for field, patch in (
            ("colors", {"primary": "red;display:none"}),
            ("colors", {"primary": "token:other"}),
            ("colors", {"a:color": "#abcdef"}),
            ("typography", {"heading": "url(https://example.com/font)"}),
            ("typography", {"missing": None}),
        ):
            with self.subTest(field=field, patch=patch), self.assertRaises(CompositionError):
                transform_document(store=self.store, source=base, mutation={
                    "type": "composition.design_system", "field": field, "patch": patch,
                })

    def test_gallery_merge_preserves_current_colours_fonts_and_fallbacks(self):
        original = self.convert_design()
        equal = merge_design_system(original, {"design_system": {"colors": {"text": "#112233", "other": "#765432"}}})
        self.assertEqual(equal["colors"]["other"], "#765432")
        self.assertEqual(equal["typography"], original["design_system"]["typography"])
        fallback = {key: value for key, value in original.items() if key != "design_system"}
        for current, incoming in (
            (original, {"colors": {"text": "#222222"}}),
            (original, {"typography": {"heading": "tahoma"}}),
            (fallback, {"colors": {"accent": "#abcdef"}}),
            (fallback, {"typography": {"body": "georgia"}}),
        ):
            with self.subTest(incoming=incoming), self.assertRaisesRegex(ValueError, "design_conflict"):
                merge_design_system(current, {"design_system": incoming})
