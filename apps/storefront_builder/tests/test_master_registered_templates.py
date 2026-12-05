from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from .. import layout_preset_registry
from ..models import MasterCompositionTemplate
from ..services import edit_history_service, layout_service, r4_mutation_service


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class RegisteredMasterTemplateTests(TestCase):
    def setUp(self):
        self.author = get_user_model().objects.create_user(
            username="registered-master-author", is_staff=True, is_superuser=True,
        )
        self.store, self.client = self.make_store("master-author", self.author)
        self.endpoint = reverse("dashboard:storefront-builder-v4-master")
        self.base = layout_service.get_or_create_draft(self.store, user=self.author)

    def make_store(self, name, user):
        store = Store.objects.create(
            name=name, slug=name, admin_subdomain=name, status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=store, user=user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        client = Client(HTTP_HOST=f"{name}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        client.force_login(user)
        return store, client

    def change(self, action, **data):
        response = self.client.post(self.endpoint, {"action": action, **data}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_v4_raster_and_component_import_is_store_scoped_and_atomic(self):
        import base64
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from PIL import Image

        from apps.content.models import MediaAsset

        def node(identity, kind="container", **attributes):
            return {
                "id": identity, "name": identity, "type": kind, "props": {}, "children": [],
                "layoutMode": "flex-col", "styles": {}, **attributes,
            }

        raster = BytesIO()
        Image.new("RGB", (4, 3), "red").save(raster, format="PNG")
        source = "data:image/png;base64," + base64.b64encode(raster.getvalue()).decode()
        photo_props = {"assetSrc": source, "alt": "Test photo"}
        body = node("body", children=[node("instance", children=[
            node("child-image", "image", props={**photo_props, "alt": "Instance photo"},
                 componentId="photo", styles={"mobile": {"height": 42}}),
        ])])
        document = {
            "schemaVersion": "3.0-rastisi-universal-composition", "designSystem": {"colors": {}},
            "sharedRegions": {"header": node("header"), "footer": node("footer")},
            "pages": [{"id": "home", "slug": "/", "name": "Home", "headerMode": "shared",
                       "footerMode": "shared", "body": body}],
            "components": [{"id": "photo", "name": "Photo",
                            "node": node("library-photo", "image", props=photo_props)}],
        }
        with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            result = self.change("import", template=document)
            asset = MediaAsset.objects.get(store=self.store)
            self.assertTrue(asset.is_referenced())
            self.assertEqual(Path(asset.image.path).read_bytes(), raster.getvalue())
            template = MasterCompositionTemplate.objects.get(pk=result["id"])
            source_id, library_image = next(iter(template.draft["library"].items()))
            imported_body = next(group for group in template.draft["regions"].values() if group["placement"] == "home_start")
            instance_id, instance = next((key, value) for key, value in imported_body["nodes"].items()
                                         if value.get("name") == "child-image")
            self.assertEqual(instance["component_source_id"], source_id)
            self.assertNotEqual(instance_id, library_image["root"])
            self.assertEqual(instance["props"], {"asset_id": asset.pk, "alt": "Instance photo"})
            self.assertEqual(instance["overrides"]["mobile"]["style"]["height"], {"mode": "fixed", "px": 42})
            self.assertContains(self.client.get(self.endpoint, {"preview": template.pk}), asset.image.url)

            for props, expected_error in (
                ({"assetSrc": "https://example.com/image.png"}, "v4_unsupported_image_source"),
                ({"assetSrc": "data:image/png;base64,PHN2Zy8+"}, "v4_invalid_image_data"),
                ({**photo_props, "objectFit": "invalid"}, "invalid_choice"),
            ):
                with self.subTest(expected_error=expected_error):
                    body["children"].append(node("invalid", "image", props=props))
                    response = self.client.post(self.endpoint, {"action": "import", "template": document},
                                                content_type="application/json")
                    body["children"].pop()
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(response.json()["error"], expected_error)
                    self.assertEqual(MediaAsset.objects.count(), 1)
                    self.assertEqual(MasterCompositionTemplate.objects.count(), 1)
                    self.assertEqual([path for path in Path(media).rglob("*") if path.is_file()], [Path(asset.image.path)])

    def test_registered_source_selection_is_exact_and_read_only(self):
        before = edit_history_service.snapshot_draft(self.base)
        catalogue = self.client.get(self.endpoint).json()["registered_presets"]
        expected = {(preset.key, preset.version) for preset in layout_preset_registry.list_layout_presets()}
        self.assertEqual({(item["key"], item["version"]) for item in catalogue}, expected)

        for preset in layout_preset_registry.list_layout_presets():
            with self.subTest(preset=preset.key):
                reference = {"key": preset.key, "version": preset.version}
                result = self.change("from_registered", registered_preset=reference)
                self.assertEqual(result["registered_preset"], reference)
                self.assertEqual(result["name"], preset.label_fa)
                self.assertEqual(set(dict(result["pages"])), {"home", *preset.pages})

        for reference in ({"key": "missing", "version": "1"}, {"key": "clean_minimal", "version": "0"},
                          {"key": ["clean_minimal"], "version": "1"}, {"key": "clean_minimal"}):
            with self.subTest(reference=reference):
                response = self.client.post(
                    self.endpoint, {"action": "from_registered", "registered_preset": reference},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"], "unknown_registered_preset")

        self.base.refresh_from_db()
        self.assertEqual(edit_history_service.snapshot_draft(self.base), before)
        self.assertEqual(MasterCompositionTemplate.objects.count(), len(expected))

    def test_registered_master_preview_and_install_preserve_commercial_settings_and_customer_work(self):
        preset = layout_preset_registry.list_selectable_templates()[0]
        reference = {"key": preset.key, "version": preset.version}
        before = edit_history_service.snapshot_draft(self.base)
        result = self.change("from_registered", registered_preset=reference, name="Registered overlay")
        identity = result["id"]
        result = self.change("edit", id=identity, revision=result["revision"], mutation={
            "type": "composition.create", "placement": "home_start",
        })
        template = MasterCompositionTemplate.objects.get(pk=identity)
        region_id, region = next(iter(template.draft["regions"].items()))
        cell_id = region["nodes"][region["root"]]["children"][0]
        result = self.change("edit", id=identity, revision=result["revision"], mutation={
            "type": "composition.insert", "region_id": region_id, "parent_cell_id": cell_id,
            "element_type": "text", "props": {"text": "Independent overlay content"},
        })
        overlay = self.client.get(self.endpoint, {"canvas": identity, "page": "home"})
        self.assertContains(overlay, "Independent overlay content")
        self.assertContains(overlay, 'class="wrap sfb-preview-sections"')
        self.assertContains(overlay, "data-v4-revision")
        self.assertNotContains(
            self.client.get(self.endpoint, {"preview": identity, "page": "cart"}),
            "Independent overlay content",
        )

        exported = self.client.get(self.endpoint, {"export": identity}).json()
        self.assertEqual(exported["registered_preset"], reference)
        imported = self.change("import", template=exported)
        self.assertEqual(imported["registered_preset"], reference)
        self.change("publish", id=identity, revision=result["revision"], gallery=True)
        release = template.releases.get(number=1, gallery_visible=True)
        self.assertEqual(release.metadata["registered_preset"], reference)
        self.base.refresh_from_db()
        self.assertEqual(edit_history_service.snapshot_draft(self.base), before)

        for index, publish in enumerate((True, False)):
            with self.subTest(publish=publish):
                merchant = get_user_model().objects.create_user(username=f"registered-merchant-{index}", is_staff=True)
                store, client = self.make_store(f"registered-customer-{index}", merchant)
                draft = layout_service.get_or_create_draft(store, user=merchant)
                merchant_section = draft.home_page().sections.first()
                merchant_section.is_locked = True
                merchant_section.save(update_fields=["is_locked"])
                url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])
                response = client.post(url, {
                    "draft_id": draft.pk, "base_revision": draft.edit_revision,
                    "confirm_replace": True, "install_and_publish": publish,
                }, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                draft.refresh_from_db()
                self.assertEqual(draft.template_provenance["template"], reference)
                self.assertEqual(draft.composition, release.document)
                self.assertTrue(draft.home_page().sections.filter(stable_id=merchant_section.stable_id, is_locked=True).exists())
                self.assertEqual(draft.edit_revision, 1)
                self.assertEqual(
                    layout_service.get_or_create_layout(store).published_version_id == draft.pk, publish,
                )

    def test_multi_page_gallery_release_remains_independent_across_three_stores(self):
        template = self.change("create", name="Multi-page isolation")
        identity = template["id"]

        def master_edit(operation, **fields):
            nonlocal template
            template = self.change("edit", id=identity, revision=template["revision"],
                                   mutation={"type": f"composition.{operation}", **fields})

        for path, label in (("/about", "About theme"), ("/contact", "Contact theme")):
            master_edit("page_create", path=path, name=label)
            master = MasterCompositionTemplate.objects.get(pk=identity)
            region_id, region = next((key, region) for key, region in master.draft["regions"].items()
                                     if region["placement"] == f"page:{path}:body")
            master_edit("insert", region_id=region_id,
                        parent_cell_id=region["nodes"][region["root"]]["children"][0],
                        element_type="text", props={"text": label})

        self.change("publish", id=identity, revision=template["revision"], gallery=True)
        master.refresh_from_db()
        release = master.releases.get(number=1, gallery_visible=True)
        source = release.document
        contact_region_id = next(key for key, region in source["regions"].items()
                                 if region["placement"] == "page:/contact:body")
        install_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk])
        for number, direct in enumerate((True, False, False)):
            with self.subTest(store=number, direct=direct):
                name = f"multisite-{number}"
                merchant = get_user_model().objects.create_user(username=name, is_staff=True)
                store, client = self.make_store(name, merchant)
                hostname = f"{name}.localhost"
                StoreDomain.objects.create(
                    store=store, hostname=hostname, is_primary=True,
                    verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
                )
                draft = layout_service.get_or_create_draft(store, user=merchant)
                if not direct:
                    r4_mutation_service.apply_mutation(
                        store=store, actor=merchant, base_revision=draft.edit_revision, mutation={
                            "type": "composition.page_create", "draft_id": draft.pk,
                            "operation_id": str(uuid4()), "path": "/existing", "name": "Existing design",
                        },
                    )
                    draft.refresh_from_db()
                existing_document = draft.composition
                response = client.post(install_url, {
                    "draft_id": draft.pk, "base_revision": draft.edit_revision,
                    "confirm_replace": True, "install_and_publish": direct,
                }, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                draft.refresh_from_db()
                self.assertEqual(
                    draft.composition["pages"], {**existing_document.get("pages", {}), **source["pages"]},
                )
                for region_key, region in {**existing_document.get("regions", {}), **source["regions"]}.items():
                    self.assertEqual(draft.composition["regions"][region_key], region)
                expected_text = "Contact theme"
                if not direct:
                    expected_text = f"Personalized contact {number}"
                    installed_region = draft.composition["regions"][contact_region_id]
                    node_id = next(key for key, node in installed_region["nodes"].items() if node["type"] == "text")
                    r4_mutation_service.apply_mutation(
                        store=store, actor=merchant, base_revision=draft.edit_revision, mutation={
                            "type": "composition.update", "draft_id": draft.pk, "operation_id": str(uuid4()),
                            "region_id": contact_region_id, "node_id": node_id, "props": {"text": expected_text},
                        },
                    )
                    draft.refresh_from_db()
                    r4_mutation_service.publish_draft(
                        store=store, actor=merchant, base_revision=draft.edit_revision, expected_draft_id=draft.pk,
                    )
                public = Client(HTTP_HOST=hostname)
                self.assertContains(public.get("/about"), "About theme")
                self.assertContains(public.get("/contact"), expected_text)
                if not direct:
                    self.assertContains(public.get("/existing"), "Existing design")


        release.refresh_from_db()
        master.refresh_from_db()
        self.assertEqual(release.document, source)
        self.assertEqual(master.draft, source)
