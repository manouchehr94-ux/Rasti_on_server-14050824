# Studio V4 mismatch ledger

**Owner visual acceptance: NOT GRANTED.**

Reference: `docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html`
SHA-256: `df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`
R4 starting point: `2c2abd2abef368a03d4ef8aedf272b111f21913c`, Draft PR #40.

This initial source audit groups mismatches by reference surface. Each group is OPEN until individual differences and regression tests have matched captures. The CI baseline opens the checked-in prototype and the Django editor in Chromium, captures five artboard widths and the prototype-only environment screens, and reports raw whole-frame pixel differences. Fixture content, zoom and default selection remain mismatched. Those baseline frames establish diagnostics and cannot close a group.

| ID | Reference surface and states to compare | Current difference and cause | R4 correction and verification target | Status |
| --- | --- | --- | --- | --- |
| 01 | Environment bar, three modes, branding, active tenant selector | R4 uses a Studio-only header with different branding, controls and navigation | Port reference shell and bind authorized routes and store switching. Test active state, keyboard and tenant access | OPEN |
| 02 | Master manager, statistics, search, filters, cards and actions | No matching Master manager entry and dashboard | Map to authorized versioned template operations. Capture filters, import, create, duplicate, archive, preview and empty states | OPEN |
| 03 | Master editor, metadata, versions, publish and gallery updates | R4 customer editor lacks the master document context | Use shared editor with separately authorized template versions and publish history | OPEN |
| 04 | Gallery cards, filters, preview, use, upgrade and return | Existing template picker uses different information architecture and UI | Bind gallery to published template records. Test semantic preview, install, upgrade and tenant isolation | OPEN |
| 05 | Customer banner and topbar, page, simple/pro, undo/redo and controls | Different group order, control labels and placement | Port reference structure and bind existing R4 commands. Compare default, dirty, undo, redo and disabled states | OPEN |
| 06 | Rail icons, order, hover, selection and panel toggles | R4 rail exposes separate legacy actions and different icons | Port reference rail routing and SVGs, retain reachable legacy features via matching modes | OPEN |
| 07 | Pages and shared regions | R4 page selector and structure drawer differ from the pages rail panel | Use existing R4 page and shared region identifiers in reference panel. Compare closed, expanded and switched states | OPEN |
| 08 | Layers, root groups, nested rows, rename, multi-selection, drop indicators | R4 merges legacy rows and composition rows with different controls | Project authoritative R4 tree into reference layer states and use mutation commands for edits | OPEN |
| 09 | Elements categories, 29 reference types, clicks and drag | Active R4 library exposes a smaller set and different cards | Port presentation and validate each insertion type via R4 mappings or typed extensions | OPEN |
| 10 | Components, sections, design system, store data and master metadata panels | R4 has partial equivalents under different screens and model contracts | Reuse existing presets, tokens and catalog services. Specify remaining reusable component/version data needs | OPEN |
| 11 | Artboard, canvas grid, caption, status and fit | R4 adds browser chrome and uses different canvas/status geometry | Compare same fixture, zoom and panel state. Preserve iframe/shared rendering | OPEN |
| 12 | Outline, tag, dimensions, contextual toolbar, movement and deletion | R4 draws overlays at different anchors and exposes a different control set | Port reference HUD positions and visuals. Bind target-specific commands and test availability and focus | OPEN |
| 13 | Three element resize handles, live drag, split menu, shared boundaries | R4 provides two independent handles plus shared boundaries with different positioning | Use reference handle geometry with R4 preview and atomic mutation lifecycle. Test cancellation, keyboard and responsive axes | OPEN |
| 14 | Inspector variants, tabs, inputs, groups, focus and close | R4 has three generic tabs and separate sizing groups | Reproduce prototype groups per type, binding only typed, validated persisted values | OPEN |
| 15 | Master/customer workflows and generic dialogs, errors and feedback | Different dialogs and transient state presentation | Inventory and capture open/close, success, failure and confirmation for each action | OPEN |
| 16 | Draft/Published overlay, device buttons, semantic links and exit | Current preview opens separately and uses different chrome | Bind V4 preview overlay to existing draft/published renderer and links | OPEN |
| 17 | Theme, RTL/LTR, fonts and responsive presets | Shell sizing/theme/state, breakpoint behavior and controls diverge | Compare both themes and directions with pinned fonts and all five width presets | OPEN |
| 18 | Storage, isolation lab, import/export/reset and quick header/footer clearing | Prototype local mutations and destructive demo shortcuts have no equivalent authority in R4 | Attach safe owner-authorized operations to R4 where supported. Document required capability/permission contracts before any production exposure | OPEN |
| 19 | Common fixture, complete capture grid and measured overlays | Prototype mock catalog and Django synthetic store differ | Build a test-only cross-engine fixture adapter using authoritative commands for R4. Close rows only with aligned state evidence | OPEN |

Initial ledger totals: 19 open groups, 0 closed. Matched acceptance coverage: 0. Baseline CI #162 passed the A01 and Chromium capture steps for `6963997ae767765704103ed359590565d04ba04a`. The current correction ports the artboard label from the reference and tests its text and width across all five presets. Group 11 stays OPEN pending matched screenshot comparison.

### CI #163 evidence update

- Group 11 stays OPEN. In the [#163 Chromium archive](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46914969678/artifacts/15623538957), compare `1024-v4.png`, `1024-r4.png`, and `1024-diff.png`. Both artboards were at 100% in a 1440 × 900 viewport, but the prototype's layer panel and selection were open and the store fixtures differed. The V4 artboard caption is right-aligned in RTL. R4 showed the caption on the left.
- The follow-up makes the caption RTL-aware, matches the device-width monospace stack and asserts the logical RTL anchor in Chromium. The visual capture aligns zoom and closed-panel/cleared-selection state. Identical store fixture and full state coverage remain OPEN.
- Totals remain 19 OPEN, 0 CLOSED. Owner visual acceptance: NOT GRANTED.

### Consolidated V4 workspace batch

| Groups | Work in this batch | Evidence still required |
| --- | --- | --- |
| 01–06 | Ported the V4 environment bar, brand SVG, Customer banner, tool grouping and rail SVGs. Gallery uses the existing real template preview and apply flow in a V4-styled environment. Master shows the available catalog count in a read-only V4 view. | Same-state captures and pixel diffs. Master factory operations, complete Gallery filters, theme/language and tenant switching remain open. |
| 07–10 | Added the default Layers panel, layer type badges, and the reference library and panel structures. Pages, sections, design-system and catalog controls reach existing R4 or dashboard routes. | Equivalent fixture captures, remaining reference element types, and the reusable component contract. |
| 11–13 | Preserved the device/zoom and iframe renderer paths, added the exact 12-column grid UI, and wired corner resize to a single R4 update of both dimensions. | A01 regression sequence and matched browser screenshots, including corner resize and reference HUD geometry. |
| 14–18 | Applied V4 inspector tab and section structure to the typed R4 form. Its save, validation, undo and preview contracts remain in R4. | Remaining per-element inspector variants, dialog/preview geometry, responsive and interaction-state comparisons. |
| 19 | A01 now records gallery, read-only Master, grid and corner-resize states. Existing baseline capture still measures full-frame differences. | Equivalent storefront data and layout, full paired capture and measured visual differences. |

19 OPEN, 0 CLOSED. **Owner visual acceptance: NOT GRANTED.**

### Verification checkpoint for `12367b910bd0078459294841afaf83be4fa52287`

- The [CI #163 Chromium archive](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46914969678/artifacts/15623538957) remains historical evidence. At the 1024 px artboard width, the pair reports 1,170,915 changed pixels out of 1,296,000. The store fixtures and selection states differ, so this measurement cannot establish candidate parity or close group 11 or 19.
- Chromium 151.0.7922.34 ran the unchanged reference and the real Django Studio. The capture harness records paired frames, 50/50 overlays and exact RGB differences for five artboard widths and the Master and Gallery surfaces. The Customer captures use the same 1440 × 900 viewport, Persian RTL, zoom and closed-panel and cleared-selection states. Storefront data differ. Master and Gallery catalogs and capabilities also differ. These captures diagnose differences pending a shared fixture and expanded interaction coverage.
- Groups 05, 06, 08 and 11 remain OPEN. The local correction positions the toolbar above the entire workspace, as in V4, and matches the reference banner's captured height. At the 1024 px artboard width, changed pixels fell from 950,981 to 935,332 out of 1,296,000 for the full frame and from 47,783 to 39,679 out of 63,360 in the fixed toolbar crop. The underlying mismatches in controls, typography, artboard and storefront content remain visible.
- The Stage 2 Master view exposes a read-only catalog summary. Master document creation, import, editing, versioning, and publication remain later-stage work. Gallery uses the existing preview and apply flow. Published-master upgrade and template-factory actions remain later-stage work.

19 OPEN, 0 CLOSED. **Owner visual acceptance: NOT GRANTED.**

### پیش‌نمایش مستقیم V4 در Django

مسیر محلی `/admin-portal/storefront-builder/r4/v4-visual-preview/` همان فایل مرجع را مستقیماً برمی‌گرداند. دسترسی با میزبان محلی، DEBUG و مجوز مدیریت چیدمان همان فروشگاه کنترل می‌شود. سیاست sandbox مرورگر سند را در مبدأ مجزا اجرا می‌کند و دسترسی به ذخیره‌سازی ماندگار، درخواست‌های شبکه، فرم‌ها و پنجره‌های جدید را می‌بندد.

این نقطهٔ بازبینی فقط ظاهر را نشان می‌دهد. هر سه محیط و تعامل‌های نمایشی بازیابی شده‌اند. تغییرات بوم، Undo/Redo، پیش‌نمایش، انتشار، بازیابی، جابه‌جایی فروشگاه و اقدامات قالب در این مسیر به R4 متصل نیستند. مسیر فعلی R4 برای طراحی واقعی در دسترس است. تطبیق داده‌های بوم و اتصال کنترل‌های Stage 2 به API موجود، در مرحلهٔ ادغام رابط باقی‌اند.

۱۹ گروه باز، صفر گروه بسته. **پذیرش بصری مالک صادر نشده است.**

آزمون Chromium نسخهٔ 151 در پنجرهٔ ۱۴۴۰×۹۰۰، پاسخ Django را بایت‌به‌بایت با فایل اصلی بررسی کرد. اختلاف پیکسلی در نمای اولیهٔ Customer، Master و Gallery برای این مسیر ایزوله صفر بود. آزمون دسترسی ناشناس، غیرفعال‌بودن مسیر با DEBUG خاموش و اجرای سند در مبدأ مجزا را هم بررسی کرد. وضعیت گروه‌های ادغام R4 همچنان باز است.
