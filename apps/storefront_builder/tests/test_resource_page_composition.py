from collections import Counter
from html.parser import HTMLParser

from django.test import Client, RequestFactory
from django.utils import timezone
from django.urls import reverse

from apps.catalog.models import Category, MerchantCollection
from apps.storefront_builder.services import layout_service, r4_mutation_service, storefront_context_service
from apps.storefront_builder.services.page_resolution_service import resolve_version_page
from apps.stores.models import Store, StoreDomain

from .test_r4_mutation_api import R4MutationApiTestCase


class ResourcePageCompositionTests(R4MutationApiTestCase):
    def mutate(self, kind, page_type, key, **kwargs):
        return self._post_json({
            "base_revision": self._refresh_revision(),
            "mutation": {"type": kind, "page_type": page_type, "resource_key": key, **kwargs},
        })

    def test_studio_renders_unique_ids_for_inherited_and_independent_compositions(self):
        class IdCollector(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = Counter()

            def handle_starttag(self, tag, attrs):
                for name, value in attrs:
                    if name == "id" and value:
                        self.ids[value] += 1

        category = Category.objects.create(store=self.store, name="Category", slug="dom-category")
        key = f"category:{category.pk}"
        url = reverse("dashboard:storefront-builder-r4-editor")
        for owns_composition in (False, True):
            with self.subTest(owns_composition=owns_composition):
                if owns_composition:
                    self.assertEqual(self.mutate("page.composition.customize", "listing", key).status_code, 200)
                response = self.client.get(url, {"page": "listing", "resource": key})
                self.assertEqual(response.status_code, 200)
                parser = IdCollector()
                parser.feed(response.content.decode())
                self.assertEqual([key for key, count in parser.ids.items() if count > 1], [])
                for identifier in ("r4Structure", "r4GlobalDesign", "rsStructureDrawer"):
                    self.assertEqual(parser.ids[identifier], 1)
                history_prefix = "r4" if owns_composition else "r4Inherited"
                for action in ("Undo", "Redo"):
                    self.assertEqual(parser.ids[f"{history_prefix}{action}Button"], 1)
                self.assertEqual(b"data-rs-app-locked" in response.content, not owns_composition)

    def test_category_inheritance_publication_and_history(self):
        parent = Category.objects.create(store=self.store, name="Parent", slug="parent")
        child = Category.objects.create(store=self.store, name="Child", slug="child", parent=parent)
        parent_key, child_key = f"category:{parent.pk}", f"category:{child.pk}"
        context = {"design_category": child}
        base = self.draft.get_page("listing")

        self.assertEqual(self.mutate("page.composition.customize", "listing", parent_key).status_code, 200)
        inherited = resolve_version_page(self.draft, "listing", context)
        self.assertEqual(inherited.resource_key, parent_key)
        self.assertEqual(self.mutate("page.composition.customize", "listing", child_key).status_code, 200)
        custom = resolve_version_page(self.draft, "listing", context)
        self.assertEqual(custom.resource_key, child_key)

        base_rows = base.containers.count()
        scoped_rows = custom.containers.count()
        response = self.mutate("row.add", "listing", child_key)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(custom.containers.count(), scoped_rows + 1)
        self.assertEqual(base.containers.count(), base_rows)
        cell = custom.containers.order_by("-order", "-pk").first().cells.first()
        response = self.mutate("cell.add_section", "listing", child_key, cell_id=cell.pk, section_key="rich_text")
        self.assertEqual(response.status_code, 200, response.content)
        section = cell.blocks.get(section_key="rich_text")
        response = self.mutate("section.update_settings", "listing", child_key,
                               section_id=section.pk, patch={"body_html": "<p>Child composition marker</p>"})
        self.assertEqual(response.status_code, 200, response.content)

        response = self.client.get(reverse("dashboard:storefront-builder-r4-editor"), {"page": "listing", "resource": child_key})
        self.assertContains(response, 'data-r4-composition-action="reset"')
        response = self.client.get(reverse("dashboard:storefront-builder-draft-preview"), {"page": "listing", "resource": child_key})
        self.assertEqual(response.context["storefront_page"].resource_key, child_key)
        self.assertContains(response, "Child composition marker")

        self.assertEqual(self.mutate("page.composition.reset", "listing", child_key).status_code, 200)
        self.assertEqual(resolve_version_page(self.draft, "listing", context).resource_key, parent_key)
        r4_mutation_service.apply_history_command(
            store=self.store, actor=self.staff, base_revision=self._refresh_revision(), command="undo",
        )
        self.assertEqual(resolve_version_page(self.draft, "listing", context).containers.count(), scoped_rows + 1)
        published = layout_service.publish(self.store, user=self.staff)
        public_context = storefront_context_service.build_universal_storefront_context(
            RequestFactory().get("/"), self.store, "listing", page_context=context,
        )
        self.assertEqual(public_context["storefront_page"].resource_key, child_key)
        self.assertIn("Child composition marker", str(public_context["render_items"]))
        hostname = "resource-composition.rastisi.localhost"
        StoreDomain.objects.create(
            store=self.store, hostname=hostname, is_primary=True, verified_at=timezone.now(),
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
        )
        client = Client(HTTP_HOST=hostname)
        listing = reverse("catalog:product-list")
        response = client.get(listing, {"category": child.slug})
        self.assertContains(response, "Child composition marker")
        response = client.get(listing, {"category": child.slug}, HTTP_HX_REQUEST="true")
        self.assertEqual(response["HX-Redirect"], f"{listing}?category={child.slug}")
        response = client.get(listing, HTTP_HX_REQUEST="true", HTTP_X_STOREFRONT_COMPOSITION=child_key)
        self.assertEqual(response["HX-Redirect"], listing)
        response = client.get(listing, {"category": child.slug}, HTTP_HX_REQUEST="true",
                              HTTP_X_STOREFRONT_COMPOSITION=child_key)
        self.assertNotIn("HX-Redirect", response)

        reopened = layout_service.get_or_create_draft(self.store, user=self.staff)
        for version in (published, reopened):
            page = resolve_version_page(version, "listing", context)
            self.assertEqual(page.resource_key, child_key)
            self.assertEqual(page.containers.count(), scoped_rows + 1)

    def test_collection_scope_rejects_foreign_and_wrong_type(self):
        collection = MerchantCollection.objects.create(store=self.store, name="Home", slug="home")
        other = Store.objects.create(name="Other", slug="resource-composition-other")
        foreign = MerchantCollection.objects.create(store=other, name="Foreign", slug="foreign")
        key = f"collection:{collection.pk}"
        for page_type, target in (("listing", key), ("collection", f"collection:{foreign.pk}")):
            response = self.mutate("page.composition.customize", page_type, target)
            self.assertEqual(response.status_code, 400)

        response = self.mutate("page.composition.customize", "collection", key)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(resolve_version_page(self.draft, "collection", {"collection": collection}).resource_key, key)
        self.assertEqual(resolve_version_page(self.draft, "collection", {"collection": foreign}).resource_key, "")


class CommercialDesignPreviewTests(R4MutationApiTestCase):
    def test_commerce_density_options_use_the_existing_appearance_mutation(self):
        preview_url = reverse("dashboard:storefront-builder-draft-preview")
        for page, surface in (("checkout", "compact"), ("account", "roomy")):
            response = self._post_json({
                "base_revision": self._refresh_revision(),
                "mutation": {"type": "appearance.update", "patch": {
                    "page_surfaces": {page: surface},
                }},
            })
            self.assertEqual(response.status_code, 200, response.content)
            self.assertContains(
                self.client.get(preview_url, {"page": page}), f'data-page-surface="{surface}"',
            )

    def test_opt_in_checkout_shell_keeps_stepper_in_draft_and_published(self):
        preview_url = reverse("dashboard:storefront-builder-draft-preview")
        baseline = self.client.get(preview_url, {"page": "checkout"})
        self.assertContains(baseline, 'class="top"')
        self.assertContains(baseline, 'class="stepper-bar"')
        for shell, expected in (("other", 400), ("storefront", 200)):
            response = self._post_json({
                "base_revision": self._refresh_revision(),
                "mutation": {"type": "appearance.update", "patch": {"commerce_shell": shell}},
            })
            self.assertEqual(response.status_code, expected, response.content)
        preview = self.client.get(preview_url, {"page": "checkout"})
        self.assertTrue(preview.context["commerce_storefront_shell"])
        self.assertContains(preview, 'class="stepper-bar"')
        self.assertNotContains(preview, 'class="top"')
        self.assertEqual(preview["Content-Security-Policy"], "form-action 'none'; connect-src 'none'")
        layout_service.publish(self.store, user=self.staff)
        hostname = "commerce-shell.rastisi.localhost"
        StoreDomain.objects.create(
            store=self.store, hostname=hostname, is_primary=True, verified_at=timezone.now(),
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
        )
        public = Client(HTTP_HOST=hostname).get(reverse("orders:checkout-step1"))
        self.assertTrue(public.context["commerce_storefront_shell"])
        self.assertContains(public, 'class="stepper-bar"')
        self.assertNotContains(public, 'class="top"')

    def test_staff_can_preview_versioned_surfaces_without_commerce_writes(self):
        from apps.cart.models import Cart
        from apps.orders.models import Order

        surfaces = ("checkout", "payment", "account", "order", "wishlist", "login", "content_page")
        self.draft.appearance_config = {"page_surfaces": dict.fromkeys(surfaces, "panel")}
        self.draft.save(update_fields=["appearance_config"])
        counts = (Cart.objects.count(), Order.objects.count())
        for surface in surfaces:
            with self.subTest(surface=surface):
                response = self.client.get(reverse("dashboard:storefront-builder-draft-preview"), {"page": surface})
                self.assertContains(response, 'data-page-surface="panel"')
                self.assertContains(response, '<main class="sfb-storefront-canvas" inert')
                self.assertIn("form-action 'none'", response["Content-Security-Policy"])
                self.assertEqual(response.context["storefront_version"].pk, self.draft.pk)
        self.assertEqual((Cart.objects.count(), Order.objects.count()), counts)
