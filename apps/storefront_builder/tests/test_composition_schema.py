from copy import deepcopy
from uuid import UUID

from django.test import SimpleTestCase, TestCase

from apps.storefront_builder.composition_schema import CompositionError, validate_composition
from apps.storefront_builder.services import edit_history_service, layout_service
from apps.stores.models import Store

REGION, ROOT, LEFT, CENTER, RIGHT, BUTTON = [str(UUID(int=n)) for n in range(1, 7)]


def document():
    cells = [LEFT, CENTER, RIGHT]
    return {
        "schema_version": 1,
        "regions": {
            REGION: {
                "placement": "before_header",
                "root": ROOT,
                "nodes": {
                    ROOT: {
                        "type": "container",
                        "children": cells,
                        "layout": {
                            "axis": "inline",
                            "tracks": [
                                {"cell": cell, "weight": weight}
                                for cell, weight in zip(cells, (2000, 2000, 6000))
                            ],
                        },
                        "overrides": {
                            "mobile": {
                                "layout": {
                                    "axis": "block",
                                    "tracks": [
                                        {"cell": cell, "weight": weight}
                                        for cell, weight in zip(cells, (3334, 3333, 3333))
                                    ],
                                },
                            },
                        },
                    },
                    LEFT: {"type": "cell", "children": [BUTTON]},
                    CENTER: {"type": "cell", "children": []},
                    RIGHT: {"type": "cell", "children": []},
                    BUTTON: {
                        "type": "button",
                        "props": {
                            "text": "مشاهدهٔ محصولات",
                            "link": {"kind": "internal_path", "value": "/products/?q=gift"},
                        },
                    },
                },
            },
        },
    }


class CompositionSchemaTests(SimpleTestCase):
    def setUp(self):
        self.document = document()
        self.region = self.document["regions"][REGION]
        self.nodes = self.region["nodes"]

    def test_legacy_empty_document_and_fractional_tracks(self):
        validate_composition({})
        saved = deepcopy(self.document)
        validate_composition(self.document)
        self.assertEqual(self.document, saved)

    def test_mobile_override_must_cover_all_cells_in_reading_order(self):
        tracks = self.nodes[ROOT]["overrides"]["mobile"]["layout"]["tracks"]
        tracks.reverse()
        with self.assertRaisesRegex(CompositionError, "invalid_track_distribution"):
            validate_composition(self.document)

    def test_cycle_and_multiple_parents_are_rejected(self):
        self.nodes[LEFT]["children"].append(ROOT)
        with self.assertRaisesRegex(CompositionError, "repeated_child"):
            validate_composition(self.document)
        self.nodes[LEFT]["children"].remove(ROOT)
        self.nodes[RIGHT]["children"].append(BUTTON)
        with self.assertRaisesRegex(CompositionError, "repeated_child"):
            validate_composition(self.document)

    def test_orphan_and_invalid_parent_are_rejected(self):
        self.nodes[LEFT]["children"] = []
        with self.assertRaisesRegex(CompositionError, "orphan_node"):
            validate_composition(self.document)
        self.nodes[LEFT]["children"] = [BUTTON]
        self.nodes[BUTTON] = {"type": "cell", "children": []}
        with self.assertRaisesRegex(CompositionError, "invalid_parent_child"):
            validate_composition(self.document)

    def test_unsafe_links_and_raw_css_are_rejected(self):
        for url in ("javascript:void(0)", "//evil.example", "/%2fother.example", "/%5cother.example"):
            with self.subTest(url=url):
                self.nodes[BUTTON]["props"]["link"]["value"] = url
                with self.assertRaisesRegex(CompositionError, "unsafe_url"):
                    validate_composition(self.document)
        self.nodes[BUTTON]["props"]["link"] = {"kind": "external_https", "value": "https://example.com/sale"}
        validate_composition(self.document)
        self.nodes[BUTTON]["style"] = {"foreground": "url(https://example.com)"}
        with self.assertRaisesRegex(CompositionError, "invalid_color"):
            validate_composition(self.document)

    def test_image_requires_asset_from_callers_store_scope(self):
        self.nodes[BUTTON] = {"type": "image", "props": {"asset_id": 41, "alt": "Gift box"}}
        with self.assertRaisesRegex(CompositionError, "unknown_asset"):
            validate_composition(self.document, asset_ids={42})
        validate_composition(self.document, asset_ids={41})

    def test_icon_resolves_using_premium_registry(self):
        self.nodes[BUTTON] = {"type": "icon", "props": {"key": "RS-0102"}}
        validate_composition(self.document)
        self.nodes[BUTTON]["props"]["key"] = "<svg>"
        with self.assertRaisesRegex(CompositionError, "unknown_icon"):
            validate_composition(self.document)


class CompositionVersionTests(TestCase):
    def test_composition_participates_in_version_clone_history_and_fingerprint(self):
        store = Store.objects.create(name="Composition tenant", slug="composition-tenant")
        draft = layout_service.get_or_create_draft(store)
        previous_fingerprint = draft.compute_fingerprint()
        before = edit_history_service.snapshot_draft(draft)
        draft.composition = document()
        draft.save(update_fields=["composition"])
        self.assertNotEqual(draft.compute_fingerprint(), previous_fingerprint)
        after = edit_history_service.snapshot_draft(draft)
        edit_history_service.restore_draft_state(draft, before)
        draft.refresh_from_db()
        self.assertEqual(draft.composition, {})
        edit_history_service.restore_draft_state(draft, after)
        published = layout_service.publish(store)
        self.assertEqual(published.composition, document())
        clone = layout_service.get_or_create_draft(store)
        self.assertEqual(clone.composition, published.composition)
        restored = layout_service.restore_version(store, published.pk)
        self.assertEqual(restored.composition, published.composition)
