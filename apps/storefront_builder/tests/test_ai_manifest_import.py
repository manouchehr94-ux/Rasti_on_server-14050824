"""Unit and security tests for Universal AI Template Manifest v0.2 validator & compiler."""

from django.test import SimpleTestCase

from apps.storefront_builder.composition_schema import validate_composition
from apps.storefront_builder.services.ai_manifest_import import (
    MANIFEST_FORMAT,
    ManifestImportError,
    build_capability_snapshot_v02,
    validate_and_compile_ai_manifest,
)


class AiManifestImportTests(SimpleTestCase):
    def _valid_manifest(self):
        return {
            "format": MANIFEST_FORMAT,
            "manifest_version": "0.2",
            "metadata": {"name": "قالب هوشمند فروشگاهی", "industry": "مد", "style": "مینیمال"},
            "design_system": {
                "colors": {"primary": "#6d28d9", "surface": "#f8fafc"},
                "typography": {"bodyFont": "vazirmatn", "headingFont": "vazirmatn"},
            },
            "shared_regions": {
                "header": {
                    "stable_id": "rastisi.node.container",
                    "layout_mode": "flex-row",
                    "children": [
                        {"stable_id": "rastisi.node.logo", "props": {"text": "فروشگاه", "href": "/"}, "binding": "rastisi.data.store.branding"},
                        {"stable_id": "rastisi.node.search", "props": {"placeholder": "جستجو"}, "binding": "rastisi.data.catalog.search"},
                        {"stable_id": "rastisi.node.cart", "props": {"label": "سبد خرید"}, "binding": "rastisi.data.cart"},
                    ],
                },
            },
            "pages": [
                {
                    "slug": "/",
                    "name": "خانه",
                    "body": {
                        "stable_id": "rastisi.node.structure.section",
                        "layout_mode": "flex-col",
                        "children": [
                            {"stable_id": "rastisi.node.heading", "props": {"text": "فصل جدید", "level": "h1"}},
                            {"stable_id": "rastisi.node.icon", "props": {"key": "RS-0185", "label": "سبد"}},
                            {
                                "stable_id": "rastisi.node.container",
                                "product_slot": 0,
                                "children": [
                                    {"stable_id": "rastisi.node.product-title", "binding": "rastisi.data.product.card"},
                                    {"stable_id": "rastisi.node.product-price", "binding": "rastisi.data.product.price"},
                                    {"stable_id": "rastisi.node.wishlist", "binding": "rastisi.data.wishlist"},
                                    {"stable_id": "rastisi.node.add-to-cart", "props": {"label": "افزودن"}},
                                ],
                            },
                        ],
                    },
                },
            ],
        }

    def test_valid_v02_manifest_compiles_to_validated_native_r4_document_with_bound_products(self):
        metadata, document = validate_and_compile_ai_manifest(
            self._valid_manifest(), product_slots={"0": 42},
        )
        validate_composition(document)
        self.assertEqual(metadata["name"], "قالب هوشمند فروشگاهی")
        self.assertEqual(document["design_system"]["colors"]["primary"], "#6d28d9")
        nodes = [n for r in document["regions"].values() for n in r["nodes"].values()]
        self.assertTrue(any(n["type"] == "icon" and n["props"]["key"] == "RS-0185" for n in nodes))
        # Product-bound children explicitly receive product_id=42 from resolved active product_slot
        price_node = next(n for n in nodes if n["type"] == "product_price")
        wishlist_node = next(n for n in nodes if n["type"] == "wishlist")
        self.assertEqual(price_node["product_id"], 42)
        self.assertEqual(wishlist_node["product_id"], 42)

    def test_rejects_silent_binding_loss_and_mismatched_or_unslotted_bindings(self):
        # Section-only binding on a composition node must be rejected, not silently dropped
        m_section = self._valid_manifest()
        m_section["pages"][0]["body"]["children"][0]["binding"] = "rastisi.data.catalog.categories"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(m_section, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_binding_not_supported_on_composition_node")

        # Node-type mismatch (product.price on a heading)
        m_mismatch = self._valid_manifest()
        m_mismatch["pages"][0]["body"]["children"][0]["binding"] = "rastisi.data.product.price"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(m_mismatch, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_binding_node_mismatch")

        # Product binding without an active product_slot (neither own nor inherited)
        m_unslotted = self._valid_manifest()
        m_unslotted["pages"][0]["body"]["children"].append(
            {"stable_id": "rastisi.node.product-price", "binding": "rastisi.data.product.price"},
        )
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(m_unslotted, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_binding_requires_product_slot")

    def test_rejects_unsupported_version_unknown_stable_id_and_unknown_binding(self):
        bad_ver = self._valid_manifest()
        bad_ver["manifest_version"] = "9.9"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(bad_ver, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_unsupported_version")

        bad_node = self._valid_manifest()
        bad_node["pages"][0]["body"]["children"][0]["stable_id"] = "rastisi.node.evil-widget"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(bad_node, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_unknown_stable_id")

        bad_bind = self._valid_manifest()
        bad_bind["pages"][0]["body"]["children"][0]["binding"] = "rastisi.data.raw.users"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(bad_bind, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_unknown_data_binding")

    def test_rejects_template_expressions_raw_models_scripts_unsafe_urls_and_tenant_refs(self):
        m1 = self._valid_manifest()
        m1["pages"][0]["body"]["children"][0]["props"]["text"] = "{{ request.user.password }}"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(m1, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_forbidden_expression")

        m2 = self._valid_manifest()
        m2["pages"][0]["body"]["children"][0]["props"]["text"] = "ShopSettings.melipayamak_password"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(m2, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_forbidden_model_reference")

        m3 = self._valid_manifest()
        m3["shared_regions"]["header"]["children"][0]["props"]["href"] = "http://evil.example/steal"
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(m3, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_unsafe_url")

        m4 = self._valid_manifest()
        m4["pages"][0]["body"]["children"][0]["props"]["store_id"] = 999
        with self.assertRaises(ManifestImportError) as exc:
            validate_and_compile_ai_manifest(m4, product_slots={"0": 42})
        self.assertEqual(exc.exception.code, "manifest_unvalidated_tenant_reference")

    def test_live_capability_snapshot_v02_matches_exact_registry_counts(self):
        snap = build_capability_snapshot_v02()
        self.assertEqual(snap["snapshot_version"], "0.2.0")
        self.assertEqual(snap["counts"]["composition_operations"], 25)
        self.assertEqual(snap["counts"]["registered_sections"], 40)
        self.assertEqual(snap["counts"]["registered_storefront_templates"], 69)
        self.assertEqual(snap["counts"]["row_container_presets"], 9)
        self.assertEqual(snap["counts"]["appearance_templates"], 10)
        self.assertEqual(snap["counts"]["global_regions"], 3)
        self.assertEqual(snap["counts"]["global_variants"], 53)
        self.assertEqual(snap["counts"]["premium_v3_icons"], 335)
        self.assertIn("composition.design_system", snap["composition_operations"])
        self.assertIn("registered_section.update_settings", snap["master_only_mutations"])
        self.assertIn("rastisi.data.wishlist", snap["data_bindings"])
        self.assertIn("rastisi.data.catalog.search", snap["data_bindings"])
