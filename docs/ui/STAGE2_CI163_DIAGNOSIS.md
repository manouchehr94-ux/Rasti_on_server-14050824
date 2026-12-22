# Stage 2 CI #163 diagnosis

The tenant job on PR #40 started its Django gate at 15:29:50.545 UTC and was canceled at 16:44:48.234 UTC, 74 min 57.689 s later. Dependencies installed and four Python worker processes were still present at cancellation. The workflow's 75-minute limit ended the job. The gate used `capture_output=True` and wrote `tenant-tier.log` only after Django exited, so the historical run contains no database-phase, per-test or teardown evidence. The exact test or phase occupying the original runner at cancellation is unknown. The previous #154 tenant job completed 10,191 tests in approximately 46 min 13 s from gate start to completion.

## Measured reproduction

Local reproduction used the #163 production wheel artifact, SQLite, four workers and the complete tenant tier at `5586f8b799c3ea4880b24d0996b0a15f94d523ad`. Database creation and four clones took **66.093 s**. Timing below is elapsed time inside individual test cases summed across workers, including method fixtures. It is not whole-job wall time.

| Stores test module | Completed cases in sample | Worker seconds | Slowest case (s) |
| --- | ---: | ---: | ---: |
| `test_apply_golden_reference_storefront_command` | 4 | 193.39 | 52.80 |
| `test_golden_demo_category_tree_editability` | 4 | 176.26 | 46.31 |
| `test_golden_demo_owner_login_readiness` | 4 | 171.64 | 49.07 |
| `test_refresh_rasti_mode_demo_visuals_command` | 3 | 150.32 | 53.85 |
| Other Stores cases | 397 | 64.49 | — |
| Total sample | 412 | 756.10 | — |

A separately sampled owner-readiness case was inside Pillow's WebP encoder, called by `product_image_service._encode → add_product_image → _seed_product_images`. The four worker traces advanced through repeated Golden Demo seeds. There is direct evidence of slow repeated media fixture creation, rather than a deadlock in that observed interval. The local sample does not establish how much each later app contributes to CI or exclude a separate hang later in the original job.

| Discovered origin | Tests |
| --- | ---: |
| Storefront Builder | 4,797 |
| Dashboard | 2,214 |
| Catalog | 1,021 |
| Stores | 738 |
| Content | 525 |
| Notifications | 472 |
| Cart | 192 |
| Customers | 147 |
| Engagement | 79 |
| Blog | 7 |
| Core tests reached through tenant discovery | 4 |
| Total | 10,196 |

## Correction and verification

The tenant step now writes live Django output and emits worker test start/end timestamps and database phase timings to a separate file. The tier labels, 5,000-test minimum, 75-minute timeout, four-worker configuration and failure policy are preserved. Canceled attempts can retain partial diagnostic artifacts.

The performance correction proposed after measuring the full distribution is to reuse only immutable prepared demo media for tests that exercise downstream behavior. Keep the end-to-end seed, image encoding, repeat-seed and storage-persistence test paths operating on real images. Keep every test ID and assert the unchanged inventory and gate policy. If the remaining critical path still exceeds the limit, use balanced shards on separate runners with a required whole-tier check that rejects missing or duplicate test IDs. Neither runtime improvement has been measured on the full tier yet.

## Visual evidence

CI #163 captured the corrected artboard caption and reference/browser images in all five presets. The 1024 px RTL frame shows the caption anchored at opposite edges of the respective artboards. The next revision corrects the RTL anchor and aligns zoom and closed-panel/cleared-selection state in the Chromium capture. Store fixture parity, full interaction coverage, and visual acceptance remain open. See [the mismatch ledger](STUDIO_V4_MISMATCH_LEDGER.md).

## Implemented fixture reuse

The downstream Golden Reference, category editor, owner login and curated
refresh test classes reuse immutable WebP encoding results within each worker.
The cache key includes the normalized pixel content, mode and dimensions.
The first encode for each key still uses the production encoder. Every call
continues to validate the image and write its own original, image, thumbnail
and database row. Direct seed and media pipeline suites are untouched, and
the named reseed/idempotence cases bypass the cache.

A local benchmark using 48 real normalized demo variants and three passes
produced byte-identical results. Encoding time dropped from 9.360 s to
3.527 s (62.3%). These are image-encoding timings, not full-tier CI timings.
