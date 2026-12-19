# RastiSi Design Studio — V4 Visual Fidelity Acceptance Contract

**Status:** Owner-mandated, blocking acceptance requirement for Stage 2 and all subsequent Studio UI work.  
**Authoritative visual source:** [RastiSi-Universal-Design-Studio-Final-V4.html](RastiSi-Universal-Design-Studio-Final-V4.html)  
**Reference file SHA-256 (owner upload):** `df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`

## Owner decision

The supplied V4 HTML is the design specification, not inspiration, an example, or a loose direction. The real Django/R4 Studio must reproduce its visual design and interaction presentation. Do not substitute a newly invented interface, reinterpret the layout, simplify controls, or claim success because the result is merely similar.

**No developer or agent may declare Stage 2 visually complete, request visual acceptance, or close the visual-fidelity work while a reference mismatch remains.** Only the owner can accept the result. Passing CI, backend tests, or functional browser flows does not waive this requirement.

## Mandatory implementation rules

1. Read and execute the checked-in V4 prototype before changing Studio presentation. Inspect the complete HTML, CSS, SVG assets, DOM, JavaScript state, event handlers, and responsive rules. Do not rely on screenshots or summaries alone.
2. Reproduce the prototype's actual shell, environment switcher, top bars, rail, panels, canvas, artboard, layer tree, element library, selection HUD, contextual toolbar, resize handles, inspector/editor tabs, dialogs, preview, status bar, typography, spacing, borders, shadows, radii, colors, icons, and visible labels. Match the reference's placement, order, dimensions, and default/open/closed states.
3. Reproduce all three prototype environments and their navigation: **Master Studio**, **Template Gallery**, and **Customer Studio**. Do not silently drop a mode or replace it with an unrelated R4 screen.
4. Match the prototype's viewport-specific composition and responsive behavior. At minimum capture the same viewport and state for every reference comparison; also test the prototype's declared Desktop 1440, Laptop 1024, Tablet 768, Mobile 390, and Mobile 360 layouts wherever applicable.
5. Match interaction presentation as well as static appearance: hover, focus, selected, disabled, open menus, contextual actions, resize affordances, tabs, dialogs, previews, and state feedback. A control that looks right but is inert is not accepted; a working control with a different visual design is not accepted.
6. Use the existing R4 composition document, stable IDs, mutation API, validation, tenant isolation, history, responsive overrides, layout track weights, Draft/Published lifecycle, restore, and shared renderer as the functional backend. Adapt the V4 UI to these contracts. Do not replace or fork the R4 architecture merely to copy the prototype.
7. Do not invent substitute controls, new panels, alternate toolbars, arbitrary styling, different information architecture, or different workflow steps. If a prototype behavior cannot map safely to an existing backend contract, document the exact gap and propose the smallest compatible backend extension; do not silently redesign the UI.
8. Preserve security, accessibility, RTL/LTR support, keyboard behavior, and responsive operation. A visual match must not weaken authorization, tenant isolation, validation, or data integrity.

## Required verification loop — repeat until accepted

For every meaningful UI change:

1. Run the V4 HTML prototype and the real Django/R4 Studio at identical browser viewport dimensions, device scale factor, zoom, locale/direction, theme, data fixture, and UI state.
2. Capture paired screenshots for every relevant state. Include the complete Studio frame and focused crops for controls whose size or placement matters.
3. Generate an image-difference/overlay report. Align captures before comparison. Report pixel-difference metrics and identify every visible mismatch; do not hide mismatches by cropping, changing zoom, changing content, or comparing different states.
4. Maintain a mismatch ledger with: reference state, screenshot paths, exact difference, root cause, code change, regression coverage, and status. Every unresolved difference remains OPEN.
5. Add or update browser tests for the interaction and state. Run relevant Django tests and required CI without weakening or deleting existing checks.
6. Repeat the capture and comparison after each correction. Re-check previously accepted states for regressions.

## Acceptance gate

- [ ] The checked-in HTML is the exact source used for the comparison.
- [ ] Every prototype environment and relevant screen/state has a paired capture.
- [ ] All reference controls, labels, icons, dimensions, spacing, alignment, colors, typography, and interaction states have been checked.
- [ ] Every mismatch in the ledger is closed with evidence; no unexplained or knowingly accepted deviation remains.
- [ ] Responsive, RTL/LTR, accessibility, keyboard, and functional regression tests pass.
- [ ] CI passes for the exact reviewed HEAD.
- [ ] Owner has personally reviewed the real Django Studio against V4 and explicitly accepted it.

**Do not describe a result as “100% visually identical” based on developer judgement or a passing test count.** Provide the complete paired evidence and measured diff. If any mismatch remains, state plainly that visual acceptance is blocked and continue working. If exact pixel identity is affected by browser/font rasterization, disclose those measured differences separately; do not use that as permission to alter the design.

## Non-goals and protected boundaries

- This contract governs the Studio's visual design and interaction presentation; it does not authorize changes to unrelated storefronts or apps.
- Do not change production, deploy, merge PR #40, or modify protected services as part of visual comparison.
- Do not alter the V4 reference to make the implementation appear closer. Any proposed reference change requires explicit owner approval and a separately versioned reference.
- Preserve all current R4 functionality and data contracts while matching the V4 experience.

## Required reporting format

Every progress report must state:
- exact branch and HEAD SHA;
- exact V4 reference path and SHA-256;
- viewport/state coverage completed and missing;
- number of mismatches open/closed;
- measured screenshot-diff results and evidence package;
- tests and CI result for the exact HEAD;
- explicit statement: **Owner visual acceptance: NOT GRANTED** until the owner says otherwise.
