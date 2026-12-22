# RastiSi Mission 2 verification

The Instruction Builder POST accepts `instruction_language` (`fa` or `en`),
`store_locale` (`fa` or `en`) and `direction` (`rtl` or `ltr`). The legacy
`lang` field selects the instruction language. Legacy requests use `fa`
as the storefront locale. An omitted direction uses the storefront
locale's default. Explicit direction is preserved when the locale changes.
Applied storefront defaults are in the canonical brief. An implicit
instruction-language default is listed in the review without affecting the
canonical digest. Older canonical output can still be rendered using its
stored business locale. The API authorizes the scope from the Studio
endpoint. Invalid draft contracts include their diagnosis on preview and
return 422 on export.

Both Markdown files carry the same structured contract appendix. The active
instruction language and model adapter select the prose wrapper. The
appendix contains both sets of normative strings, one requirement registry,
the exact asset and page inventories, and one verdict.

ZIP preflight uses authored route aliases to detect duplicates under
`PAGE-002`. It reports every duplicate source file. Direct conversion and
Gallery publication also enforce uniqueness. The display cap applies to
nonblocking scan and compiler entries. Blocking errors are always shown
and included once in the returned total. The full taxonomy counts all
detected entries. `total_diagnostics_detected` equals
`total_diagnostics_returned + diagnostics_dropped_count`. A package without a
known blocker gets `UNVERIFIED` when analysis or the display is truncated.
A blocked package can retain separately detected budget and route errors.

The Importer downloads NDJSON by resubmitting the same file to its
Studio endpoint with `action=download_diagnostics` and
`analyzed_package_sha256`. The final summary row identifies the package,
the acceptance result and analysis completeness. Each diagnostic row
includes its code, source, requirement, severity and corrective detail.

## Local replay

Run the fixture matrix with a disposable database. Set
`SFB_MISSION2_EVIDENCE_DIR` to retain the generated contracts, instructions,
fixture ZIPs, analyses and native Customer documents.

```sh
python manage.py test apps.storefront_builder.tests.test_mission2_storefront_acceptance --noinput
SFB_BROWSER_TESTS=1 python manage.py test apps.storefront_builder.tests.test_universal_template_factory_complete_acceptance_browser --noinput
```

The browser matrix compares homepage rendering using the actual preflight
preview routes at 1440, 1200, 1024, 768, 390 and 360 pixels. Source assets
are original synthetic test illustrations. The fixtures exercise R4
import and editing. Independent generation from an exported instruction
requires a separate provider run. English authored content and LTR regions
are tested. Existing platform storefront and commercial shell translations
remain outside this compiler contract.
