from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.stores.models import Store, StoreDomain
from apps.storefront_builder.composition_page_views import validate_public_page_routes
from apps.storefront_builder.composition_schema import CompositionError, validate_composition
from apps.storefront_builder.services import layout_service
from apps.storefront_builder.services.composition_commands import transform_document
from apps.storefront_builder.services.v4_composition_import import convert_v4_template


@override_settings(RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class PublishedCompositionPageTests(TestCase):
    def make_store(self, slug):
        store = Store.objects.create(name=slug, slug=slug, status=Store.Status.ACTIVE)
        host = f"{slug}.localhost"
        StoreDomain.objects.create(
            store=store, hostname=host, is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        return store, Client(HTTP_HOST=host)

    def test_reserved_paths_cannot_be_published_as_composition_pages(self):
        for path in ("/products", "/products/example", "/checkout", "/cart", "/admin-portal", "/pages/about"):
            with self.subTest(path=path), self.assertRaisesRegex(CompositionError, "reserved_storefront_path"):
                validate_public_page_routes({"pages": {path: {}}})

    def test_page_lifecycle_preserves_legacy_home_and_detached_content(self):
        store, client = self.make_store("managed-pages")

        def command(source, operation, **fields):
            return transform_document(
                store=store, source=source, mutation={"type": f"composition.{operation}", **fields},
            )

        document = command({}, "create", placement="home_start")
        legacy_home = next(iter(document["regions"].values()))
        document = command(document, "page_create", path="/about", name="About")
        self.assertNotIn("/", document["pages"])
        self.assertEqual(next(iter(document["regions"].values())), legacy_home)

        def at(placement):
            return next(region for region in document["regions"].values() if region["placement"] == placement)

        for slot in ("header", "footer"):
            with self.subTest(slot=slot):
                document = command(document, "create", placement=f"shared_{slot}")
                shared = at(f"shared_{slot}")
                document = command(document, "page_region", path="/about", slot=slot, mode="override")
                independent = at(f"page:/about:{slot}")
                self.assertTrue(shared["nodes"].keys().isdisjoint(independent["nodes"]))
                for mode in ("hidden", "shared", "override"):
                    document = command(document, "page_region", path="/about", slot=slot, mode=mode)
                    self.assertEqual(document["pages"]["/about"][slot], mode)
                    self.assertEqual(at(f"page:/about:{slot}"), independent)

        region_id, region = next(iter(document["regions"].items()))
        cell_id = region["nodes"][region["root"]]["children"][0]
        document = command(document, "insert", region_id=region_id, parent_cell_id=cell_id, element_type="link",
                           props={"text": "About", "link": {"kind": "internal_path", "value": "/about?x=1#top"}})
        with self.assertRaisesRegex(CompositionError, "page_referenced"):
            command(document, "page_remove", path="/about", confirm_subtree=True)
        for candidate, code in (("/products", "reserved_storefront_path"), ("/about", "page_path_in_use"),
                                ("//other", "invalid_page_path")):
            with self.subTest(candidate=candidate), self.assertRaisesRegex(CompositionError, code):
                command(document, "page_create", path=candidate, name="Invalid")

        previous = at("page:/about:body")
        document = command(document, "page_update", path="/about", new_path="/about/team", name="Team")
        self.assertEqual(at("page:/about/team:body")["root"], previous["root"])
        link_id = next(node_id for node_id, node in at("home_start")["nodes"].items() if node["type"] == "link")
        self.assertEqual(at("home_start")["nodes"][link_id]["props"]["link"]["value"], "/about/team?x=1#top")

        draft = layout_service.get_or_create_draft(store)
        draft.composition = document
        draft.save(update_fields=["composition"])
        layout_service.publish(store)
        self.assertContains(client.get("/"), 'href="/about/team?x=1#top"')
        self.assertContains(client.get("/about/team"), "Team")
        self.assertEqual(client.get("/about").status_code, 404)

        document = command(document, "remove", region_id=region_id, node_id=link_id)
        with self.assertRaisesRegex(CompositionError, "confirmation_required"):
            command(document, "page_remove", path="/about/team")
        document = command(document, "page_remove", path="/about/team", confirm_subtree=True)
        self.assertNotIn("pages", document)
        self.assertFalse(any(region["placement"].startswith("page:") for region in document["regions"].values()))

    def test_published_pages_use_their_own_regions_and_store(self):
        def region(name):
            return {
                "id": name, "name": name, "type": "container", "layoutMode": "flex-col",
                "props": {}, "styles": {"base": {}}, "children": [{
                    "id": f"{name}-text", "name": name, "type": "text",
                    "props": {"text": name}, "styles": {"base": {}}, "children": [],
                }],
            }

        shared_header = region("Shared top")
        shared_header["children"].append({
            "id": "team-link", "name": "Team link", "type": "link", "children": [],
            "props": {"label": "Meet the team", "linkMode": "page", "pageTarget": "Team"},
            "styles": {"base": {}},
        })

        def page(slug, name, header="shared", footer="shared"):
            result = {
                "id": name, "name": name, "slug": slug, "body": region(f"{name} body"),
                "headerMode": header, "footerMode": footer,
            }
            if header == "override":
                result["customHeader"] = region(f"{name} header")
            if footer == "override":
                result["customFooter"] = region(f"{name} footer")
            return result

        store, client = self.make_store("composition-pages")
        _, other_client = self.make_store("other-pages")
        draft = layout_service.get_or_create_draft(store)
        _, draft.composition = convert_v4_template({
            "schemaVersion": "3.0-rastisi-universal-composition",
            "activePageId": "Home",
            "designSystem": {"colors": {}, "typography": {}},
            "sharedRegions": {"header": shared_header, "footer": region("Shared bottom")},
            "pages": [
                page("/", "Home"),
                page("/about/team", "Team", header="override", footer="hidden"),
                page("/contact", "Contact", header="hidden", footer="override"),
            ],
        })
        validate_composition(draft.composition)
        draft.save(update_fields=["composition"])
        self.assertEqual(client.get("/about/team").status_code, 404)
        layout_service.publish(store)

        home = client.get("/")
        self.assertContains(home, "Home body")
        self.assertContains(home, "Shared top")
        self.assertContains(home, "Shared bottom")
        self.assertContains(home, 'href="/about/team"')

        team = client.get("/about/team")
        self.assertContains(team, "Team body")
        self.assertContains(team, "Team header")
        self.assertNotContains(team, "Shared top")
        self.assertNotContains(team, "Shared bottom")
        self.assertNotContains(team, "Home body")

        contact = client.get("/contact")
        self.assertContains(contact, "Contact body")
        self.assertContains(contact, "Contact footer")
        self.assertNotContains(contact, "Shared top")
        self.assertNotContains(contact, "Shared bottom")

        self.assertEqual(other_client.get("/about/team").status_code, 404)
        with self.settings(RASTISI_R4_COMPOSITION_ENABLED=False):
            self.assertEqual(client.get("/about/team").status_code, 404)
            self.assertNotContains(client.get("/"), "Home body")
        self.assertEqual(client.get("/missing").status_code, 404)
        self.assertRedirects(client.get("/products"), "/products/", status_code=301, fetch_redirect_response=False)
