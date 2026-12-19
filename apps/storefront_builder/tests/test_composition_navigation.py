from django.template import Context
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from apps.stores.models import Store
from apps.storefront_builder.composition_schema import CompositionError, validate_composition
from apps.storefront_builder.services.composition_commands import transform_document
from apps.storefront_builder.services.v4_composition_import import convert_v4_template
from apps.storefront_builder.templatetags.sfb_composition import composition_document_region


@override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
class CompositionNavigationTests(SimpleTestCase):
    store = Store(pk=1)

    def convert(self, kind, props):
        def node(name, kind="container", props=None, children=None):
            return {
                "id": name, "name": name, "type": kind, "props": props or {}, "children": children or [],
                "layoutMode": "flex-row", "styles": {},
            }

        return convert_v4_template({
            "schemaVersion": "3.0-rastisi-universal-composition",
            "activePageId": "home",
            "pages": [{
                "id": "home", "name": "Home", "slug": "/", "headerMode": "shared", "footerMode": "shared",
                "body": node("body", children=[node("atom", kind, props, (
                    [node("menuitem", "menu_item", {"label": "Authored", "pageTarget": "home"})]
                    if kind == "menu" else []
                ))]),
            }],
            "sharedRegions": {"header": node("header"), "footer": node("footer")},
            "designSystem": {"colors": {}},
        })[1]

    def render(self, document, mode="published"):
        return composition_document_region(Context({"SHOP_NAME": "Tenant mark"}), self.store, document, mode, "home_start")

    def test_imported_atoms_keep_labels_icons_and_storefront_actions(self):
        for kind, props, expected in (
            ("logo", {"text": "Brand editor", "pageTarget": "home"}, ('href="/"', "Brand editor")),
            ("link", {"label": "Link", "href": "https://example.com/", "icon": "star"},
             ('href="https://example.com/"', "RS-0256.svg")),
            ("social_link", {"label": "Contact", "href": "https://wa.me/example", "platform": "whatsapp"},
             ("sfb-composition-social-icon", 'href="https://wa.me/example"')),
            ("icon", {"icon": "search", "size": 28}, ("RS-0131.svg", "width:28px;height:28px")),
            ("search", {"placeholder": "Find a product"},
             ('action="' + reverse("catalog:product-list") + '"', 'placeholder="Find a product"')),
            ("account", {"label": "My profile"}, ("loginOpen = true", "My profile")),
            ("cart", {"label": "My basket"}, ('href="' + reverse("cart:detail") + '"', "My basket")),
            ("menu", {}, ('role="navigation"', "Authored", 'href="/"')),
        ):
            with self.subTest(kind=kind):
                document = self.convert(kind, props)
                validate_composition(document)
                html = self.render(document)
                for fragment in expected:
                    self.assertIn(fragment, html)
                if kind in {"account", "cart", "search"}:
                    draft = self.render(document, "draft")
                    self.assertNotIn(expected[0], draft)
                    self.assertIn(expected[1], draft)

    def test_commerce_fallbacks_and_authorable_menu_remain_distinct(self):
        document = self.convert("text", {"text": "Fixture"})
        region_id, region = next((key, region) for key, region in document["regions"].items()
                                 if region["placement"] == "home_start")
        cell = region["nodes"][region["root"]]["children"][0]
        for kind, fields in (("menu", {}), ("logo", {}), ("menu", {"authored_menu": True})):
            document = transform_document(store=self.store, source=document, mutation={
                "type": "composition.insert", "region_id": region_id, "parent_cell_id": cell,
                "element_type": kind, "props": {}, **fields,
            })
        nodes = document["regions"][region_id]["nodes"]
        self.assertIn("menu", [node["type"] for node in nodes.values()])
        menu = next(node for node in nodes.values() if node.get("structure") == "menu")
        self.assertEqual(menu["layout"]["axis"], "flex_row")
        child_links = nodes[menu["children"][0]]["children"]
        self.assertEqual([nodes[key]["props"]["link"]["value"] for key in child_links], ["/", "/products/"])
        self.assertIn("Tenant mark", self.render(document))

    def test_unregistered_icon_and_external_logo_destination_are_rejected(self):
        for kind, props in (
            ("icon", {"icon": 'https://example.com/icon.svg'}),
            ("link", {"label": "Link", "href": "https://example.com/", "icon": "<svg>"}),
            ("logo", {"text": "External", "href": "https://example.com/"}),
        ):
            with self.subTest(kind=kind), self.assertRaises(CompositionError):
                self.convert(kind, props)
