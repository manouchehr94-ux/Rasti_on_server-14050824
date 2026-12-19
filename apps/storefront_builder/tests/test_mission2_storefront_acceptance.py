"""Exercise each authored fixture through the real Builder, Gallery and R4 APIs."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from ._mission2_fixtures import scenario_options, storefront_zip
from ._r4_support import r4_mutate
from .test_instruction_compiler_contract import SIX_INDUSTRY_FIXTURES
from . import test_reference_packages_and_diagnostics as reference_acceptance
from ..models import MasterCompositionRelease, MasterCompositionTemplate


def _save_evidence(root, name, bundle, private_contract, source_zip, manifest, analysis, native):
    scenario = root / name
    scenario.mkdir(parents=True, exist_ok=True)

    def write_json(filename, value):
        (scenario / filename).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    write_json("contract.json", bundle["canonical_contract"])
    write_json("customer-contract.json", private_contract)
    write_json("manifest.json", manifest)
    write_json("analysis.json", {key: value for key, value in analysis.items() if "url" not in key and "token" not in key})
    write_json("native-customer-composition.json", native)
    for lang in ("fa", "en"):
        (scenario / f"instruction-{lang}.md").write_text(bundle[f"instruction_{lang}"], encoding="utf-8")
    (scenario / f"{name}.zip").write_bytes(source_zip)


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class Mission2StorefrontAcceptanceTests(TestCase):
    _make_store = reference_acceptance.ReferencePackagesAndValidatorTests._make_store

    def test_twelve_storefronts_use_builder_import_gallery_and_customer_r4(self):
        evidence_dir = os.environ.get("SFB_MISSION2_EVIDENCE_DIR")
        with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            _, _, master, _, _ = self._make_store("mission-owner", superuser=True)
            _, _, customer, draft, products = self._make_store("mission-customer")
            _, _, outsider, _, other_products = self._make_store("mission-outsider")
            master_url = "/template-factory/studio/master/"
            master_inst_url = "/template-factory/studio/master/instruction/"
            private_url = reverse("dashboard:storefront-builder-v4-private")
            matrix = []
            for fixture in SIX_INDUSTRY_FIXTURES:
                for locale in ("fa", "en"):
                    key = f"{fixture['key']}-{locale}"
                    with self.subTest(scenario=key):
                        options = scenario_options(fixture, locale)
                        bundle_response = master.post(master_inst_url, options, content_type="application/json")
                        self.assertEqual(bundle_response.status_code, 200, bundle_response.content[:500])
                        bundle = bundle_response.json()
                        self.assertTrue(bundle["validation"]["valid"], bundle["validation"])
                        private_response = customer.post(private_url + "instruction/", options, content_type="application/json")
                        self.assertEqual(private_response.status_code, 200, private_response.content[:500])
                        private = private_response.json()
                        self.assertTrue(private["validation"]["valid"], private["validation"])
                        self.assertNotEqual(bundle["contract_digest"], private["contract_digest"])
                        self.assertEqual(private["scope"], "private")
                        self.assertEqual(bundle["scope"], "platform")
                        contract = bundle["canonical_contract"]
                        routes = {p["canonical_route"] for p in contract["layer_2_store_brief"]["page_inventory"]}
                        zip_bytes, manifest = storefront_zip(contract, fixture["key"])
                        digest = sha256(zip_bytes).hexdigest()

                        def package():
                            return SimpleUploadedFile(f"{key}.zip", zip_bytes, content_type="application/zip")

                        analysis_response = master.post(master_url, {"action": "analyze_html", "file": package()})
                        self.assertEqual(analysis_response.status_code, 200, analysis_response.content[:500])
                        analysis = analysis_response.json()
                        self.assertIn(analysis["acceptance_outcome"], {"READY", "READY_WITH_WARNINGS"})
                        self.assertEqual(analysis["package_sha256"], digest)
                        self.assertEqual({p["slug"] for p in analysis["pages"]}, routes)
                        self.assertLessEqual(analysis["native_depth"], analysis["limits"]["max_depth"])
                        self.assertLessEqual(analysis["native_nodes"], analysis["limits"]["max_nodes"])
                        self.assertEqual(analysis["asset_count"], len(contract["layer_2_store_brief"]["asset_manifest"]))
                        self.assertEqual({s["slot"] for s in analysis["product_slots"]}, {0, 1, 2, 3})

                        imported = master.post(master_url, {
                            "action": "import_html", "file": package(),
                            "analyzed_package_sha256": digest, "warnings_accepted": "true",
                        })
                        self.assertEqual(imported.status_code, 200, imported.content[:1000])
                        template = MasterCompositionTemplate.objects.get(pk=imported.json()["id"])
                        self.assertEqual(template.library, MasterCompositionTemplate.Library.PLATFORM)
                        published = master.post(master_url, {
                            "action": "publish", "id": template.pk, "revision": template.revision, "gallery": True,
                        }, content_type="application/json")
                        self.assertEqual(published.status_code, 200, published.content[:1000])
                        gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[
                            MasterCompositionRelease.objects.get(template=template).pk,
                        ])
                        draft.refresh_from_db()
                        install_data = {
                            "confirm_replace": True, "replace_composition": True,
                            "draft_id": draft.pk, "base_revision": draft.edit_revision,
                            "product_slots": {str(slot): product.pk for slot, product in enumerate(products)},
                        }
                        disallowed = customer.post(gallery_url, {
                            **install_data, "product_slots": {"0": other_products[0].pk},
                        }, content_type="application/json")
                        self.assertEqual(disallowed.status_code, 400)
                        installed = customer.post(gallery_url, install_data, content_type="application/json")
                        self.assertEqual(installed.status_code, 200, installed.content[:1000])

                        draft.refresh_from_db()
                        self.assertEqual(set(draft.composition["pages"]), routes)
                        nodes = [(rid, nid, node) for rid, region in draft.composition["regions"].items()
                                 for nid, node in region["nodes"].items()]
                        region_id, node_id, original = next(
                            (rid, nid, n) for rid, nid, n in nodes
                            if n["type"] == "heading" and n["props"]["text"] == options["template_name"]
                        )
                        self.assertEqual(
                            {n["product_id"] for _, _, n in nodes
                             if "product_id" in n},
                            {product.pk for product in products},
                        )
                        edit_text = f'{original["props"]["text"]} · {key}'
                        edited = r4_mutate(customer, draft, {
                            "type": "composition.update", "region_id": region_id, "node_id": node_id,
                            "draft_id": draft.pk, "operation_id": str(uuid4()),
                            "props": {"text": edit_text, "level": "h1"},
                        })
                        self.assertEqual(edited.status_code, 200, edited.content[:800])
                        draft.refresh_from_db()
                        self.assertEqual(draft.composition["regions"][region_id]["nodes"][node_id]["props"]["text"], edit_text)
                        denied = r4_mutate(outsider, draft, {
                            "type": "composition.update", "region_id": region_id, "node_id": node_id,
                            "draft_id": draft.pk, "operation_id": str(uuid4()),
                            "props": {"text": "unauthorized", "level": "h1"},
                        })
                        self.assertGreaterEqual(denied.status_code, 400)
                        if evidence_dir:
                            _save_evidence(Path(evidence_dir), key, bundle, private["canonical_contract"],
                                           zip_bytes, manifest, analysis, draft.composition)
                        for lang in ("fa", "en"):
                            self.assertIn(bundle["contract_digest"], bundle[f"instruction_{lang}"])
                            matrix.append({
                                "scenario": key, "store_locale": locale, "direction": options["direction"],
                                "instruction_language": lang, "master_digest": bundle["contract_digest"],
                                "customer_digest": private["contract_digest"], "registry_digest": bundle["registry_digest"],
                                "package_sha256": digest, "native_nodes": analysis["native_nodes"],
                                "native_depth": analysis["native_depth"], "preflight": analysis["acceptance_outcome"],
                                "master_gallery": "PASS", "customer_mutation_reload": "PASS",
                            })
            self.assertEqual(len(matrix), 24)
            if evidence_dir:
                (Path(evidence_dir) / "SAMPLE_MATRIX.json").write_text(
                    json.dumps(matrix, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                )

    def test_full_diagnostics_download_reconciles_with_preflight(self):
        _, _, master, _, _ = self._make_store("mission-diagnostics", superuser=True)
        from .test_instruction_compiler_contract import IRAN_SUIT_ZIP_PATH

        def upload():
            return SimpleUploadedFile(IRAN_SUIT_ZIP_PATH.name, IRAN_SUIT_ZIP_PATH.read_bytes())

        url = "/template-factory/studio/master/"
        analysis = master.post(url, {"action": "analyze_html", "file": upload()}).json()
        self.assertTrue(analysis["diagnostics_truncated"])
        from ..services.authoring_contract import authoring_contract_digest

        for language in ("fa", "en"):
            correction = analysis[f"correction_instruction_{language}"]
            self.assertIn(authoring_contract_digest(), correction)
            self.assertIn("PAGE-002", correction)
            self.assertIn('"route": "/contact"', correction)
            self.assertIn("assets/hero-suit.webp", correction)

        response = master.post(url, {
            "action": "download_diagnostics", "file": upload(),
            "analyzed_package_sha256": analysis["package_sha256"],
        })
        self.assertEqual(response.status_code, 200)
        records = [json.loads(line) for line in b"".join(response.streaming_content).splitlines()]
        self.assertEqual(records[-1]["record_type"], "summary")
        self.assertEqual(len(records) - 1, analysis["total_diagnostics_detected"])
        self.assertEqual(records[-1]["blocking_error_count"], analysis["blocking_error_count"])
        self.assertEqual(records[-1]["diagnostic_taxonomy_counts"], analysis["diagnostic_taxonomy_counts"])

    def test_recovered_iran_suit_native_gallery_binding_and_history(self):
        from zipfile import ZipFile

        from .test_instruction_compiler_contract import IRAN_SUIT_EXPECTED_SHA256, IRAN_SUIT_ZIP_PATH

        recovered = IRAN_SUIT_ZIP_PATH.with_name("iran-suit-store-r4-recovered.zip")
        self.assertEqual(sha256(IRAN_SUIT_ZIP_PATH.read_bytes()).hexdigest(), IRAN_SUIT_EXPECTED_SHA256)
        with ZipFile(IRAN_SUIT_ZIP_PATH) as source, ZipFile(recovered) as target:
            self.assertIsNone(target.testzip())
            self.assertEqual(
                set(target.namelist()),
                {name for name in source.namelist() if not name.endswith("/index.html")},
            )
            images = [name for name in target.namelist() if name.endswith((".jpg", ".webp"))]
            for name in images:
                self.assertEqual(source.read(name), target.read(name))

        with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            _, _, master, _, _ = self._make_store("iran-owner", superuser=True)
            _, _, customer, draft, products = self._make_store("iran-customer")
            _, _, outsider, foreign_draft, foreign_products = self._make_store("iran-outsider")
            master_url = "/template-factory/studio/master/"
            private_url = reverse("dashboard:storefront-builder-v4-private")

            def upload():
                return SimpleUploadedFile(recovered.name, recovered.read_bytes(), content_type="application/zip")

            response = master.post(master_url, {"action": "analyze_html", "file": upload()})
            self.assertEqual(response.status_code, 200)
            analysis = response.json()
            self.assertTrue(analysis["analysis_complete"])
            self.assertEqual(analysis["blocking_error_count"], 0)
            self.assertFalse(analysis["diagnostics_truncated"])
            routes = {"/", "/about", "/brands", "/collections", "/contact", "/journal", "/landing",
                      "/product-detail", "/products"}
            self.assertEqual({page["slug"] for page in analysis["pages"]}, routes)
            self.assertEqual({slot["slot"] for slot in analysis["product_slots"]}, set(range(4)))
            self.assertEqual(analysis["asset_count"], len(images))

            private_analysis = customer.post(private_url, {"action": "analyze_html", "file": upload()}).json()
            self.assertEqual(outsider.get(private_analysis["preflight_preview_url"]).status_code, 404)
            self.assertEqual(outsider.get(private_analysis["preflight_original_preview_url"]).status_code, 404)
            response = outsider.post(master_url, {
                "action": "download_diagnostics", "file": upload(),
                "analyzed_package_sha256": analysis["package_sha256"],
            })
            self.assertEqual(response.status_code, 404)
            response = customer.post(private_url, {
                "action": "download_diagnostics", "file": upload(),
                "analyzed_package_sha256": "0" * 64,
            })
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {"error": "package_mismatch"})

            response = master.post(master_url, {
                "action": "import_html", "file": upload(),
                "analyzed_package_sha256": analysis["package_sha256"],
                "warnings_accepted": "true",
            })
            self.assertEqual(response.status_code, 200, response.content[:1000])
            template = MasterCompositionTemplate.objects.get(pk=response.json()["id"])
            response = master.post(master_url, {
                "action": "publish", "id": template.pk, "revision": template.revision, "gallery": True,
            }, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content[:1000])
            release = MasterCompositionRelease.objects.get(template=template)
            gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])
            draft.refresh_from_db()
            install = {
                "confirm_replace": True, "replace_composition": True,
                "draft_id": draft.pk, "base_revision": draft.edit_revision,
                "product_slots": {str(slot): product.pk for slot, product in enumerate(products)},
            }
            denied = customer.post(gallery_url, {
                **install, "product_slots": {"0": foreign_products[0].pk},
            }, content_type="application/json")
            self.assertEqual(denied.status_code, 400)
            response = customer.post(gallery_url, install, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content[:1000])
            draft.refresh_from_db()
            self.assertEqual(set(draft.composition["pages"]), routes)
            nodes = [(rid, nid, node) for rid, region in draft.composition["regions"].items()
                     for nid, node in region["nodes"].items()]
            self.assertEqual(
                {node["product_id"] for _, _, node in nodes if "product_id" in node},
                {product.pk for product in products},
            )
            kinds = {node["type"] for _, _, node in nodes}
            self.assertTrue({"product_title", "product_image", "product_price", "add_to_cart"} <= kinds)
            preview = customer.get(reverse("dashboard:storefront-builder-draft-preview"), {"page": "/"})
            for product in products:
                self.assertContains(preview, product.name)

            from apps.core.templatetags.persian import toman

            product = products[0]
            old_title = product.name
            product.name = "Live catalog replacement after Gallery install"
            product.price = 8_765_432
            product.save(update_fields=["name", "price"])
            foreign_products[0].price = 3_246_813
            foreign_products[0].save(update_fields=["price"])
            preview_url = reverse("dashboard:storefront-builder-draft-preview")
            refreshed = customer.get(preview_url, {"page": "/"})
            self.assertContains(refreshed, product.name)
            self.assertContains(refreshed, toman(product.price))
            self.assertNotContains(refreshed, old_title)
            self.assertNotContains(refreshed, toman(foreign_products[0].price))

            foreign_install = {
                **install, "draft_id": foreign_draft.pk, "base_revision": foreign_draft.edit_revision,
                "product_slots": {str(slot): p.pk for slot, p in enumerate(foreign_products)},
            }
            response = outsider.post(gallery_url, foreign_install, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content[:1000])
            independent_preview = outsider.get(preview_url, {"page": "/"})
            self.assertContains(independent_preview, foreign_products[0].name)
            self.assertContains(independent_preview, toman(foreign_products[0].price))
            self.assertNotContains(independent_preview, product.name)
            self.assertNotContains(independent_preview, toman(product.price))

            rid, nid, node = next(entry for entry in nodes if entry[2]["type"] == "heading")
            previous = node["props"]["text"]
            replacement = "عنوان اصلاح‌شدهٔ فروشگاه کت ایران"
            response = r4_mutate(customer, draft, {
                "type": "composition.update", "region_id": rid, "node_id": nid,
                "draft_id": draft.pk, "operation_id": str(uuid4()),
                "props": {"text": replacement},
            })
            self.assertEqual(response.status_code, 200, response.content[:1000])
            draft.refresh_from_db()
            self.assertEqual(draft.composition["regions"][rid]["nodes"][nid]["props"]["text"], replacement)
            for command, expected in (("undo", previous), ("redo", replacement)):
                response = customer.post(reverse("dashboard:storefront-builder-r4-history"), {
                    "command": command, "draft_id": draft.pk, "base_revision": draft.edit_revision,
                }, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content[:1000])
                draft.refresh_from_db()
                self.assertEqual(draft.composition["regions"][rid]["nodes"][nid]["props"]["text"], expected)
