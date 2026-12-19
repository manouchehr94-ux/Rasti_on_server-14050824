# Mission 3 recovery and verification

The permanent rejected Iran Suit fixture retains its original SHA-256.
The recovered fixture preserves the nine root HTML files and all 14
original image files. The eight nested index aliases were removed.
The recovery script is `tools/recover_iran_suit.py`. It unwraps the redundant
contact layout container, uses a supported reset selector and radius,
and keeps the four home product cards in a native layout group. The
product listing uses the existing live catalog element. The recovered
source form remains in the contact markup. Contact form fields have no
equivalent native form behavior in this importer.

The recovered package runs through the actual preflight and import APIs,
Master publication, Gallery installation, catalog binding, Customer draft
rendering and the revision-bound edit, undo and redo APIs. A separate
tenant cannot access either preflight preview form. A non-Master caller
cannot download a Master diagnostic report. Package-hash mismatch is
rejected before the diagnostic stream is returned.

The existing opt-in Chromium comparison measures each authored route
at the same six viewport widths. It records captured original HTML and
native preview states, rather than treating the preview as the public
catalog, account or cart implementation. Composition may translate
typography, spacing and runtime widgets. Browser metrics and separate
commerce workflows provide the acceptance evidence for those behaviors.
Independent authoring and owner acceptance remain separate gates.

Run `test_mission2_storefront_acceptance` for the recovered native workflow.
Set `SFB_BROWSER_TESTS=1` and run
`test_universal_template_factory_complete_acceptance_browser` for live
Studio and responsive workflows. Set `SFB_E2E_SCREENSHOT_DIR` to retain
the PNG and JSON evidence.
