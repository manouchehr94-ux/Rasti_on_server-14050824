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

        self.store, self.tenant_client = self.make_store("master-author", self.author)

        self.client = Client(HTTP_HOST="platformadmins.rastisi.localhost")

        self.client.force_login(self.author)

        self.endpoint = "/template-factory/studio/master/"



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



        from apps.catalog.models import Category, Product, Vendor

        from apps.content.models import MediaAsset



        def node(identity, kind="container", **attributes):

            return {

                "id": identity, "name": identity, "type": kind, "props": {}, "children": [],

                "layoutMode": "flex-col", "styles": {}, **attributes,

            }



        def make_product(store, name):

            vendor = Vendor.objects.create(store=store, name=name, slug=name)

            category = Category.objects.create(store=store, name=name, slug=name, is_active=True)

            return Product.objects.create(store=store, name=name, slug=name, sku=name, price=1000,

                                          stock=3, status=Product.Status.ACTIVE, vendor=vendor, category=category)



        from apps.stores.internal_store import get_or_create_platform_master_store

        platform_store = get_or_create_platform_master_store()

        source_product = make_product(platform_store, "source-product")

        product_slots = {"0": source_product.pk}

        raster = BytesIO()

        Image.new("RGB", (4, 3), "red").save(raster, format="PNG")

        source = "data:image/png;base64," + base64.b64encode(raster.getvalue()).decode()

        photo_props = {"assetSrc": source, "alt": "Test photo"}

        body = node("body", children=[node("instance", productSlot=0, children=[

            node("child-image", "image", props={**photo_props, "alt": "Instance photo"},

                 componentId="photo", styles={"mobile": {"height": 42}}),

            node("product-name", "product_title"),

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

            result = self.change("import", template=document, product_slots=product_slots)

            asset = MediaAsset.objects.get(store=platform_store)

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

            self.change("publish", id=template.pk, revision=result["revision"], gallery=True)

            released = template.releases.get(number=1, gallery_visible=True)

            first_release = released.document

            gallery_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[released.pk])

            store, customer = self.make_store("image-gallery-customer", self.author)

            customer_draft = layout_service.get_or_create_draft(store, user=self.author)

            target_product = make_product(store, "target-product")

            preview = customer.get(gallery_url, {"product": target_product.pk})

            self.assertContains(preview, asset.image.url)

            self.assertContains(preview, target_product.name)

            self.assertNotContains(preview, source_product.name)

            self.assertEqual(customer.get(gallery_url, {"product": source_product.pk}).status_code, 400)

            install = {

                "draft_id": customer_draft.pk, "base_revision": customer_draft.edit_revision,

                "confirm_replace": True, "install_and_publish": True,

            }

            for product_ids in ([], [source_product.pk]):

                rejected = customer.post(gallery_url, {**install, "product_ids": product_ids}, content_type="application/json")

                self.assertEqual(rejected.status_code, 400, rejected.content)

                self.assertFalse(MediaAsset.objects.filter(store=store).exists())

            result = customer.post(gallery_url, {**install, "product_ids": [target_product.pk]},

                                   content_type="application/json")

            self.assertEqual(result.status_code, 200, result.content)

            published = layout_service.get_or_create_layout(store).published_version

            customer_asset = MediaAsset.objects.get(store=store)

            self.assertEqual(Path(customer_asset.image.path).read_bytes(), raster.getvalue())

            self.assertNotEqual(customer_asset.image.path, asset.image.path)

            self.assertTrue(customer_asset.is_referenced())

            self.assertEqual(published.composition["library"][source_id]["nodes"][library_image["root"]]["props"]["asset_id"],

                             customer_asset.pk)

            published_body = published.composition["regions"][next(

                key for key, group in published.composition["regions"].items() if group["placement"] == "home_start"

            )]

            bound = next(item for item in published_body["nodes"].values() if item.get("name") == "instance")

            self.assertEqual(bound["product_id"], target_product.pk)

            released.refresh_from_db()

            self.assertEqual(released.document, first_release)

            customer_draft = layout_service.get_or_create_draft(store, user=self.author)

            result = customer.post(gallery_url, {

                "draft_id": customer_draft.pk, "base_revision": customer_draft.edit_revision, "confirm_replace": True,

                "product_ids": [target_product.pk],

            }, content_type="application/json")

            self.assertEqual(result.status_code, 400, result.content)



            for props, expected_error in (

                ({"assetSrc": "https://example.com/image.png"}, "v4_unsupported_image_source"),

                ({"assetSrc": "data:image/png;base64,PHN2Zy8+"}, "v4_invalid_image_data"),

                ({**photo_props, "objectFit": "invalid"}, "invalid_choice"),

            ):

                with self.subTest(expected_error=expected_error):

                    body["children"].append(node("invalid", "image", props=props))

                    response = self.client.post(self.endpoint, {"action": "import", "template": document, "product_slots": product_slots},

                                                content_type="application/json")

                    body["children"].pop()

                    self.assertEqual(response.status_code, 400, response.content)

                    self.assertEqual(response.json()["error"], expected_error)

                    self.assertEqual(MediaAsset.objects.count(), 2)

                    self.assertEqual(MasterCompositionTemplate.objects.count(), 1)

                    self.assertEqual({path for path in Path(media).rglob("*") if path.is_file()},

                                     {Path(asset.image.path), Path(customer_asset.image.path)})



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

                preview = self.client.get(self.endpoint, {"canvas": result["id"], "page": "home"})

                self.assertContains(preview, 'class="wrap sfb-preview-sections"')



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



    def test_registered_standalone_and_repeater_media_share_portability_rules(self):

        from apps.content.models import MediaAsset



        from ..services import master_registered_template, preset_service



        preset = layout_preset_registry.get_layout_preset("warm_boutique")

        reference = {"key": preset.key, "version": preset.version}

        slots = {

            entry.section_key: preset_service._template_slot_key(preset, "home", index)

            for index, entry in enumerate(preset_service._visible_preset_entries(preset.pages["home"]))

        }

        asset = MediaAsset.objects.create(store=self.store, image="master-artwork.png")

        overrides = {

            slots["image_text"]: {"image_media_asset_id": asset.pk},

            slots["testimonials"]: {"items": [{"name": "Author", "quote": "Review", "image_media_asset_id": asset.pk}]},

        }

        self.assertEqual(master_registered_template.validate_overrides(reference, overrides, store=self.store), {asset.pk})

        result = master_registered_template.remap_media(reference, overrides, {asset.pk: 99})

        self.assertEqual(result[slots["image_text"]]["image_media_asset_id"], 99)

        self.assertEqual(result[slots["testimonials"]]["items"][0]["image_media_asset_id"], 99)

        self.assertEqual(overrides[slots["testimonials"]]["items"][0]["image_media_asset_id"], asset.pk)



    def test_registered_master_preview_and_install_preserve_commercial_settings_and_customer_work(self):

        preset = layout_preset_registry.list_selectable_templates()[0]

        reference = {"key": preset.key, "version": preset.version}

        before = edit_history_service.snapshot_draft(self.base)

        result = self.change("from_registered", registered_preset=reference, name="Registered overlay")

        identity = result["id"]

        from .. import section_registry

        from ..services import preset_service



        from tempfile import TemporaryDirectory

        from django.core.files.base import ContentFile

        from apps.content.models import MediaAsset



        media = self.enterContext(TemporaryDirectory())

        self.enterContext(override_settings(MEDIA_ROOT=media))

        from apps.stores.internal_store import get_or_create_platform_master_store

        asset = MediaAsset(store=get_or_create_platform_master_store())

        asset.image.save("background.png", ContentFile(b"test media bytes"))

        foreign_store, _ = self.make_store("foreign-master-image", self.author)

        foreign = MediaAsset(store=foreign_store)

        foreign.image.save("foreign.png", ContentFile(b"foreign media bytes"))



        entries = preset_service._visible_preset_entries(preset.pages["home"])

        index = next(

            index for index, entry in enumerate(entries)

            if (schema := section_registry.get_definition(entry.section_key).settings_schema)

            and any(field.key == "title" and field.field_type == "text" for field in schema.fields)

            and any(field.field_type == "background" for field in schema.fields)

        )

        slot = preset_service._template_slot_key(preset, "home", index)

        inspector = self.client.get(self.endpoint, {"canvas": identity, "registered_section": slot})

        self.assertEqual(inspector.status_code, 200, inspector.content)

        mutation = {"type": "registered_section.update_settings", "slot": slot,

                    "patch": {"background": {"mode": "image", "media_asset_id": foreign.pk}}}

        rejected = self.client.post(self.endpoint, {

            "action": "edit", "id": identity, "revision": result["revision"], "mutation": mutation,

        }, content_type="application/json")

        self.assertEqual(rejected.status_code, 400)

        self.assertEqual(rejected.json()["error"], "unavailable_template_media")

        result = self.change("edit", id=identity, revision=result["revision"], mutation={

            "type": "registered_section.update_settings", "slot": slot, "patch": {"title": "Custom commercial heading",

                      "background": {"mode": "image", "media_asset_id": asset.pk}},

        })

        result = self.change("undo", id=identity, revision=result["revision"])

        self.assertNotContains(self.client.get(self.endpoint, {"preview": identity}), "Custom commercial heading")

        result = self.change("redo", id=identity, revision=result["revision"])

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

        self.assertContains(overlay, "Custom commercial heading")

        self.assertContains(overlay, asset.image.url)

        self.assertTrue(asset.is_referenced())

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

                self.assertContains(client.get(url), asset.image.url)

                response = client.post(url, {

                    "draft_id": draft.pk, "base_revision": draft.edit_revision,

                    "confirm_replace": True, "install_and_publish": publish,

                }, content_type="application/json")

                self.assertEqual(response.status_code, 200, response.content)

                installed = layout_service.get_or_create_layout(store)

                version = installed.published_version if publish else installed.draft_version

                row = version.home_page().sections.get(template_slot_key=slot)

                self.assertEqual(row.settings["title"], "Custom commercial heading")

                copied_id = row.settings["background"]["media_asset_id"]

                self.assertNotEqual(copied_id, asset.pk)

                copied = MediaAsset.objects.get(pk=copied_id, store=store)

                with copied.image.open("rb") as image:

                    self.assertEqual(image.read(), b"test media bytes")

                draft.refresh_from_db()

                self.assertEqual(draft.template_provenance["template"], reference)

                self.assertEqual(draft.composition, {

                    key: value for key, value in release.document.items() if key != "registered_sections"

                })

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
