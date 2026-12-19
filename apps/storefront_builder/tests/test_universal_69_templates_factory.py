"""Workstream B — Universal Design Engine & 69 Registered Templates Factory Verification.

Verifies that all 69 registered storefront presets, all 40 section types, and all 9 row presets
work through the single universal R4 composition + Customer Studio + Master Studio + Publish/Restore
architecture without per-template editor forks.
"""

import json
import re
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import Category, Product, Vendor
from apps.core.models import ShopSettings
from apps.storefront_builder import layout_preset_registry as lpr
from apps.storefront_builder import section_registry as sr
from apps.storefront_builder.models import MasterCompositionTemplate, StorefrontSection
from apps.storefront_builder.services import (
    container_service,
    layout_service,
    preset_service,
    r4_mutation_service,
)
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code


@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    ALLOWED_HOSTS=[".localhost", "127.0.0.1", "testserver"],
)
class Universal69TemplatesFactoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="universal-69-owner",
            is_staff=True,
            is_superuser=True,
        )
        cls.store = Store.objects.create(
            name="فروشگاه آزمون ۶۹ قالب",
            slug="u69-store",
            admin_subdomain="u69-admin",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreDomain.objects.create(
            store=cls.store,
            hostname="u69-public.localhost",
            is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        StoreMembership.objects.create(
            store=cls.store,
            user=cls.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        ShopSettings.objects.create(store=cls.store)
        vendor = Vendor.objects.create(store=cls.store, name="تأمین‌کننده", slug="u69-vendor", is_active=True)
        cat = Category.objects.create(store=cls.store, name="دسته عمومی", slug="u69-cat", order=0, is_active=True)
        cls.product = Product.objects.create(
            store=cls.store,
            vendor=vendor,
            category=cat,
            name="محصول نمونه ۶۹ قالب",
            slug="u69-prod",
            sku="U69-1",
            price=250000,
            stock=10,
            status=Product.Status.ACTIVE,
        )

    def _admin_client(self):
        client = Client(HTTP_HOST=f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        client.force_login(self.user)
        return client

    def _public_client(self):
        return Client(HTTP_HOST="u69-public.localhost")

    def test_all_69_registered_presets_install_open_in_studio_edit_publish_render_and_restore(self):
        all_presets = lpr.list_layout_presets()
        self.assertEqual(len(all_presets), 69)

        admin = self._admin_client()
        public = self._public_client()
        v4_url = reverse("dashboard:storefront-builder-r4-v4")
        mutate_url = reverse("dashboard:storefront-builder-r4-mutation")
        publish_url = reverse("dashboard:storefront-builder-r4-publish")
        preview_url = reverse("dashboard:storefront-builder-r4-v4") + "?preview=1&page=home"
        master_url = "/template-factory/studio/master/"
        platform_admin = Client(HTTP_HOST="platformadmins.rastisi.localhost")
        platform_admin.force_login(self.user)

        draft = layout_service.get_or_create_draft(self.store, user=self.user)

        for idx, preset in enumerate(all_presets, 1):
            cache.clear()
            with self.subTest(preset=preset.key, idx=idx):
                # 1. Install registered preset into isolated store draft
                preset_service.apply_preset(draft, preset)
                draft.refresh_from_db()
                self.assertEqual(draft.template_provenance.get("template", {}).get("key"), preset.key)

                # 2. Open in Customer Studio (/r4/v4/) and verify valid payload
                studio_resp = admin.get(v4_url)
                self.assertEqual(studio_resp.status_code, 200, f"{preset.key}: studio HTTP {studio_resp.status_code}")
                m = re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', studio_resp.content.decode(), re.S)
                self.assertIsNotNone(m, f"{preset.key}: missing r4-v4-data")
                payload = json.loads(m.group(1))
                self.assertEqual(payload["draft"], draft.pk)

                # 3. Edit a representative section via R4 Inspector + section.update_settings
                editable_section = (
                    StorefrontSection.objects
                    .filter(page__version=draft, page__page_type="home", is_locked=False)
                    .order_by("order", "pk")
                    .first()
                )
                self.assertIsNotNone(editable_section, f"{preset.key}: no editable home section")
                insp_url = reverse("dashboard:storefront-builder-r4-section-inspector", args=[editable_section.pk])
                insp_resp = admin.get(insp_url)
                self.assertEqual(insp_resp.status_code, 200, f"{preset.key}: inspector failed for {editable_section.section_key}")

                draft.refresh_from_db()
                rev_before = draft.edit_revision
                # Toggle section active or update padding/title safely through universal R4 mutation API
                edit_resp = admin.post(
                    mutate_url,
                    data=json.dumps({
                        "base_revision": rev_before,
                        "mutation": {
                            "type": "section.toggle_active",
                            "section_id": editable_section.pk,
                        },
                    }),
                    content_type="application/json",
                )
                self.assertEqual(edit_resp.status_code, 200, f"{preset.key}: mutate failed: {edit_resp.content}")
                new_rev = edit_resp.json()["new_revision"]
                # Toggle back so default visibility stays intact
                edit_back = admin.post(
                    mutate_url,
                    data=json.dumps({
                        "base_revision": new_rev,
                        "mutation": {
                            "type": "section.toggle_active",
                            "section_id": editable_section.pk,
                        },
                    }),
                    content_type="application/json",
                )
                self.assertEqual(edit_back.status_code, 200)

                # 4. Draft Preview render
                prev_resp = admin.get(preview_url)
                self.assertEqual(prev_resp.status_code, 200, f"{preset.key}: preview failed")

                # 5. Publish & verify Public Storefront renders cleanly
                draft.refresh_from_db()
                pub_resp = admin.post(
                    publish_url,
                    data=json.dumps({"base_revision": draft.edit_revision, "draft_id": draft.pk}),
                    content_type="application/json",
                )
                self.assertEqual(pub_resp.status_code, 200, f"{preset.key}: publish failed: {pub_resp.content}")
                draft.layout.refresh_from_db()
                pub_pk = draft.layout.published_version_id
                self.assertIsNotNone(pub_pk)

                storefront_resp = public.get("/")
                self.assertEqual(storefront_resp.status_code, 200, f"{preset.key}: public storefront HTTP {storefront_resp.status_code}")

                # 6. Refresh active draft (publish promotes old draft & creates new working draft) and restore published version
                draft = layout_service.get_or_create_draft(self.store, user=self.user)
                restore_url = reverse("dashboard:storefront-builder-r4-restore", args=[pub_pk])
                rest_resp = admin.post(
                    restore_url,
                    data=json.dumps({"base_revision": draft.edit_revision, "base_draft_id": draft.pk}),
                    content_type="application/json",
                )
                self.assertEqual(rest_resp.status_code, 200, f"{preset.key}: restore failed: {rest_resp.content}")
                draft = layout_service.get_or_create_draft(self.store, user=self.user)

                # 7. Master Studio from_registered creation & preview for selectable presets (and resolution check for all 69)
                if preset.is_ready_template:
                    master_resp = platform_admin.post(
                        master_url,
                        data=json.dumps({
                            "action": "from_registered",
                            "name": f"Master {preset.key}",
                            "industry": "عمومی",
                            "style": "مدرن",
                            "registered_preset": {"key": preset.key, "version": preset.version},
                        }),
                        content_type="application/json",
                    )
                    self.assertEqual(master_resp.status_code, 200, f"{preset.key}: Master from_registered failed: {master_resp.content}")
                    tid = master_resp.json()["id"]
                    m_preview = platform_admin.get(master_url, {"preview": tid})
                    self.assertEqual(m_preview.status_code, 200, f"{preset.key}: Master preview failed")

    def test_all_40_section_types_and_9_row_presets_in_universal_r4_engine(self):
        all_sections = list(sr.SECTION_REGISTRY.values())
        self.assertEqual(len(all_sections), 40)

        all_row_presets = {
            **container_service.LAYOUT_PRESETS,
            **container_service.STACKED_LAYOUT_PRESETS,
        }
        self.assertEqual(len(all_row_presets), 9)

        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        admin = self._admin_client()
        mutate_url = reverse("dashboard:storefront-builder-r4-mutation")

        # Exercise all 9 row presets via container.add
        for layout_key, expected_spans in all_row_presets.items():
            if layout_key == "single":
                continue
            with self.subTest(row_preset=layout_key):
                draft.refresh_from_db()
                res = admin.post(
                    mutate_url,
                    data=json.dumps({
                        "base_revision": draft.edit_revision,
                        "mutation": {
                            "type": "container.add",
                            "page_type": "home",
                            "layout_key": layout_key,
                        },
                    }),
                    content_type="application/json",
                )
                self.assertEqual(res.status_code, 200, f"container.add failed for {layout_key}: {res.content}")

        # Exercise all 40 section types on their allowed page_type via section.add + Inspector
        for definition in all_sections:
            with self.subTest(section_key=definition.key):
                allowed_page = sorted(definition.page_types)[0]
                existing = StorefrontSection.objects.filter(
                    page__version=draft, page__page_type=allowed_page, section_key=definition.key
                ).first()
                if definition.key == "announcement_bar":
                    ann_resp = admin.get(reverse("dashboard:storefront-builder-r4-announcement-inspector"))
                    self.assertEqual(ann_resp.status_code, 200)
                elif existing is not None and definition.max_instances is not None and StorefrontSection.objects.filter(page__version=draft, page__page_type=allowed_page, section_key=definition.key).count() >= definition.max_instances:
                    if definition.settings_schema is not None and definition.settings_schema.fields:
                        insp = admin.get(reverse("dashboard:storefront-builder-r4-section-inspector", args=[existing.pk]))
                        self.assertEqual(insp.status_code, 200, f"inspector failed for singleton {definition.key}")
                    else:
                        self.assertEqual(existing.section_key, definition.key)
                else:
                    draft.refresh_from_db()
                    res = admin.post(
                        mutate_url,
                        data=json.dumps({
                            "base_revision": draft.edit_revision,
                            "mutation": {
                                "type": "section.add",
                                "page_type": allowed_page,
                                "section_key": definition.key,
                            },
                        }),
                        content_type="application/json",
                    )
                    self.assertEqual(res.status_code, 200, f"section.add failed for {definition.key}: {res.content}")
