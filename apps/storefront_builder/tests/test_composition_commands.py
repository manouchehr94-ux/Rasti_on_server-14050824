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

    def test_tracks_can_expand_to_twelve_and_remove_only_empty_cells(self):
        self.run_command("composition.create", placement="before_header")
        region_id, region = self.region()
        root = region["root"]
        for _ in range(11):
            self.run_command("composition.add_cell", region_id=region_id, container_id=root)
        with self.assertRaisesRegex(r4.R4MutationError, "track_limit"):
            self.run_command("composition.add_cell", region_id=region_id, container_id=root)
        _, region = self.region()
        first, *_, last = region["nodes"][root]["children"]
        self.run_command("composition.update", region_id=region_id, node_id=root, breakpoint="mobile", axis="block")
        self.run_command("composition.remove_cell", region_id=region_id, container_id=root, cell_id=last)
        self.run_command("composition.equalize_tracks", region_id=region_id, container_id=root, breakpoint="mobile")
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=first,
                         element_type="text", props={"text": "keep"})
        with self.assertRaisesRegex(r4.R4MutationError, "not_removable_cell"):
            self.run_command("composition.remove_cell", region_id=region_id, container_id=root, cell_id=first)
        _, region = self.region()
        tracks = region["nodes"][root]["overrides"]["mobile"]["layout"]["tracks"]
        self.assertEqual(len(tracks), 11)
        self.assertEqual(sum(track["weight"] for track in tracks), 10_000)
        self.assertLessEqual(max(track["weight"] for track in tracks) - min(track["weight"] for track in tracks), 1)
        self.assertNotIn(last, region["nodes"])

    def test_builtin_section_layouts_are_editable_and_responsive(self):
        self.run_command("composition.create", placement="before_header")
        region_id, region = self.region()
        host_cell = region["nodes"][region["root"]]["children"][0]
        for preset, axis, count in (("three_columns", "inline", 3), ("two_rows", "block", 2)):
            with self.subTest(preset=preset):
                self.run_command("composition.insert", region_id=region_id, parent_cell_id=host_cell,
                                 element_type="container", preset=preset)
                _, region = self.region()
                nodes = region["nodes"]
                container = nodes[nodes[host_cell]["children"][-1]]
                self.assertEqual(container["layout"]["axis"], axis)
                self.assertEqual(len(container["children"]), count)
                if axis == "inline":
                    self.assertEqual(container["overrides"]["mobile"]["layout"]["axis"], "block")
                for track in container["children"]:
                    child = nodes[nodes[track]["children"][0]]
                    self.assertEqual(child["type"], "container")
                    self.assertEqual(nodes[child["children"][0]]["type"], "cell")
        with self.assertRaisesRegex(r4.R4MutationError, "invalid_layout_preset"):
            self.run_command("composition.insert", region_id=region_id, parent_cell_id=host_cell,
                             element_type="container", preset="unregistered")
        self.assertEqual(self.region()[1], region)

    def test_preset_reduction_moves_content_to_last_surviving_cell(self):
        self.run_command("composition.create", placement="before_header")
        region_id, region = self.region()
        root = region["root"]
        self.run_command("composition.layout", region_id=region_id, container_id=root, count=3, axis="inline")
        _, region = self.region()
        first, surviving, removed = region["nodes"][root]["children"]
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=removed,
                         element_type="text", props={"text": "preserve"})
        _, region = self.region()
        element = region["nodes"][removed]["children"][0]
        self.run_command("composition.layout", region_id=region_id, container_id=root, count=2, axis="block")
        _, region = self.region()
        self.assertEqual(region["nodes"][root]["children"], [first, surviving])
        self.assertEqual(region["nodes"][surviving]["children"], [element])
        self.assertEqual(region["nodes"][element]["props"]["text"], "preserve")
        self.assertNotIn(removed, region["nodes"])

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

    def test_layer_lock_guards_descendants_and_keeps_history_atomic(self):
        self.run_command("composition.create", placement="before_header")
        region_id, region = self.region()
        root = region["root"]
        cell = region["nodes"][root]["children"][0]
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell,
                         element_type="text", props={"text": "خبر تازه"})
        _, region = self.region()
        leaf = region["nodes"][cell]["children"][0]
        self.run_command("composition.metadata", region_id=region_id, node_id=root, locked=True)
        _, original = self.region()
        revision = self.draft.edit_revision
        for command, fields in (
            ("composition.update", {"node_id": leaf, "name": "نام تازه"}),
            ("composition.insert", {"parent_cell_id": cell, "element_type": "text", "props": {"text": "x"}}),
            ("composition.remove_region", {"confirm_subtree": True}),
            ("composition.metadata", {"node_id": leaf, "locked": False}),
        ):
            with self.subTest(command=command), self.assertRaisesRegex(r4.R4MutationError, "locked_layer"):
                self.run_command(command, region_id=region_id, **fields)
        self.assertEqual(self.region()[1], original)
        self.assertEqual(self.draft.edit_revision, revision)
        self.run_command("composition.metadata", region_id=region_id, node_id=root, locked=False)
        self.run_command("composition.update", region_id=region_id, node_id=leaf, name="نام تازه")
        self.run_command("composition.metadata", region_id=region_id, node_id=leaf, hidden=True)
        leaf_data = self.region()[1]["nodes"][leaf]
        self.assertEqual(leaf_data["name"], "نام تازه")
        self.assertTrue(leaf_data["hidden"])
        self.assertEqual(leaf_data["props"]["text"], "خبر تازه")

    def test_create_at_header_is_one_edit_and_preserves_unplaced_designs(self):
        self.run_command("composition.create")
        experimental_id, experimental = self.region()
        previous_revision = self.draft.edit_revision
        self.run_command("composition.create", placement="before_header")
        self.draft.refresh_from_db()
        regions = self.draft.composition["regions"]
        self.assertEqual(regions[experimental_id], experimental)
        self.assertEqual(len(regions), 2)
        self.assertEqual(self.draft.edit_revision, previous_revision + 1)
        self.assertEqual([r["placement"] for r in regions.values()].count("before_header"), 1)
        with self.assertRaisesRegex(r4.R4MutationError, "duplicate_placement"):
            self.run_command("composition.create", placement="before_header")
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.composition["regions"], regions)
        self.assertEqual(self.draft.edit_revision, previous_revision + 1)

    def test_clear_shared_region_preserves_region_tracks_and_rejects_locked_content(self):
        placement = "shared_header"
        self.run_command("composition.clear_shared_region", placement=placement, confirm_subtree=True)
        region_id, region = self.region()
        root = region["root"]
        cell = region["nodes"][root]["children"][0]
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell,
                         element_type="text", props={"text": "Keep until confirmed"})
        _, populated = self.region()
        leaf = populated["nodes"][cell]["children"][0]
        self.run_command("composition.metadata", region_id=region_id, node_id=leaf, locked=True)
        with self.assertRaisesRegex(r4.R4MutationError, "locked_layer"):
            self.run_command("composition.clear_shared_region", placement=placement, confirm_subtree=True)
        self.run_command("composition.metadata", region_id=region_id, node_id=leaf, locked=False)
        with self.assertRaisesRegex(r4.R4MutationError, "confirmation_required"):
            self.run_command("composition.clear_shared_region", placement=placement)
        self.run_command("composition.clear_shared_region", placement=placement, confirm_subtree=True)
        resulting_id, empty = self.region()
        self.assertEqual(resulting_id, region_id)
        self.assertEqual(empty, region)

    def test_distinct_placements_and_structural_nodes_use_the_same_document(self):
        for placement in ("before_header", "shared_header", "home_start", "home_end", "shared_footer"):
            self.run_command("composition.create", placement=placement)
        self.draft.refresh_from_db()
        regions = self.draft.composition["regions"]
        region_id, region = next((key, item) for key, item in regions.items() if item["placement"] == "shared_header")
        cell = region["nodes"][region["root"]]["children"][0]
        with self.assertRaisesRegex(r4.R4MutationError, "duplicate_placement"):
            self.run_command("composition.place", region_id=region_id, placement="shared_footer")
        for kind in ("frame", "group", "section"):
            self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell, element_type=kind)
        self.draft.refresh_from_db()
        nodes = self.draft.composition["regions"][region_id]["nodes"]
        self.assertEqual([nodes[node]["structure"] for node in nodes[cell]["children"]], ["frame", "group", "section"])

    def test_free_drop_and_group_preserve_one_history_edit_and_member_ids(self):
        self.run_command("composition.create")
        region_id, region = self.region()
        root = region["root"]
        cell = region["nodes"][root]["children"][0]
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell, element_type="frame")
        _, region = self.region()
        frame = region["nodes"][cell]["children"][0]
        child_cell = region["nodes"][frame]["children"][0]
        self.assertEqual(region["nodes"][frame]["layout"]["axis"], "free")
        previous_revision = self.draft.edit_revision
        with self.assertRaisesRegex(r4.R4MutationError, "invalid_position"):
            self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell,
                             element_type="text", props={"text": "test"}, coordinates={"x_px": 44, "y_px": 25})
        self.assertEqual(self.region()[1], region)
        self.assertEqual(self.draft.edit_revision, previous_revision)
        for index in range(5):
            self.run_command("composition.insert", region_id=region_id, parent_cell_id=child_cell,
                             element_type="text", props={"text": str(index)},
                             coordinates={"x_px": index * 24, "y_px": 25})
        _, region = self.region()
        members = region["nodes"][child_cell]["children"]
        self.assertEqual(region["nodes"][members[1]]["style"], {"x_px": 24, "y_px": 25})
        self.run_command("composition.move", region_id=region_id, parent_cell_id=child_cell,
                         node_id=members[1], before_id=members[1], breakpoint="mobile",
                         coordinates={"x_px": 4, "y_px": 12})
        _, region = self.region()
        self.assertEqual(region["nodes"][child_cell]["children"], members)
        self.assertEqual(region["nodes"][members[1]]["overrides"]["mobile"]["style"], {"x_px": 4, "y_px": 12})
        revision = self.draft.edit_revision
        with self.assertRaisesRegex(r4.R4MutationError, "invalid_group_selection"):
            self.run_command("composition.group", region_id=region_id, parent_cell_id=child_cell,
                             node_ids=[frame, *members])
        self.assertEqual(self.region()[1], region)
        self.assertEqual(self.draft.edit_revision, revision)
        self.run_command("composition.group", region_id=region_id, parent_cell_id=child_cell, node_ids=members[::-1])
        _, region = self.region()
        self.assertEqual(self.draft.edit_revision, revision + 1)
        group_id = region["nodes"][child_cell]["children"][0]
        group = region["nodes"][group_id]
        self.assertEqual(group["layout"]["axis"], "flex_row")
        self.assertEqual(region["nodes"][group["children"][0]]["children"], members)
        self.run_command("composition.ungroup", region_id=region_id, node_id=group_id)
        self.assertEqual(self.region()[1]["nodes"][child_cell]["children"], members)

    def test_versioned_library_inserts_independent_subtrees(self):
        self.run_command("composition.create")
        region_id, region = self.region()
        root = region["root"]
        cell = region["nodes"][root]["children"][0]
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell,
                         element_type="text", props={"text": "نمونه"})
        for kind in ("component", "section"):
            self.run_command("composition.library_save", region_id=region_id, node_id=root,
                             kind=kind, name=kind)
        _, region = self.region()
        library = self.draft.composition["library"]
        self.assertEqual({item["kind"] for item in library.values()}, {"component", "section"})
        item_id, item = next(iter(library.items()))
        copied_nodes = set(item["nodes"])
        self.assertFalse(copied_nodes.intersection(region["nodes"]))
        self.run_command("composition.library_insert", region_id=region_id,
                         parent_cell_id=cell, item_id=item_id)
        _, inserted_region = self.region()
        inserted_ids = set(inserted_region["nodes"]) - region["nodes"].keys()
        self.assertFalse(copied_nodes.intersection(inserted_ids))
        self.assertEqual(len(inserted_ids), len(copied_nodes))
        self.assertEqual(self.draft.composition["library"], library)

    def test_product_binding_rejects_foreign_and_unlisted_products(self):
        from apps.catalog.models import Product, Vendor

        foreign = Store.objects.create(name="Foreign", slug="composition-foreign")
        owned = Product.objects.create(
            store=self.store, vendor=Vendor.objects.create(store=self.store, name="Own"),
            name="Own", slug="own", price=100, status=Product.Status.ACTIVE,
        )
        other = Product.objects.create(
            store=foreign, vendor=Vendor.objects.create(store=foreign, name="Other"),
            name="Other", slug="other", price=100, status=Product.Status.ACTIVE,
        )
        self.run_command("composition.create", placement="before_header")
        region_id, region = self.region()
        root = region["root"]
        cell = region["nodes"][root]["children"][0]
        self.run_command("composition.insert", region_id=region_id, parent_cell_id=cell,
                         element_type="product_title", props={}, product_id=owned.pk)
        _, initial = self.region()
        revision = self.draft.edit_revision
        node_id = initial["nodes"][cell]["children"][0]
        with self.assertRaisesRegex(r4.R4MutationError, "unknown_product"):
            self.run_command("composition.update", region_id=region_id, node_id=node_id, product_id=other.pk)
        owned.visibility = Product.Visibility.LINK_ONLY
        owned.save(update_fields=["visibility"])
        with self.assertRaisesRegex(r4.R4MutationError, "unknown_product"):
            self.run_command("composition.update", region_id=region_id, node_id=root, product_id=owned.pk)
        self.assertEqual(self.region()[1], initial)
        self.assertEqual(self.draft.edit_revision, revision)

    def test_direct_install_rolls_back_switch_if_publication_is_rejected(self):
        from apps.storefront_builder.layout_preset_registry import list_selectable_templates

        self.run_command("composition.create")
        draft = self.draft
        draft.refresh_from_db()
        initial = draft.composition
        revision = draft.edit_revision
        published_id = draft.layout.published_version_id
        preset = list_selectable_templates()[0]
        with self.assertRaisesRegex(r4.R4MutationError, "composition_unplaced"):
            r4.install_template(
                store=self.store, actor=self.actor, base_revision=revision, expected_draft_id=draft.pk,
                template_key=preset.key, template_version=preset.version,
            )
        draft.refresh_from_db()
        self.assertEqual(draft.edit_revision, revision)
        self.assertEqual(draft.composition, initial)
        self.assertEqual(draft.layout.published_version_id, published_id)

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


    def test_sizing_updates_undo_atomically_and_validate_bounds(self):
        self.run_command("composition.create")
        region_id, region = self.region()
        root = region["root"]
        style = {
            "width": {"mode": "fixed", "px": 320, "max_px": 400},
            "height": {"mode": "hug", "min_px": 20},
            "padding_px": 8, "radius_px": 10, "border_width_px": 1,
            "border_color": "#393574", "opacity_pct": 90, "shadow": "soft",
        }
        self.assertEqual(self.run_command("composition.update", region_id=region_id, node_id=root, style=style), 2)
        for width in (
            {"mode": "fixed", "px": True}, {"mode": "fill", "px": 100},
            {"mode": "hug", "min_px": 80, "max_px": 20}, {"mode": "fixed", "px": 4097},
        ):
            with self.assertRaises(r4.R4MutationError):
                self.run_command("composition.update", region_id=region_id, node_id=root, style={"width": width})
        self.assertEqual(self.region()[1]["nodes"][root]["style"], style)
        self.assertEqual(self.draft.edit_revision, 2)
        self.assertEqual(self.draft.edit_history_entries.count(), 2)
        r4.apply_history_command(store=self.store, actor=self.actor, base_revision=2, command="undo")
        self.assertNotIn("style", self.region()[1]["nodes"][root])

    def test_responsive_rows_size_to_content_until_proportions_are_chosen(self):
        from apps.storefront_builder.templatetags.sfb_composition import _styles

        self.run_command("composition.create")
        region_id, region = self.region()
        root = region["root"]
        self.run_command("composition.layout", region_id=region_id, container_id=root, axis="inline", count=2)
        self.run_command("composition.update", region_id=region_id, node_id=root, breakpoint="mobile", axis="block")
        node = self.region()[1]["nodes"][root]
        self.assertIn("--sfbc-rows-mobile:auto", _styles(node))
        left, right = node["children"]
        self.run_command(
            "composition.resize", region_id=region_id, container_id=root, breakpoint="mobile",
            leading_cell=left, trailing_cell=right, leading_weight=2000,
        )
        node = self.region()[1]["nodes"][root]
        self.assertIn("--sfbc-rows-mobile:minmax(0,2000fr)", _styles(node))
        self.run_command("composition.add_cell", region_id=region_id, container_id=root)
        node = self.region()[1]["nodes"][root]
        self.assertEqual(node["overrides"]["mobile"]["layout"]["row_sizing"], "proportional")
        self.assertIn("--sfbc-rows-mobile:minmax(0,", _styles(node))


    def test_update_style_none_clears_breakpoint_override_cleanly(self):
        self.run_command("composition.create")
        region_id, region = self.region()
        root = region["root"]
        self.run_command(
            "composition.update", region_id=region_id, node_id=root,
            breakpoint="mobile", style={"font_size_px": 14},
        )
        node = self.region()[1]["nodes"][root]
        self.assertEqual(node["overrides"]["mobile"]["style"]["font_size_px"], 14)
        self.run_command(
            "composition.update", region_id=region_id, node_id=root,
            breakpoint="mobile", style=None,
        )
        node = self.region()[1]["nodes"][root]
        self.assertNotIn("overrides", node)
