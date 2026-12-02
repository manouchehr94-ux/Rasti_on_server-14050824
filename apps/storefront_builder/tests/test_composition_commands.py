from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.stores.models import Store
from apps.storefront_builder.services import layout_service, r4_mutation_service as r4


@override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
class CompositionCommandTests(TestCase):
    def setUp(self):
        self.actor = get_user_model().objects.create_user(username="composition-actor")
        self.store = Store.objects.create(name="Composition tenant", slug="composition-tenant")
        self.draft = layout_service.get_or_create_draft(self.store)

    def run_command(self, command, **fields):
        self.draft.refresh_from_db()
        return r4.apply_mutation(
            store=self.store, actor=self.actor, base_revision=self.draft.edit_revision,
            mutation={"type": command, "draft_id": self.draft.pk, "operation_id": str(uuid4()), **fields},
        )

    def region(self):
        self.draft.refresh_from_db()
        return next(iter(self.draft.composition["regions"].items()))

    def test_receipt_replays_and_conflicts_are_atomic(self):
        mutation = {"type": "composition.create", "draft_id": self.draft.pk, "operation_id": str(uuid4())}
        options = {"store": self.store, "actor": self.actor, "base_revision": 0}
        self.assertEqual(r4.apply_mutation(**options, mutation=mutation), 1)
        self.assertEqual(r4.apply_mutation(**options, mutation=mutation), 1)
        with self.assertRaisesRegex(r4.R4MutationError, "operation_id_conflict"):
            r4.apply_mutation(**options, mutation={**mutation, "extra": True})
        self.assertEqual(self.draft.edit_history_entries.count(), 1)
        with self.assertRaises(r4.R4StaleRevision):
            r4.apply_mutation(**options, mutation={**mutation, "operation_id": str(uuid4())})
        self.draft.refresh_from_db()
        self.assertEqual(len(self.draft.composition["regions"]), 1)

    def test_resize_split_and_move_preserve_leaf_identity_and_mobile_axis(self):
        self.run_command("composition.create")
        region_id, region = self.region()
        root = region["root"]
        first = region["nodes"][root]["children"][0]
        self.run_command("composition.update", region_id=region_id, node_id=root, breakpoint="mobile", axis="block")
        self.run_command("composition.split", region_id=region_id, cell_id=first, count=3, axis="inline")
        _, region = self.region()
        left, middle, right = region["nodes"][root]["children"]
        self.assertEqual(left, first)
        self.run_command(
            "composition.resize", region_id=region_id, container_id=root,
            leading_cell=left, trailing_cell=middle, leading_weight=2000,
        )
        self.run_command(
            "composition.resize", region_id=region_id, container_id=root,
            leading_cell=middle, trailing_cell=right, leading_weight=2000,
        )
        self.run_command(
            "composition.insert", region_id=region_id, parent_cell_id=middle,
            element_type="text", props={"text": "خبر تازه"},
        )
        _, region = self.region()
        leaf = region["nodes"][middle]["children"][0]
        self.run_command("composition.split", region_id=region_id, cell_id=middle, count=2, axis="block")
        _, region = self.region()
        nodes = region["nodes"]
        nested = nodes[nodes[middle]["children"][0]]
        self.assertEqual(nodes[nested["children"][0]]["children"], [leaf])
        self.assertEqual([track["weight"] for track in nodes[root]["layout"]["tracks"]], [2000, 2000, 6000])
        self.assertEqual(nodes[root]["overrides"]["mobile"]["layout"]["axis"], "block")
        self.run_command("composition.move", region_id=region_id, node_id=leaf, parent_cell_id=right)
        _, region = self.region()
        self.assertEqual(region["nodes"][right]["children"], [leaf])
        self.draft.refresh_from_db()
        r4.apply_history_command(
            store=self.store, actor=self.actor, base_revision=self.draft.edit_revision, command="undo",
        )
        _, region = self.region()
        self.assertEqual(region["nodes"][nested["children"][0]]["children"], [leaf])

    def test_replaced_draft_cannot_replay_even_at_the_same_revision(self):
        old_id = self.draft.pk
        layout_service.discard_draft(self.store)
        current = layout_service.get_or_create_draft(self.store)
        with self.assertRaises(r4.R4StaleRevision) as caught:
            r4.apply_mutation(
                store=self.store, actor=self.actor, base_revision=0,
                mutation={"type": "composition.create", "draft_id": old_id, "operation_id": str(uuid4())},
            )
        self.assertEqual(caught.exception.current_draft_id, current.pk)
        self.assertEqual(current.composition, {})

    def test_unplaced_composition_blocks_publish_until_explicitly_mounted(self):
        self.run_command("composition.create")
        with self.assertRaisesRegex(r4.R4MutationError, "composition_unplaced"):
            r4.publish_draft(store=self.store, actor=self.actor, base_revision=1)
        region_id, _ = self.region()
        self.run_command("composition.place", region_id=region_id, placement="before_header")
        published = r4.publish_draft(store=self.store, actor=self.actor, base_revision=2)
        self.assertEqual(published.composition["regions"][region_id]["placement"], "before_header")

    def test_visual_add_cell_and_duplicate_keep_responsive_nodes_independent(self):
        self.run_command("composition.create")
        region_id, region = self.region()
        root = region["root"]
        cell = region["nodes"][root]["children"][0]
        self.run_command("composition.update", region_id=region_id, node_id=root, breakpoint="mobile", axis="block")
        self.run_command("composition.layout", region_id=region_id, container_id=root, count=3, axis="inline")
        self.run_command("composition.add_cell", region_id=region_id, container_id=root)
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell, element_type="container")
        _, region = self.region()
        original = region["nodes"][cell]["children"][0]
        self.run_command("composition.duplicate", region_id=region_id, node_id=original)
        _, region = self.region()
        nodes = region["nodes"]
        source, copy = nodes[cell]["children"]
        self.assertEqual(source, original)
        self.assertNotEqual(nodes[source]["children"], nodes[copy]["children"])
        self.assertEqual(nodes[copy]["layout"]["tracks"][0]["cell"], nodes[copy]["children"][0])
        for layout in (nodes[root]["layout"], nodes[root]["overrides"]["mobile"]["layout"]):
            self.assertEqual([track["cell"] for track in layout["tracks"]], nodes[root]["children"])
            self.assertEqual(sum(track["weight"] for track in layout["tracks"]), 10000)
        self.assertEqual(nodes[root]["overrides"]["mobile"]["layout"]["axis"], "block")
