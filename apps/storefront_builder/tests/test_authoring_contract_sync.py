"""Batch 2 contract tests: live authoring contract, Capability Snapshot v0.2, and zero-drift CI verification."""

from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from apps.stores.models import Store
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..composition_schema import ELEMENT_TYPES, validate_composition
from ..services import ai_manifest_import, authoring_contract, html_template_import


class AuthoringContractSyncTests(TestCase):
    def test_capability_snapshot_and_contract_counts_match_live_engine(self):
        snapshot = ai_manifest_import.build_capability_snapshot_v02()
        counts = snapshot["counts"]
        self.assertEqual(counts["composition_node_types"], 58)
        self.assertEqual(counts["commercial_components"], 31)
        self.assertEqual(counts["registered_storefront_templates"], 69)
        self.assertEqual(counts["registered_storefront_template_versions"], 104)
        self.assertEqual(counts["registered_sections"], 40)
        self.assertEqual(counts["row_container_presets"], 9)
        self.assertEqual(counts["premium_v3_icons"], 335)

        contract = authoring_contract.build_authoring_contract()
        self.assertEqual(snapshot["authoring_standard_version"], contract["standard_version"])
        self.assertEqual(snapshot["engine_compatibility_id"], contract["engine_compatibility_id"])
        self.assertEqual(snapshot["authoring_contract_digest"], authoring_contract.authoring_contract_digest(contract))

    def test_documented_markers_and_css_exist_in_real_compiler(self):
        contract = authoring_contract.build_authoring_contract()
        real_markers = set(html_template_import._PRODUCT_DATA_MAP.keys()) | set(html_template_import._COMMERCIAL_DATA_MAP.keys())
        documented_markers = set(contract["html_css_contract"]["markers"]["data_r4_element_values"])
        self.assertEqual(documented_markers, real_markers)
        # Every documented native element type must be in ELEMENT_TYPES
        self.assertEqual(set(contract["html_css_contract"]["native_element_types"]), ELEMENT_TYPES)

    def test_published_standard_artifacts_have_zero_drift(self):
        standard_dir = Path(settings.BASE_DIR) / "docs" / "standard"
        contract = authoring_contract.build_authoring_contract()
        snapshot = ai_manifest_import.build_capability_snapshot_v02()
        expected = {
            "RASTISI_TEMPLATE_AUTHORING_STANDARD_FA.md": authoring_contract.render_technical_standard_fa(contract),
            "RASTISI_TEMPLATE_AUTHORING_STANDARD_EN.md": authoring_contract.render_technical_standard_en(contract),
            "RASTISI_FRONTEND_DEVELOPER_GUIDE.md": authoring_contract.render_frontend_developer_guide(contract),
            "RASTISI_AI_MASTER_INSTRUCTION.md": authoring_contract.render_ai_master_instruction(scope="platform", lang="fa"),
            "authoring_capability_catalog.json": json.dumps(contract, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            "capability_snapshot_v02.json": json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        }
        for filename, content in expected.items():
            target = standard_dir / filename
            self.assertTrue(target.exists(), f"Missing generated standard artifact: {filename}")
            self.assertEqual(target.read_text(encoding="utf-8"), content, f"Drift detected in {filename}")

    def test_generated_minimal_example_zips_pass_preflight_and_compile(self):
        store = Store.objects.create(
            name="Contract Test Store",
            slug="contract-test",
            admin_subdomain="contract-test",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        for lang in ("fa", "en"):
            zip_bytes = authoring_contract.build_minimal_compatible_example_zip(lang=lang)
            upload_a = SimpleUploadedFile(f"starter-{lang}.zip", zip_bytes, content_type="application/zip")
            analysis = html_template_import.analyze_html_package(upload_a)
            self.assertEqual(analysis["blocking_errors"], [], f"Blocking errors in {lang} starter: {analysis['blocking_errors']}")
            self.assertEqual(len(analysis["product_slots"]), 2)

            upload_b = SimpleUploadedFile(f"starter-{lang}.zip", zip_bytes, content_type="application/zip")
            with ExitStack() as rollback:
                meta, doc, report = html_template_import.convert_html_package(upload_b, store=store, rollback=rollback)
                asset_ids = set(store.media_assets.values_list("pk", flat=True))
                validate_composition(doc, asset_ids=asset_ids)
                self.assertIn("/", doc.get("pages", {}))
                self.assertIn("/products", doc.get("pages", {}))
                self.assertGreaterEqual(report["imported_assets"], 1)

    def test_generated_instructions_include_version_engine_id_and_scope(self):
        fa_master = authoring_contract.render_ai_master_instruction(
            {"template_name": "ساعت لوکس"}, scope="platform", lang="fa"
        )
        self.assertIn(authoring_contract.AUTHORING_STANDARD_VERSION, fa_master)
        self.assertIn(authoring_contract.ENGINE_COMPATIBILITY_ID, fa_master)
        self.assertIn("Master Studio", fa_master)
        self.assertIn("ممنوع", fa_master)

        en_private = authoring_contract.render_ai_master_instruction(
            {"template_name": "My Private Shop"}, scope="private", lang="en"
        )
        self.assertIn(authoring_contract.AUTHORING_STANDARD_VERSION, en_private)
        self.assertIn(authoring_contract.ENGINE_COMPATIBILITY_ID, en_private)
        self.assertIn("Customer Studio", en_private)
        self.assertIn("Do **NOT** build a separate ecommerce backend", en_private)
