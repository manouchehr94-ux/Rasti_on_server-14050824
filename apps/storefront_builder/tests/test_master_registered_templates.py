from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from .. import layout_preset_registry
from ..models import MasterCompositionTemplate
from ..services import edit_history_service, layout_service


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
