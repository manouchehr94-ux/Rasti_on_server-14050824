# Premium V3 residual icon review

Baseline reviewed independently in PR #37: `eb6284e94de400d4e236f25397196e396cdd5876`. This pass scanned tracked RastiSi application templates, Python presentation and data sources, JavaScript and CSS. Vendor bundles, migrations and test fixtures were excluded from the runtime inventory.

## Coverage and evidence

- [Residual source inventory](premium-icons-v3-residual.csv) records source path, line, disposition, equivalent when verified, and reason. Rows marked `verified baseline candidate` describe the source before its conversion. The inventory distinguishes central renderers, compatibility and stateful exceptions, and data/text sources. The resource-picker string fallback is a known remaining compatibility path.
- The pass converted 95 inline template SVG occurrences with uniquely matching original archive geometry, 218 known emoji prefixes and 167 additional text-node occurrences. The inventory also records legacy Design Studio consumers, field rendering, and preserved source contracts. Rows are occurrences and can share a key.
- Shared storefront header and mobile navigation coverage includes search, cart, account, grid, home and wishlist shortcuts. Merchant palette-controlled trust icons and footer guarantee paint stay in their existing renderers. RastiSi hanger marks and social logos retain their original geometry and color behavior.
- Public onboarding, articles, product and category fallbacks, merchant actions and modal close controls use central assets. Native option labels, mixed announcement copy, stored values and input placeholders remain text. Interactive rating stars keep their filled/empty semantics.
- Design Studio and Design Lab obtain both server and browser icon URLs from the same scoped namespace. Three-row and three-column composer glyphs retain their distinct geometry. The password toggle uses the approved open-eye asset when its Django template supplies it. The slashed-eye state and stand-alone fallback remain because an approved matching slashed-eye state was not verified.
- Image-backed SVG wrappers retain the original sizing, classes and transforms. The SVG asset draws in its own image document, isolating its paint from host selectors that style SVG paths. Chromium verified asset decoding, RTL, password keyboard activation, storefront rendering and the open Design Lab at 1440 px in light mode and 390 px in dark mode. Shared authentication markup stays deterministic.
- [Machine-readable integrity evidence](premium-icons-v3-integrity.json) verifies every tracked Premium V3 blob against bytes taken directly from the approved ZIP. Reproduce with `python tools/qa/verify_premium_icon_archive.py <archive> --ref <commit>`. All 335 hashes matched, with no extra file in the approved asset directory.

## Database findings

A fresh copy of the repository's synthetic SQLite seed produced 107 `IndustryTemplate` records and 228 `IndustryTemplateCategory` records. The registry resolved 106 and 227 respectively. In both models the only remaining value was one `⌨`. The approved archive offers RS-0043 for a musical keyboard, which is a different subject. The text glyph remains escaped. The archive omitted the values behind its two extraction references, so the synthetic evidence cannot establish whether other values exist in an external database. Production data was not accessed.

## Windows owner preview

Download [Start-RastiSiIconPreview.ps1](../../tools/qa/Start-RastiSiIconPreview.ps1). From PowerShell with Git and Python 3.12 available, run the script with the exact 40-character HEAD from [Draft PR #37](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/37).

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start-RastiSiIconPreview.ps1 -Commit <reviewed-HEAD>
```

The launcher clones into a new temporary folder, verifies that the supplied commit belongs to the Draft branch, prepares a fresh virtual environment and synthetic SQLite data, then binds the preview to loopback. Local URLs and a disposable sign-in appear in the terminal. Stop with Ctrl+C. If your browser cannot resolve a `.localhost` name, point the displayed preview host to `127.0.0.1` locally. The launcher uses synthetic data and binds to loopback. Its seed and Django startup steps were exercised on Linux. The PowerShell wrapper has not been executed on Windows.
