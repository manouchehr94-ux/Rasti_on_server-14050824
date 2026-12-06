# Stage 2 V4 handover

This checkpoint transfers work in progress on [Draft PR #40](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/40), branch `codex/r4-composition-foundation`. The implementation checkpoint is `e591204847bc235d7bc52599c1db124e45a53e76`. The transfer removes hard-coded browser fixture credentials and uses Django test authentication. The sanitized implementation tree is `d01775ede680ed1d4e0ec49901d7effe9309df23`. GitHub connector transfer may assign a different commit SHA while retaining that exact tree. The handover commit follows the transferred implementation and changes documentation only. Final functional and visual acceptance remain open.

## Reference and architecture

- The authoritative reference is [RastiSi-Universal-Design-Studio-Final-V4.html](RastiSi-Universal-Design-Studio-Final-V4.html), SHA-256 `df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`. Apply the [visual acceptance rules](STUDIO_V4_VISUAL_ACCEPTANCE.md) and maintain the [mismatch ledger](STUDIO_V4_MISMATCH_LEDGER.md).
- The Django V4 workspace at `/admin-portal/storefront-builder/r4/v4/` connects the V4 shell to R4 mutations, rendering and revision checks. The Customer editor uses the active tenant draft. The local Master surface uses independent store-scoped documents, bounded history and immutable releases, with privileged authoring restricted to the configured local environment.
- R4 documents keep stable node UUIDs, typed properties, region placements and responsive overrides. Imported multi-page templates use the same schema with optional page paths and shared, override or hidden header/footer modes. Public rendering and commercial integrations remain on the existing R4 stack.

## Completed work and evidence

| Area | Implemented and exercised |
| --- | --- |
| Customer editor | Canvas/Layers selection, including the forced canvas-load race. Inline editing, layer names, locks, visibility, shortcut and mode bindings, sibling selection and grouping, nested frames, track presets, mobile sizing and revision-checked history. Exact parity varies by operation. |
| Libraries and commerce | Reusable component snapshots and custom sections with independent copies, instance product binding, nine independent product elements, variant selection, cart and wishlist through existing services. |
| Export | Customer JSON and static HTML and Master catalogue JSON and HTML downloads. HTML export strips executable content and forms. |
| Master | Create, duplicate, import, edit metadata and composition, preview, publish, archive, undo/redo and restore using R4. Original V4 imports support representable single- and multi-page documents. Browser evidence covers three pages, shared/custom/hidden headers, shared footer, secondary-page editing and persistence. R4 JSON imports remain supported. |
| Gallery | Search, filters on classified Master releases, authorized previews and exact-version install/personalization for portable releases. Isolation checks cover three stores and preserve the source version. |

The latest focused run passed 19 tests, comprising 16 composition backend tests and three browser cases covering Master import, Master lifecycle and three-store Gallery isolation. Full final CI was not run for the implementation checkpoint. Historical test coverage and the exact scope of each result are in the [parity matrix](V4_FUNCTIONAL_PARITY_MATRIX.md) and [capability map](STAGE2_R4_SECTION_CAPABILITIES.md).

## Unfinished work

The [complete source inventory](V4_FUNCTIONAL_SOURCE_INVENTORY.csv) lists every remaining missing, partial and unverified entry. At the checkpoint it has **758 rows**: **9 PASS**, **2 PARTIAL**, **33 MISSING**, **714 UNVERIFIED**. These are source-row counts. The behavior-level matrix separately records known mismatches, including Delete confirmation and limited multi-selection behavior.

- Complete original V4 import for additional element properties, layouts, bindings and design settings. Keep validation atomic and report unsupported fields at their source path. Existing registered templates still need a conversion path that preserves their commercial sections and settings.
- Implement multi-page Customer routing and rendering before enabling Gallery publication and installation of those Master documents. The guard prevents silently omitting pages. Keep exact-version installation, placement conflicts, tenant-scoped asset/product validation and transactional publication.
- Complete Master canvas/export/reference verification, Gallery classifications for registered presets, search and direct installation/personalization from the browser, and all outstanding Inspector, layout, media, keyboard, mouse, responsive and commerce behavior. Review visual differences in the mismatch ledger.
- Test functional families in batches. For each inventory row, map it to an observable assertion or the tested behavior it implements, split compound requirements and keep untested cases open. Finish the end-to-end fixture workflows and run full CI for the final candidate.

## Code and reproduction

- Schema and mutations: `apps/storefront_builder/composition_schema.py`, `apps/storefront_builder/services/composition_commands.py`, `apps/storefront_builder/services/r4_mutation_service.py`.
- Workspace and renderer: `apps/storefront_builder/r4_views.py`, `apps/storefront_builder/v4_workspace.py`, `apps/storefront_builder/static/storefront_builder/r4_v4_adapter.js`, `apps/storefront_builder/templatetags/sfb_composition.py`.
- Master and imports: `apps/storefront_builder/master_factory.py`, `apps/storefront_builder/services/v4_composition_import.py`, `apps/storefront_builder/templates/storefront_builder/composition/master_preview.html`. Migrations `0026_master_composition_templates`, `0027_master_document_history` and `0028_master_gallery_publication` are already committed.
- Test fixtures are constructed in `apps/storefront_builder/tests/test_engine_parity_browser.py` and `apps/storefront_builder/tests/test_composition_commands.py`. Use a disposable test database and an existing Chromium Headless Shell binary. Full Chrome was blocked by the cloud executor's Unix socket restriction. Keep browser testing off the owner's Windows machine.

```bash
export DJANGO_SETTINGS_MODULE=shop_core.settings_browser_tests SFB_BROWSER_TESTS=1
export SFB_BROWSER_PATH=/absolute/path/to/chrome-headless-shell
export TMPDIR="$(mktemp -d)"
suite=apps.storefront_builder.tests.test_engine_parity_browser.EngineGeometryParityBrowserTests
python manage.py test apps.storefront_builder.tests.test_composition_commands \
  "$suite.test_working_v4_master_imports_original_v4_document" \
  "$suite.test_working_v4_master_source_lifecycle" \
  "$suite.test_master_gallery_installs_independent_documents_for_three_stores" --noinput -v 2
```

## Continue in the next session

In a clean worktree, fetch only the PR head branch and verify that the parent of the handover commit has the expected implementation tree before editing.

```bash
git fetch origin refs/heads/codex/r4-composition-foundation
test "$(git rev-parse FETCH_HEAD^1^{tree})" = d01775ede680ed1d4e0ec49901d7effe9309df23 || exit 1
git switch --detach FETCH_HEAD
git rev-parse HEAD
sha256sum docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html
```

Read `AGENTS.md`, the parity matrix and the complete CSV. Reproduce the focused suite, then continue with the import, registered-template and Customer routing gaps above using the same R4 engine. Preserve existing designs and local preview data. For owner preview, reuse the existing PowerShell launcher and pre-existing Python environment, bind Django to `127.0.0.1:8000` with `--noreload`, and apply only pending migrations through the established local workflow. Keep PR #40 in Draft. Production and PR #36 are outside this handover.

## Customer multi-page continuation checkpoint

The follow-up on branch `codex/r4-composition-foundation` started at remote HEAD `3510fc1c077ece197e2a473c5c1c33d51f51a7e7`. The transferred tree matches the original implementation checkpoint apart from the sanitized browser fixtures. The V4 reference checksum remains the one above.

Public storefront requests use the host-resolved published document for installed page paths. Gallery validates that paths do not collide with existing storefront and administrative routes, and installation writes the page map and associated regions together. Customer Studio supports editing existing installed pages. For releases with an imported home page, the published homepage displays that composition. The pre-existing commercial home layout remains stored and editable. Installation rejects conflicting R4 home placements, existing page sets and duplicate placements.

The focused suite passed 21 tests. It includes `apps.storefront_builder.tests.test_composition_pages`, `apps.storefront_builder.tests.test_composition_commands`, and the three browser methods in the command above. The expanded import test uses the visible Master, Gallery and Customer controls, then follows a published page link. It verifies the Customer edit remains independent of the Master release. The other Gallery test covers three-store independence for a single-page release. Verification of the multi-page lifecycle across three stores remains open.

Continue at the current Draft PR #40 HEAD. Complete registered-template conversion and original V4 property import, page administration and region-mode controls, applied Design System, the remaining visual editor and commerce interactions, the normalized inventory and all eight acceptance scenarios. The [functional parity matrix](V4_FUNCTIONAL_PARITY_MATRIX.md) and [source inventory](V4_FUNCTIONAL_SOURCE_INVENTORY.csv) describe the verified coverage and the gaps. The tracked reference and previous implementation checkpoint remain in the branch history via the verified transfer tree.

## Current continuation on Draft PR #40

Fetch `refs/heads/codex/r4-composition-foundation` and start a clean worktree at the fetched HEAD. The tested track-edit checkpoint is GitHub commit `91d5da1797a04c0d48e5823d99ea938d53ed983d` with tree `a035f1e3eca9c2587c354a69bd514fbb30c581b9`. Its tree matches local commit `31eb96835a99f6a3b2e54877700638fd79f6a241`. Verify the reference checksum before editing.

The Inspector's commercial source picker clears its previous result as soon as the query or source mode changes. It aborts an in-flight lookup and invalidates late responses before a new lookup starts. The focused browser regression is `test_direct_v4_inspector_saves_an_ordered_product_source_without_page_reload` in the suite above.

Continue visual acceptance with ledger group 19. Create the same announcement and nested track fixture in the prototype and the actual R4 editor using their supported operations. Align browser fonts, RTL, zoom, selected node, panels, dialog state, and viewport before taking paired captures. Use this fixture for groups 11–14, then extend it to each remaining ledger group. All 19 groups remain open. Next, exercise the commercial source picker with automatic category, collection and brand rules and verify published rendering. Extend the existing registered media and dual-library tests to cover any missing field shapes. Preserve the separate valid and foreign testimonial media scenarios. Run the Master, Gallery and Customer browser workflows using the resulting fixture and record the precise cases that passed.

Check Actions for the pushed SHA. If the policy run reports `startup_failure`, inspect its jobs and check suite before changing any source. Seek independent owner approval only for the final stable SHA. Windows acceptance remains owner-run with the existing environment and `python manage.py runserver 127.0.0.1:8000 --noreload`.

## Package 1 shared Master fixture checkpoint

Fetch the current PR head in a clean worktree. On an isolated Chromium test environment, run:

```bash
DJANGO_DEBUG=1 DJANGO_SETTINGS_MODULE=shop_core.settings_browser_tests SFB_BROWSER_TESTS=1 \
SFB_SCREENSHOT_DIR=/tmp/v4-shared python manage.py test \
apps.storefront_builder.tests.test_engine_parity_browser.EngineGeometryParityBrowserTests.test_v4_shared_master_comparison_fixture --noinput
```

Set `SFB_BROWSER_PATH` when using a locally provided Chromium. The test uses the real Master import APIs and leaves the original HTML intact. Extend this fixture by publishing the imported Master template and installing it into Customer Studio through Gallery. Populate matching visible catalog fields for that fixture and capture the Gallery preview and Customer editor at the same width, zoom, open Layers state and selected announcement. Add the layout menu and Inspector states before marking Package 1 complete. The selected Master capture already exposes an inset difference in the R4 canvas and distinct selection and Layers controls for later packages.

The command above now exercises Master publication, Gallery preview and installation, and Customer selection. Re-run it with a fresh evidence directory. Start the next comparison at `shared-master-360-announcement-layout-*.png` and `shared-master-360-text-inspector-*.png`. Compare the split handle and selected container structure before changing position rules. Extend the shared test to capture Customer Inspector and layout states, align preview viewport controls, and compare more displayed catalog fields. The visual ledger remains open for all groups.

## Stage 2 execution checklist

- [ ] A. Shared comparison: 20 paired states now cover all three environments, including five editor widths, the catalog price and raster, and Draft and Published overlays. R4 FAQ repeater interaction passes separately because the reference has no corresponding native element.
- [ ] B. Resolve and verify all 19 visual mismatch groups.
- [ ] C. Verify the 29 element mappings and Canvas operations.
- [ ] D. Complete Inspector controls through persistence and rendering.
- [ ] E. Complete original V4 import and registered template conversion.
- [ ] F. Complete multi-page and shared-region workflows.
- [ ] G. Complete tenant-scoped commercial bindings.
- [ ] H. Complete portable and tenant-owned media workflows.
- [ ] I. Complete Master Studio lifecycle.
- [ ] J. Complete Gallery lifecycle and isolated installations.
- [ ] K. Complete the private Customer template library.
- [ ] L. Verify end-to-end editing and publication.
- [ ] M. Verify security and data preservation.
- [ ] N. Restore CI Policy Source execution. [Run 47552424615](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/47552424615) for `ff2ff1d1739d153eefcd66b2933b3ae575a003d1` has no jobs or check runs. Its run annotation states that actor `tassiatmanouchehr-cloud` cannot trigger the workflow. Retest the unchanged policy using a repository-authorized actor on the final candidate and verify exact-HEAD independent approval.
- [ ] O. Run final mandatory CI and inspect each job.
- [ ] P. Complete owner-run Windows acceptance after automated verification.

### Shared raster and policy execution

The embedded image is now verified in all three environments by `test_v4_shared_master_comparison_fixture`. Continue Package A with matching Customer device and draft preview states and the remaining catalog and repeater scenarios. The V4 reference has no native repeater element by that name. Verify registered repeater editing in R4 and identify an equivalent prototype state before using it as a pixel comparison.

The same policy workflow started normally after the fast-forward by the connected repository actor. [Run 47558601191](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/47558601191) on `423e0e1715cec9c84a49f0ac965c0c7cef08770e` checked out the base and fetched the PR merge ref. It reached the approval classifier and rejected the run with `exact-HEAD independent owner approval required`. This confirms the prior actor startup issue separately from the intentionally enforced review gate. No workflow changes are needed for that execution path.

The shared comparison now also covers the Customer 390 px canvas and the 1024 and 390 px Customer draft overlays. The recorded test uses Chromium 158, returns one passing result, and generates 15 image pairs. Continue from published snapshot comparison. The existing Django published-version button opens version management. Keep its restore and public storefront actions while exposing the supported authorized snapshot preview. The full catalog and repeater equivalence work remains open.

Customer Studio now opens the real published snapshot in the shared preview overlay from version management. Publication, overlay device widths and draft/published independence after restore passed in two Chromium cases. Eight Django preview tests passed on a fresh isolated database, including access, caching, read-only behavior, and exclusion of draft content. A reused browser database had lost the migration seed store during test teardown. Use fresh databases for the Django preview tests. The earlier mixed run also served mismatched Python and JS revisions during editing. Retest both parts using a stable checkout and separate test databases.

The updated shared evidence has 17 paired states. Continue Package A by adding equivalent bound catalog pricing and additional Customer device states. Verify the registered R4 repeater separately and record the precise comparison limit of the original V4 prototype. Master published versions and the remaining groups are still open. The Windows owner session and exact-HEAD independent review remain pending until the candidate is ready.

Package A now has equivalent source, catalog title and price, raster, RTL and Fit zoom. The 20 reproducible captures include both editor canvases at 1440, 1024, 768, 390 and 360 px, selection, Layers, Inspector, layout and Gallery, Customer draft and Customer published previews. The existing Chromium FAQ test passed with the shared comparison in the same suite. The registered R4 FAQ repeater has no equivalent source element in the 29-element reference catalog. Keep its browser evidence separate and leave the pixel equivalence open. Continue Package B at the live-boundary drag discrepancy in group 13. The existing adapter displays a percentage during pointer movement while the original also resizes the tracks before release.

Package B group 13 now updates the canvas during a captured track drag. The A01 browser test checks the live cell width and the unchanged saved track weight before release, then verifies saved weights through the existing mutation. Two Chromium scenarios passed. Continue group 13 by pairing a held boundary state on the original and Django canvases. Inspect the reference's boundary labels, placement and minimum drag limits before closing the group.

The paired held-boundary capture and percentage update passed in the shared Chromium test. A separate 27-test Django run passed for the private and public template libraries, registered Master templates, composition commands and both testimonial media ownership cases. Continue group 13 with alignment of boundary placement and minimum size rules. Group 11 also has a known storefront attribution difference. The public attribution is an existing merchant requirement under `test_page_shell.py`. Preserve it in public and read-only previews when correcting the editing canvas.

Group 11 now omits platform attribution from editable Customer canvases. The public and preview paths keep the shared credit. The shell contract and stable browser comparison both passed. The exact continuation work in group 13 remains boundary placement and minimum size. For group 11, compare shell background paint and caption geometry with the same store appearance before making another change.

Group 13 now uses the gutter midpoint and applies the prototype's minimum share during the pointer gesture. The shared comparison and A01 Chromium persistence scenario passed. Keep group 13 open for exact cross-axis overlap and nested proportional-row verification. Group 11 still needs a comparison of the painted artboard surface and caption geometry.

The working artboard now measures from the 700 px reference minimum and shrinks again after tall content is removed. Chromium exercises Fit, the twelve-column grid and a tall-content probe. The latest shared fixture aligns Customer background data through the saved appearance configuration. The Element Library browser test compares all 29 ordered identifiers and verifies each card is enabled and focusable. Continue with persisted insertions across all element mappings and the remaining group 11 and group 13 measurements.

Customer Studio now previews element resizing on the actual canvas. Focused Chromium verifies the width minimum and persistence before and after release. A separate Chromium scenario proves that all 29 reference types can be inserted and reopened in Customer Studio. Eight further Chromium scenarios passed for typed Inspector fields, Customer page and region operations, V4 import, Master lifecycle, Gallery installation in three stores, ordered product sources, product binding and track operations. The 58-test Django suite passed for drafts and previews, public shell, template libraries, composition and media ownership. Move next to height and cancellation interaction evidence, then the remaining per-element Inspector and matched rendering cases.

Chromium now covers nested proportional row drag and reopen, element height resize and cancellation, and private template save, independent edit, archive, restore and reapply. Five additional browser scenarios passed for keyboard preferences, Master raster and component import, registered commercial settings, the media picker and FAQ repeaters. Next compare the held nested boundary against the prototype and complete per-element Inspector and render coverage. Owner acceptance remains open across all 19 visual groups.

Explicit V4 row splits now import as proportional. The shared browser fixture verifies the midpoint and cross-axis overlap of a 120 px nested row split, captures matched held states at 60/40, and checks RTL caption anchors. Thirteen focused Django tests passed for import, navigation, design properties and library boundaries. Continue with uneven-track overlap, additional device and direction states, and the remaining Inspector and rendering rows. Final policy and owner acceptance remain open.

### Capability-based continuation

- Core editing and layout: reuse the 29-type insertion/reopen and held-row evidence. Chromium now verifies boundary handles are unavailable for a locked cell or ancestor and return after unlock. The composition suite passes, including atomic mixed-parent group rejection. Remaining work includes matched selection, Layers and layout visuals.
- Inspector and properties: reuse typed-field and media-picker passes. Continue per-element control, render and save coverage where the functional matrix is partial or unverified.
- Import and conversion: retain proportional-row, multi-page, raster and registered-commercial evidence. Close remaining conversion cases by recipe family.
- Master, Gallery and Customer: reuse lifecycle, three-store installation and private-library evidence. Address the documented restore and preview gaps.
- Media and commercial: preserve existing ownership validation and test the remaining binding combinations.
- Responsive and visual: reuse the shared fixture and its paired captures. All 19 groups remain open.

Core editing now refreshes only the canvas and workspace state after grouping and ungrouping. The existing Chromium layer scenario verifies persisted member order, selected group and the unchanged top-level browser document. Preserve atomic same-parent grouping and continue per-element Inspector and editing coverage.

### Inspector and inventory checkpoint from `0250ed6fad7c38afa6482e3bc50bf5648d32188d`

Customer Studio now exposes the optional Add to Cart text and icon accessibility label. Chromium selects every inserted V4 type after reopening and checks the Inspector, element-specific controls, and binding availability. The layer regression also checks selection of the first restored child after ungrouping. The inventory now separates product insertion from commercial rendering and workflow parity, records focused Gallery filter and Master export evidence, and explicitly excludes destructive and synthetic prototype actions. The next Inspector cases need element-specific input defaults, conditional controls, invalid values, renderer assertions, responsive overrides and revision history. Visual acceptance remains open across all 19 groups.

The expanded Chromium scenario saved independent bindings on all nine product nodes, checked every persisted product ID, and reopened the Studio to verify the catalogue product title and accessible icon name. Five distinct focused Chromium scenarios and 21 focused Django cases passed in this batch. The full CI suite and complete Inspector acceptance are pending.

The [29-type Inspector map](V4_ELEMENT_INSPECTOR_MAP.md) records type-specific controls and assertion depth. Freeform text now uses a multiline field, matching the reference control type. Chromium verified its default, multiline persistence and rendered text after reopen, and verified the Add to Cart label default, custom save and reopen, reset, undo and redo. Nine separate inventory rows record independent product ID persistence. The next cases are per-element invalid inputs, responsive overrides and published rendering.
