from django.contrib.staticfiles import finders
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from PIL import Image

from apps.core.templatetags.provider_logos import BRAND_CODES, provider_logo
from apps.orders.gateways.registry import registered_codes, is_online_gateway
from apps.orders.services.shipping_service import DEFAULT_SHIPPING_METHODS


class ProviderLogoTests(SimpleTestCase):
    def test_every_registered_online_provider_has_a_local_logo(self):
        self.assertEqual(BRAND_CODES["payment"], {
            code for code in registered_codes() if is_online_gateway(code)
        })
        for code in BRAND_CODES["payment"]:
            self.assertIn(f'data-provider-brand="{code}"', provider_logo("payment", code))

    def test_every_named_carrier_has_a_local_logo(self):
        generics = {"motor-courier", "pickup", "cargo", "other"}
        self.assertEqual(BRAND_CODES["shipping"], {
            item["slug"] for item in DEFAULT_SHIPPING_METHODS
        } - generics)
        for code in generics:
            self.assertEqual(provider_logo("shipping", code), "")

    def test_all_brand_images_resolve_and_are_bounded_raster_assets(self):
        for codes in BRAND_CODES.values():
            for code in codes:
                with self.subTest(code=code):
                    path = finders.find(f"rastisi/provider-logos/{code}.png")
                    self.assertTrue(path)
                    with Image.open(path) as image:
                        self.assertEqual(image.format, "PNG")
                        self.assertLessEqual(max(image.size), 240)
                        self.assertGreaterEqual(min(image.size), 30)
                        image.verify()

    def test_unknown_wrong_kind_and_generic_methods_never_claim_a_brand(self):
        for kind, code in (("payment", "card_to_card"), ("payment", "cod"),
                           ("payment", "zarin"), ("payment", "payping"),
                           ("payment", "post"), ("shipping", "zibal"),
                           ("shipping", "post-custom"), ("payment", "../../x"),
                           ("payment", '"><script>alert(1)</script>'), ("unknown", "post"),
                           ("shipping", None)):
            with self.subTest(kind=kind, code=code):
                self.assertEqual(provider_logo(kind, code), "")

    def test_template_markup_is_decorative_local_and_preserves_aspect_ratio(self):
        html = Template('{% load provider_logos %}{% provider_logo "payment" code %} زیبال').render(
            Context({"code": "zibal"}))
        self.assertIn('data-provider-brand="zibal"', html)
        self.assertIn('rastisi/provider-logos/zibal.png', html)
        self.assertIn('alt=""', html)
        self.assertIn('object-fit:contain', html)
        self.assertNotIn("https://", html)

    def test_platform_admin_logo_uses_stylesheet_not_inline_style(self):
        html = Template('{% load provider_logos %}{% provider_logo "payment" "zibal" False %}').render(Context())
        self.assertIn('data-provider-brand="zibal"', html)
        self.assertIn('class="rs-provider-logo"', html)
        self.assertNotIn(' style=', html)

    def test_live_composition_checkout_uses_brand_without_affecting_choice(self):
        for kind, code, row_field, node_kind, control in (
            ("shipping", "tipax", "method", "checkout_shipping", "ship"),
            ("payment", "zibal", "gateway", "checkout_payment", "pay"),
        ):
            obj = {"id": 42, "slug": code, "name": code, "cost": 0}
            context = {
                "node": {"kind": node_kind, "props": {}},
                "commercial": {"live": True, f"{kind}_rows": [
                    {row_field: obj, "selected": True},
                ]},
            }
            with self.subTest(kind=kind):
                html = render_to_string("storefront_builder/composition/commercial_component.html", context)
                self.assertIn(f'data-provider-brand="{code}"', html)
                self.assertIn(f'name="{control}" value="42" checked', html)
                context["commercial"]["live"] = False
                self.assertNotIn("data-provider-brand", render_to_string(
                    "storefront_builder/composition/commercial_component.html", context))
