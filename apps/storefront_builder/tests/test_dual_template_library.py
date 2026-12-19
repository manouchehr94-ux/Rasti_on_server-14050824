from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate
from ..services import layout_service


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class DualTemplateLibraryTests(TestCase):
    def make_store(self, name, *, platform=False):
        user = get_user_model().objects.create_user(name, is_staff=platform, is_superuser=platform)
        store = Store.objects.create(
            name=name, slug=name, admin_subdomain=name, status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=store, user=user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        host = "platformadmins.rastisi.localhost" if platform else f"{name}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        client = Client(HTTP_HOST=host)
        client.force_login(user)
        return store, client, layout_service.get_or_create_draft(store, user=user)

    def setUp(self):
        self.source, self.admin, _ = self.make_store("platform-library", platform=True)
        self.store, self.owner, self.draft = self.make_store("private-one")
        self.other, self.outsider, _ = self.make_store("private-two")
        self.master = "/template-factory/studio/master/"
        self.private = reverse("dashboard:storefront-builder-v4-private")

    def change(self, client, endpoint, *, status=200, **payload):
        response = client.post(endpoint, payload, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content)
        return response.json() if response.headers["Content-Type"].startswith("application/json") else {}

    def draft_token(self):
        self.draft.refresh_from_db()
        return {"draft_id": self.draft.pk, "base_revision": self.draft.edit_revision}

    def publish(self):
        created = self.change(self.admin, self.master, action="create", name="Public design")
        first = self.change(self.admin, self.master, action="edit", id=created["id"], revision=0,
                            mutation={"type": "composition.create", "placement": "before_header"})
        template = MasterCompositionTemplate.objects.get(pk=created["id"])
        region_id, region = next(iter(template.draft["regions"].items()))
        cell_id = region["nodes"][region["root"]]["children"][0]
        self.change(self.admin, self.master, action="edit", id=template.pk, revision=first["revision"],
                    mutation={
                        "type": "composition.insert", "region_id": region_id, "parent_cell_id": cell_id,
                        "element_type": "text", "props": {"text": "Thumbnail content"},
                    })
        self.change(self.admin, self.master, action="metadata", id=template.pk, revision=2,
                    name=template.name, thumbnail_page="home")
        self.change(self.admin, self.master, action="publish", gallery=True, id=template.pk, revision=3)
        template.refresh_from_db()
        return template, reverse("dashboard:storefront-builder-v4-master-gallery", args=[template.releases.get().pk])

    def test_gallery_replaces_conflicting_composition_and_can_publish(self):
        template, gallery = self.publish()
        catalogue = reverse("dashboard:storefront-builder-v4-gallery-catalogue")
        cards = self.owner.get(catalogue).json()["templates"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["thumbnail_url"], gallery + "?thumbnail=1")
        self.assertContains(self.owner.get(cards[0]["thumbnail_url"]), "Thumbnail content")
        self.change(self.owner, gallery, confirm_replace=True, **self.draft_token())
        result = self.change(self.owner, gallery, status=400, confirm_replace=True, **self.draft_token())
        self.assertEqual(result["path"], "composition")
        self.change(self.owner, gallery, confirm_replace=True, replace_composition=True,
                    install_and_publish=True, **self.draft_token())
        self.assertEqual(layout_service.get_or_create_layout(self.store).published_version.composition, template.draft)

    def test_private_copy_reuse_edit_and_isolation(self):
        template, gallery = self.publish()
        self.change(self.owner, gallery, confirm_replace=True, replace_composition=True, **self.draft_token())
        private = self.change(self.owner, self.private, action="from_customer", name="Private design",
                              industry="Clothing", **self.draft_token())
        key = private["id"]
        self.assertEqual(self.owner.get(self.master).status_code, 404)
        self.assertEqual(self.admin.get(self.master, {"canvas": key}).status_code, 404)
        self.assertEqual(self.outsider.get(self.private, {"preview": key}).status_code, 404)
        self.assertEqual(self.outsider.get(self.private).json()["templates"], [])
        self.change(self.outsider, self.private, status=404, action="archive", id=key, revision=0)
        self.change(self.owner, self.private, status=404, action="publish", id=key, revision=0, gallery=True)
        self.change(self.owner, self.private, status=404, action="metadata", id=template.pk, revision=0)
        copy = self.change(self.owner, self.private, action="duplicate", id=key, revision=0)
        self.change(self.owner, self.private, action="edit", id=copy["id"], revision=0,
                    mutation={"type": "composition.create", "placement": "home_end"})
        edited = MasterCompositionTemplate.objects.get(pk=copy["id"])
        self.assertNotEqual(edited.draft, template.draft)
        self.assertEqual(MasterCompositionTemplate.objects.get(pk=key).draft, template.draft)
        self.change(self.owner, self.private, action="apply", id=edited.pk, revision=1,
                    confirm_replace=True, **self.draft_token())
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.composition, edited.draft)
        self.assertContains(self.owner.get(self.private, {"preview": key}), "Thumbnail content")
        self.change(self.owner, self.private, action="metadata", id=key, revision=0, name="Renamed")
        self.change(self.owner, self.private, action="archive", id=key, revision=1)
        self.change(self.owner, self.private, action="create", name="From scratch")
        self.assertEqual(template.releases.count(), 1)


    def test_master_upgrade_provenance_and_registered_preset_taxonomy(self):
        import json, re
        from django.test import override_settings

        created = self.change(self.admin, self.master, action="create", name="Upgrade Source", industry="Fashion", style="Minimal")
        tid = created["id"]
        self.change(self.admin, self.master, action="edit", id=tid, revision=0,
                    mutation={"type": "composition.create", "placement": "home_start"})
        pub1 = self.change(self.admin, self.master, action="publish", id=tid, revision=1, gallery=True)
        rel1 = MasterCompositionTemplate.objects.get(pk=tid).releases.get(number=1)
        install_url = reverse("dashboard:storefront-builder-v4-master-gallery", args=[rel1.pk])
        resp = self.owner.post(
            install_url,
            data=json.dumps({"confirm_replace": True, "replace_composition": True, **self.draft_token()}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.template_provenance["master_release"]["template_id"], tid)
        self.assertEqual(self.draft.template_provenance["master_release"]["number"], 1)

        # Publish v2 of the same Master template
        rev_after_pub1 = MasterCompositionTemplate.objects.get(pk=tid).revision
        self.change(self.admin, self.master, action="edit", id=tid, revision=rev_after_pub1,
                    mutation={"type": "composition.create", "placement": "home_end"})
        rev_before_pub2 = MasterCompositionTemplate.objects.get(pk=tid).revision
        self.change(self.admin, self.master, action="publish", id=tid, revision=rev_before_pub2, gallery=True)

        v4_resp = self.owner.get(reverse("dashboard:storefront-builder-r4-v4"))
        self.assertEqual(v4_resp.status_code, 200)
        m = re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', v4_resp.content.decode(), re.S)
        self.assertIsNotNone(m)
        payload = json.loads(m.group(1))
        self.assertIsNotNone(payload["master_upgrade"])
        self.assertEqual(payload["master_upgrade"]["number"], 2)
        registered = [t for t in payload["templates"] if not t.get("install_url")]
        self.assertTrue(registered)
        for tpl in registered:
            self.assertTrue(tpl.get("industry"), f"Missing industry on {tpl['key']}")
            self.assertTrue(tpl.get("style"), f"Missing style on {tpl['key']}")
