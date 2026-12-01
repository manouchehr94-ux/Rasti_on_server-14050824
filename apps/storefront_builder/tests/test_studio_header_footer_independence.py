"""Header and footer are changed on their OWN from the Studio (click them on the canvas → the Global Design panel's variant picker), never by
re-applying a whole template. Verified on the Hero-Stage templates where the header lives INSIDE the stage: one header only (no duplicate),
the hero / pictures / texts / menus / footer untouched, one Undo/Redo step, Draft-only until Publish, Store-scoped. Throw-away database only."""

import json
import re

from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.content.models import MediaAsset
from apps.storefront_builder import global_region_registry as regions, hero_stage
from apps.storefront_builder.models import StorefrontLayoutVersion
from apps.storefront_builder.services import layout_service as svc
from apps.stores.models import Store, StoreDomain

from .test_hero_stage_templates import PUBLIC_A, _png
from .test_r4_mutation_api import R4MutationApiTestCase

STAGE_TEMPLATES = ("dual_atelier", "editorial_noir", "glass_commerce", "asymmetric_canvas")


def _other_variant(region, current):
    return next(v.key for v in regions.list_global_variants(region) if v.key != current)


@override_settings(ALLOWED_HOSTS=["*"])
class HeaderFooterIndependenceTests(R4MutationApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        StoreDomain.objects.create(
            store=self.store, hostname=PUBLIC_A, is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        self.public = Client(HTTP_HOST=PUBLIC_A)
        MediaAsset.objects.create(store=self.store, image=_png("hf-a.png", (90, 120, 200)))
        self.other_store = Store.objects.create(name="فروشگاه دیگر", slug="hf-other", admin_subdomain="hf-other", status=Store.Status.ACTIVE)

    # helpers ------------------------------------------------------------------------------------------------------------------
    def _draft(self):
        return svc.get_or_create_draft(self.store, user=self.staff)

    def _apply_whole(self, key):
        response = self.client.post(reverse("dashboard:storefront-builder-apply-preset"), {"preset_key": key, "confirm_preset_apply": "1"})
        self.assertEqual(response.status_code, 302, key)

    def _mutate(self, mutation, *, expect=200):
        response = self.client.post(
            reverse("dashboard:storefront-builder-r4-mutation"),
            data=json.dumps({"base_revision": self._draft().edit_revision, "mutation": mutation}), content_type="application/json",
        )
        self.assertEqual(response.status_code, expect, response.content[:300])
        return response

    def _history(self, command):
        response = self.client.post(
            reverse("dashboard:storefront-builder-r4-history"),
            data=json.dumps({"base_revision": self._draft().edit_revision, "command": command}), content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content[:300])

    def _publish(self):
        response = self.client.post(
            reverse("dashboard:storefront-builder-r4-publish"),
            data=json.dumps({"base_revision": self._draft().edit_revision}), content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content[:300])
        cache.clear()

    def _sections(self):
        return [(s.section_key, s.pk) for s in self._draft().get_page("home").sections.order_by("order", "id")]

    def _stage(self):
        return self._draft().get_page("home").sections.get(section_key=hero_stage.SECTION_KEY)

    def _header_variant(self):
        return self._draft().effective_header_config()["header_variant"]

    def _footer_variant(self):
        return self._draft().effective_footer_config()["footer_variant"]

    def _preview_headers(self):
        html = self.client.get(reverse("dashboard:storefront-builder-preview")).content.decode()
        return len(re.findall(r"<header\b", html)), html

    def test_cart_drawer_is_opt_in_and_uses_draft_and_public_versions(self):
        self._apply_whole("dual_atelier")
        self._publish()
        draft_url = reverse("dashboard:storefront-builder-draft-preview")
        self.assertNotContains(self.public.get("/"), 'class="store-cart-drawer"')

        self._mutate({"type": "header.update", "patch": {"cart_drawer_enabled": True}})
        preview = self.client.get(draft_url)
        self.assertContains(preview, 'class="store-cart-drawer"')
        self.assertNotContains(preview, "data-cart-preview-url")
        self.assertNotContains(self.public.get("/"), 'class="store-cart-drawer"')

        self._history("undo")
        self.assertNotContains(self.client.get(draft_url), 'class="store-cart-drawer"')
        self._history("redo")
        self.assertContains(self.client.get(draft_url), 'class="store-cart-drawer"')
        self._publish()
        self.assertContains(self.public.get("/"), 'data-cart-preview-url="/cart/preview/?presentation=drawer"')

        summary = self.public.get(reverse("cart:preview"), {"mode": "mini_cart"})
        self.assertContains(summary, 'class="cart-preview-body"')
        self.assertIn("private", summary["Cache-Control"])
        self.assertIn("no-store", summary["Cache-Control"])
        self.assertEqual(self.public.post(reverse("cart:preview")).status_code, 405)

    def test_contact_form_style_uses_the_same_versioned_public_and_draft_template(self):
        from apps.content.models import ContentPage

        self._apply_whole("dual_atelier")
        self._publish()
        cms = ContentPage.objects.create(
            store=self.store, title="تماس استودیو", slug="studio-contact", body="توضیح تماس",
            status=ContentPage.Status.PUBLISHED, published_at=timezone.now(), contact_form_enabled=True,
        )
        public_url = reverse("content:page-detail", args=[cms.slug])
        preview_url = reverse("dashboard:storefront-builder-draft-preview") + "?page=content_contact"
        style_marker = 'class="content-contact-form content-contact-form--panel"'

        self._mutate({"type": "appearance.update", "patch": {"contact_form_style": []}}, expect=400)
        self._mutate({"type": "appearance.update", "patch": {"contact_form_style": "panel"}})
        draft = self.client.get(preview_url)
        self.assertContains(draft, style_marker)
        self.assertContains(draft, cms.title)
        self.assertNotContains(draft, reverse("content:page-contact-submit", args=[cms.slug]))
        self.assertNotContains(self.public.get(public_url), style_marker)
        self.assertEqual(self.client.post(preview_url).status_code, 405)

        self._history("undo")
        self.assertNotContains(self.client.get(preview_url), style_marker)
        self._history("redo")
        self.assertContains(self.client.get(preview_url), style_marker)
        self._publish()
        public = self.public.get(public_url)
        self.assertContains(public, style_marker)
        self.assertContains(public, reverse("content:page-contact-submit", args=[cms.slug]))

    def test_resource_surfaces_inherit_and_use_draft_history_and_publish(self):
        from apps.catalog.models import Category, MerchantCollection

        parent = Category.objects.create(store=self.store, name="والد", slug="surface-parent")
        child = Category.objects.create(store=self.store, parent=parent, name="فرزند", slug="surface-child")
        collection = MerchantCollection.objects.create(store=self.store, name="مجموعه", slug="surface-set")
        foreign = Category.objects.create(store=self.other_store, name="خارج", slug="surface-foreign")
        self._apply_whole("dual_atelier")
        self._publish()
        preview_url = reverse("dashboard:storefront-builder-draft-preview")
        editor = self.client.get(reverse("dashboard:storefront-builder-r4-editor"))
        self.assertContains(editor, f'data-r4-page-surface-key="category:{child.pk}"')
        self.assertNotContains(editor, f'data-r4-page-surface-key="category:{foreign.pk}"')

        def change(key, value, expected=200):
            self._mutate({"type": "appearance.update", "patch": {"page_surfaces": {key: value}}}, expect=expected)

        change(f"category:{foreign.pk}", "panel", expected=400)
        change(f"category:{parent.pk}", "panel")
        change(f"collection:{collection.pk}", "wide")
        child_url = reverse("catalog:product-list") + f"?category={child.slug}"
        collection_url = reverse("catalog:collection-detail", args=[collection.slug])
        child_preview = f"{preview_url}?page=listing&category={child.slug}"
        collection_preview = f"{preview_url}?page=collection&collection={collection.slug}"
        self.assertContains(self.client.get(child_preview), 'data-page-surface="panel"')
        self.assertContains(self.client.get(collection_preview), 'data-page-surface="wide"')
        self.assertNotContains(self.public.get(child_url), "data-page-surface")
        change(f"category:{child.pk}", "wide")
        self.assertContains(self.client.get(child_preview), 'data-page-surface="wide"')
        self._history("undo")
        self.assertContains(self.client.get(child_preview), 'data-page-surface="panel"')
        self._history("redo")
        self.assertContains(self.client.get(child_preview), 'data-page-surface="wide"')
        change(f"category:{child.pk}", "default")
        self.assertContains(self.client.get(child_preview), 'data-page-surface="panel"')
        self._publish()
        self.assertContains(self.public.get(child_url), 'data-page-surface="panel"')
        self.assertContains(self.public.get(collection_url), 'data-page-surface="wide"')

    # header ------------------------------------------------------------------------------------------------------------------
    def test_changing_only_the_header_keeps_everything_else_on_every_unified_header_template(self):
        for key in STAGE_TEMPLATES:
            with self.subTest(template=key):
                self._apply_whole(key)
                sections, stage = self._sections(), dict(self._stage().settings)
                footer, provenance = self._draft().effective_footer_config(), self._draft().template_provenance
                before_headers, _ = self._preview_headers()
                self.assertGreaterEqual(before_headers, 1, "the preview really renders a header")
                current = self._header_variant()
                revision = self._draft().edit_revision

                target = _other_variant(regions.GLOBAL_HEADER_REGION, current)
                self._mutate({"type": "header.update", "patch": {"header_variant": target}})

                self.assertEqual(self._header_variant(), target)
                self.assertEqual(self._sections(), sections, "no section added, removed or re-created")
                self.assertEqual(self._stage().settings, stage, "hero, pictures, texts, header mode and slots are untouched")
                self.assertEqual(self._draft().effective_footer_config(), footer)
                self.assertEqual(self._draft().template_provenance, provenance, "the template identity is not replaced")
                self.assertEqual(self._draft().edit_revision, revision + 1, "exactly one revision")
                after_headers, _ = self._preview_headers()
                self.assertEqual(after_headers, before_headers, "never a second header")

                self._history("undo")
                self.assertEqual(self._header_variant(), current)
                self._history("redo")
                self.assertEqual(self._header_variant(), target)

    def test_the_header_change_is_draft_only_until_publish(self):
        self._apply_whole("dual_atelier")
        self._publish()
        published_before = StorefrontLayoutVersion.objects.get(layout__store=self.store, status="published")
        variant_before = published_before.effective_header_config()["header_variant"]
        target = _other_variant(regions.GLOBAL_HEADER_REGION, variant_before)

        self._mutate({"type": "header.update", "patch": {"header_variant": target}})
        published_now = StorefrontLayoutVersion.objects.get(layout__store=self.store, status="published")
        self.assertEqual(published_now.pk, published_before.pk)
        self.assertEqual(published_now.effective_header_config()["header_variant"], variant_before, "Publish has not been pressed")

        self._publish()
        published_after = StorefrontLayoutVersion.objects.get(layout__store=self.store, status="published")
        self.assertEqual(published_after.effective_header_config()["header_variant"], target)

    def test_menus_logo_and_contact_data_are_never_part_of_a_header_variant_change(self):
        self._apply_whole("glass_commerce")
        config_before = dict(self._draft().effective_header_config())
        self._mutate({"type": "header.update", "patch": {"header_variant": _other_variant(regions.GLOBAL_HEADER_REGION, config_before["header_variant"])}})
        config_after = self._draft().effective_header_config()
        changed = {key for key in config_after if config_after[key] != config_before.get(key)}
        self.assertEqual(changed, {"header_variant"}, "only the variant moved; toggles / announcement / blocks / geometry are untouched")

    def test_an_unknown_header_variant_is_refused_and_nothing_is_written(self):
        self._apply_whole("dual_atelier")
        revision, variant = self._draft().edit_revision, self._header_variant()
        response = self._mutate({"type": "header.update", "patch": {"header_variant": "no_such_variant"}}, expect=400)
        self.assertFalse(response.json()["ok"])
        self.assertEqual((self._draft().edit_revision, self._header_variant()), (revision, variant))

    # footer ------------------------------------------------------------------------------------------------------------------
    def test_changing_only_the_footer_keeps_header_hero_and_sections(self):
        for key in STAGE_TEMPLATES:
            with self.subTest(template=key):
                self._apply_whole(key)
                sections, stage = self._sections(), dict(self._stage().settings)
                header = dict(self._draft().effective_header_config())
                current = self._footer_variant()
                target = _other_variant(regions.GLOBAL_FOOTER_REGION, current)
                revision = self._draft().edit_revision

                self._mutate({"type": "footer.update", "patch": {"footer_variant": target}})

                self.assertEqual(self._footer_variant(), target)
                self.assertEqual(self._sections(), sections)
                self.assertEqual(self._stage().settings, stage)
                self.assertEqual(self._draft().effective_header_config(), header)
                self.assertEqual(self._draft().edit_revision, revision + 1)
                self._history("undo")
                self.assertEqual(self._footer_variant(), current)
                self._history("redo")
                self.assertEqual(self._footer_variant(), target)

    def test_the_footer_variant_picker_lists_real_registered_variants_only(self):
        response = self.client.get(reverse("dashboard:storefront-builder-r4-editor"))
        listed = [v["key"] if isinstance(v, dict) else v.key for v in response.context["global_design"]["footer_variants"]]
        self.assertEqual(listed, [v.key for v in regions.list_global_variants(regions.GLOBAL_FOOTER_REGION)])
        listed_header = [v["key"] if isinstance(v, dict) else v.key for v in response.context["global_design"]["header_variants"]]
        self.assertEqual(listed_header, [v.key for v in regions.list_global_variants(regions.GLOBAL_HEADER_REGION)])

    # tenancy -----------------------------------------------------------------------------------------------------------------
    def test_another_stores_draft_is_never_touched(self):
        svc.get_or_create_layout(self.other_store)
        other_draft = svc.get_or_create_draft(self.other_store, user=self.staff)
        snapshot = (other_draft.edit_revision, other_draft.effective_header_config(), other_draft.effective_footer_config())
        self._apply_whole("dual_atelier")
        self._mutate({"type": "header.update", "patch": {"header_variant": _other_variant(regions.GLOBAL_HEADER_REGION, self._header_variant())}})
        self._mutate({"type": "footer.update", "patch": {"footer_variant": _other_variant(regions.GLOBAL_FOOTER_REGION, self._footer_variant())}})
        other_draft.refresh_from_db()
        self.assertEqual((other_draft.edit_revision, other_draft.effective_header_config(), other_draft.effective_footer_config()), snapshot)

    def test_the_studio_wires_canvas_header_and_footer_clicks_to_the_global_design_pickers(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        preview = (root / "templates" / "storefront_builder" / "preview.html").read_text(encoding="utf-8")
        composer = (root / "static" / "storefront_builder" / "r4_composer.js").read_text(encoding="utf-8")
        studio = (root / "static" / "storefront_builder" / "r4_studio.js").read_text(encoding="utf-8")
        # a click on ANY element of the header drawn inside a Hero Stage (links included) opens the header picker instead of selecting the stage
        self.assertRegex(composer, r"t\.closest\('\.hs-header'\)\) \{\s*evt\.preventDefault\(\); evt\.stopPropagation\(\);\s*st\.sel = null; st\.menu = false;\s*S\.openGlobal\('header'\)")
        self.assertNotIn("!isInteractive(target, embeddedHeader)", preview)
        for message in ("sfb:openHeaderSettings", "sfb:openFooterSettings"):
            self.assertIn(message, preview)
            self.assertIn(message, composer)
        self.assertIn("rsGlobalHeader", studio)
        self.assertIn("rsGlobalFooter", studio)
        html = self.client.get(reverse("dashboard:storefront-builder-r4-editor")).content.decode()
        self.assertIn('id="r4GlobalHeaderVariant"', html)
        self.assertIn('id="r4GlobalFooterVariant"', html)
