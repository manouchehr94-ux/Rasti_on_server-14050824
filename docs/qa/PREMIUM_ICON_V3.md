# Premium Soft Gradient V3 integration audit

Baseline `main` was `a0d6425abe72a3b67ea80f45a22b4f77dbcdc45e`. Draft PR #36 was open during preflight. Its changes to the shared product-card template overlap this branch at the file level and need review when either branch advances.

## Package verification

- Input `RastiSi-Premium-Soft-Gradient-Complete-V3.zip`, SHA-256 `5ddf340e0d9b5fd22371508a8ff750cc903b60faafd70608754762d3d3ab5613`.
- All 529 checksum entries passed, including the original extraction evidence. Only the 335 deliverable SVGs were imported. No extraction fragments or gallery HTML enter the static directory.
- The 457 JSON and CSV rows agree on ID, canonical ID, status, output, Unicode token and hash. Referenced SVG hashes, both wishlist hashes, alias targets and split outputs were verified independently. All 335 outputs are accounted for. The runtime registry also recognizes 138 original-ID aliases and 277 Unicode tokens. A trailing Unicode presentation selector matches the same approved token when the rest of the field is identical.
- The SVG test parses every file, checks the SVG namespace and element/attribute allowlists, excludes declarations and foreign references, and verifies that paint references resolve to IDs in the same file.

## Extraction gaps

Source locations below refer to the archive and were checked against the baseline. “Preserved” records an intentional continuation of existing behavior. The two nonstandard database references remain open because the archive omitted the values. A fresh local SQLite seed mapped 106 of 107 industry templates and 227 of 228 industry categories. The unmapped local token is ⌨ on both models. No approved SVG was identified for it.

| # | Extraction reference | Result |
| ---: | --- | --- |
| 1 | `DB:catalog_industrytemplate.icon` | Open for unrecognized database values. Known exact emoji resolve in industry cards and platform admin. Unknown values render as escaped text. No live database sampled. |
| 2 | `DB:catalog_industrytemplatecategory.icon` | Open for unrecognized database values. Known exact emoji resolve in industry category trees. Unknown values render as escaped text. No live database sampled. |
| 3 | `apps/dashboard/services/charts.py:58` | Preserved. Trend chart uses variable dimensions and plot geometry. |
| 4 | `apps/dashboard/services/charts.py:87` | Preserved. Donut chart calculates segments from data. |
| 5 | `apps/dashboard/templates/dashboard/partials/product_category_tree_node.html:8` | RS-0304, a physical right chevron. The existing 90° expanded-state rotation stays on its wrapper. |
| 6 | `apps/portal/static/portal/js/public-v2.js:6` | i-sun → RS-0254, i-moon → RS-0353. Django supplies static URLs to the theme button. JavaScript updates an image node. |
| 7 | `apps/portal/templates/portal/platform_admin/_icons.html:1` | Resolved. Removed obsolete platform sprite after routing its consumers through the platform-admin key namespace. |
| 8 | `apps/portal/templates/portal/platform_admin/_sidebar.html:12` | Runtime item keys from platform_admin_nav.py, through the platform-admin namespace below. |
| 9 | `apps/portal/templates/portal/platform_admin/_sidebar.html:16` | Runtime group keys from platform_admin_nav.py and chevron → RS-0311. Existing details rotation stays on pa-chev. |
| 10 | `apps/portal/templates/portal/platform_admin/_sidebar.html:6` | i-x → RS-0286 |
| 11 | `apps/portal/templates/portal/platform_admin/audit_log.html:41` | i-shield → RS-0189 |
| 12 | `apps/portal/templates/portal/platform_admin/base.html:30` | i-menu → RS-0261 |
| 13 | `apps/portal/templates/portal/platform_admin/base.html:42` | i-logout → RS-0348 |
| 14 | `apps/portal/templates/portal/platform_admin/coupons.html:47` | i-list → RS-0347 |
| 15 | `apps/portal/templates/portal/platform_admin/coupons.html:7` | i-plus → RS-0295 |
| 16 | `apps/portal/templates/portal/platform_admin/domains.html:51` | i-globe → RS-0003 |
| 17 | `apps/portal/templates/portal/platform_admin/features.html:7` | i-plus → RS-0295 |
| 18 | `apps/portal/templates/portal/platform_admin/home.html:21` | i-store → RS-0057 |
| 19 | `apps/portal/templates/portal/platform_admin/home.html:22` | i-message → RS-0095 |
| 20 | `apps/portal/templates/portal/platform_admin/home.html:23` | i-tag → RS-0060 |
| 21 | `apps/portal/templates/portal/platform_admin/home.html:24` | i-card → RS-0097 |
| 22 | `apps/portal/templates/portal/platform_admin/home.html:25` | i-shield → RS-0189 |
| 23 | `apps/portal/templates/portal/platform_admin/home.html:44` | i-list → RS-0347 |
| 24 | `apps/portal/templates/portal/platform_admin/industries.html:65` | i-layers → RS-0346 |
| 25 | `apps/portal/templates/portal/platform_admin/industry_detail.html:7` | i-layers → RS-0346 |
| 26 | `apps/portal/templates/portal/platform_admin/manual_claims.html:28` | i-card → RS-0097 |
| 27 | `apps/portal/templates/portal/platform_admin/payment_transactions.html:45` | i-card → RS-0097 |
| 28 | `apps/portal/templates/portal/platform_admin/payments.html:47` | i-card → RS-0097 |
| 29 | `apps/portal/templates/portal/platform_admin/plans.html:57` | i-tag → RS-0060 |
| 30 | `apps/portal/templates/portal/platform_admin/plans.html:6` | i-plus → RS-0295 |
| 31 | `apps/portal/templates/portal/platform_admin/sms_credits.html:45` | i-message → RS-0095 |
| 32 | `apps/portal/templates/portal/platform_admin/sms_logs.html:41` | i-list → RS-0347 |
| 33 | `apps/portal/templates/portal/platform_admin/sms_packages.html:28` | i-list → RS-0347 |
| 34 | `apps/portal/templates/portal/platform_admin/sms_packages.html:6` | i-plus → RS-0295 |
| 35 | `apps/portal/templates/portal/platform_admin/sms_purchases.html:43` | i-message → RS-0095 |
| 36 | `apps/portal/templates/portal/platform_admin/store_detail.html:9` | i-store → RS-0057 |
| 37 | `apps/portal/templates/portal/platform_admin/stores.html:75` | i-store → RS-0057 |
| 38 | `apps/portal/templates/portal/platform_admin/subscriptions.html:53` | i-file → RS-0339 |
| 39 | `apps/portal/templates/portal/platform_admin/trial_settings.html:80` | i-clock → RS-0337 |
| 40 | `apps/portal/templates/portal/platform_admin/user_detail.html:7` | i-users → RS-0078 |
| 41 | `apps/portal/templates/portal/platform_admin/users.html:34` | i-users → RS-0078 |
| 42 | `apps/portal/templates/portal/public_v2/_plans.html:14` | i-check → RS-0284 |
| 43 | `apps/portal/templates/portal/public_v2/_sprite.html:1` | Resolved. Converted platform-owned public symbols to the central registry. The sprite retains two social marks. |
| 44 | `apps/portal/templates/portal/public_v2/base.html:40` | i-auto → RS-0330 |
| 45 | `apps/portal/templates/portal/public_v2/base.html:47` | i-menu → RS-0351 |
| 46 | `apps/portal/templates/portal/public_v2/base.html:84` | Preserved. Instagram outline brand mark (RS-0345). |
| 47 | `apps/portal/templates/portal/public_v2/base.html:85` | Preserved. Telegram outline brand mark (RS-0364). |
| 48 | `apps/portal/templates/portal/public_v2/base.html:86` | i-mail → RS-0120 |
| 49 | `apps/portal/templates/portal/public_v2/design.html:12` | i-search → RS-0131 |
| 50 | `apps/portal/templates/portal/public_v2/help.html:10` | i-search → RS-0131 |
| 51 | `apps/portal/templates/portal/public_v2/home.html:27` | i-check → RS-0284 |
| 52 | `apps/portal/templates/portal/public_v2/home.html:28` | i-check → RS-0284 |
| 53 | `apps/portal/templates/portal/public_v2/home.html:29` | i-check → RS-0284 |
| 54 | `apps/portal/templates/portal/public_v2/home.html:42` | i-cart → RS-0185 |
| 55 | `apps/portal/templates/portal/public_v2/home.html:79` | First, second and third/default tiles → RS-0317, RS-0060 and RS-0324 respectively, matching the three original sprite symbols. |
| 56 | `apps/portal/templates/portal/public_v2/supported_industries.html:16` | i-search → RS-0131 |
| 57 | `apps/storefront_builder/icon_registry.py:46` | Preserved. Campaign icon renderer uses merchant-defined currentColor on the original 64×64 geometry. |
| 58 | `apps/storefront_builder/services/template_preview_service.py:372` | Preserved. Dynamic schematic of a storefront preview. |
| 59 | `apps/storefront_builder/services/template_preview_service.py:387` | Preserved. Neutral schematic fallback for the storefront preview. |
| 60 | `apps/storefront_builder/templatetags/storefront_builder_extras.py:171` | Preserved. Section metadata renderer uses an existing currentColor key contract and neutral fallback. |

## RS-0411 merchant sidebar

Verified all ten branches against the actual SVG paths and rectangles in `apps/dashboard/templates/dashboard/partials/_admin_sidebar_nav.html` and the registered sections in `apps/dashboard/navigation.py`.

| Section | Existing icon key | Original geometry | Canonical ID |
| --- | --- | --- | --- |
| dashboard | grid | Four staggered rectangles | RS-0322 |
| orders | bag | Shopping bag with handle | RS-0182 |
| products | box | Faceted parcel with seam | RS-0119 |
| finance | receipt | Folded document with receipt lines | RS-0339 |
| customers | users | Two person silhouettes | RS-0078 |
| marketing | target | Three concentric circles | RS-0039 |
| store | palette | Pane layout with header and column | RS-0317 |
| reports | chart | Axes and rising line | RS-0104 |
| studio | studio | Three four-point sparkles | RS-0289 |
| settings | gear | Cog and centre circle | RS-0267 |

## Platform and public legacy keys

These namespaces keep identical key names on different surfaces independent. The full approved ID and Unicode lookup is in the [runtime registry](../../apps/core/premium_icon_registry.json).

| Namespace | Source key | Canonical ID |
| --- | --- | --- |
| platform-admin | `alert` | `RS-0269` |
| platform-admin | `bell` | `RS-0331` |
| platform-admin | `card` | `RS-0097` |
| platform-admin | `check` | `RS-0284` |
| platform-admin | `chevron` | `RS-0311` |
| platform-admin | `clock` | `RS-0337` |
| platform-admin | `dot` | `RS-0338` |
| platform-admin | `file` | `RS-0339` |
| platform-admin | `globe` | `RS-0003` |
| platform-admin | `grid` | `RS-0322` |
| platform-admin | `home` | `RS-0054` |
| platform-admin | `image` | `RS-0159` |
| platform-admin | `info` | `RS-0241` |
| platform-admin | `layers` | `RS-0346` |
| platform-admin | `list` | `RS-0347` |
| platform-admin | `logout` | `RS-0348` |
| platform-admin | `menu` | `RS-0261` |
| platform-admin | `message` | `RS-0095` |
| platform-admin | `plus` | `RS-0295` |
| platform-admin | `puzzle` | `RS-0215` |
| platform-admin | `repeat` | `RS-0128` |
| platform-admin | `search` | `RS-0131` |
| platform-admin | `settings` | `RS-0267` |
| platform-admin | `shield` | `RS-0189` |
| platform-admin | `store` | `RS-0057` |
| platform-admin | `tag` | `RS-0060` |
| platform-admin | `type` | `RS-0365` |
| platform-admin | `users` | `RS-0078` |
| platform-admin | `x` | `RS-0286` |
| public | `g-engine` | `RS-0317` |
| public | `g-price` | `RS-0060` |
| public | `g-support` | `RS-0324` |
| public | `i-auto` | `RS-0330` |
| public | `i-cart` | `RS-0185` |
| public | `i-check` | `RS-0284` |
| public | `i-insta` | `RS-0345` |
| public | `i-mail` | `RS-0120` |
| public | `i-menu` | `RS-0351` |
| public | `i-moon` | `RS-0353` |
| public | `i-search` | `RS-0131` |
| public | `i-sun` | `RS-0254` |
| public | `i-tg` | `RS-0364` |
| public | `i-x` | `RS-0286` |

## Other source surfaces

| Surface | Integrated or preserved rendering |
| --- | --- |
| Merchant categories and shipping | Category, preview-tree and shipping icons resolve in display-only fields. Native option labels remain text. Unknown values remain escaped. |
| Storefront cards, categories and journal | Exact fallback tokens resolve in product cards, shared category media and journal covers. Product and uploaded category and article images retain priority. Presentation-specific category tiles and fallback illustrations retain their styling. |
| Cart, checkout and payment result | RS-0427 → RS-0164 for cart removal, RS-0304 for the existing physical right checkout arrow, RS-0444 → RS-0284 for success, RS-0443 → RS-0286 for failure. The checkout/cart image fallbacks resolve exact field values. Checkout HTTPS lock and storefront marks retain existing artwork. |
| Wishlist | RS-0445 selects outline/filled using current product membership. Existing HTMX endpoint, classes, labels and counters stay in place. |
| Notifications | Header bell RS-0405 → RS-0331. Badges, polling and keyboard/dialog behavior keep their existing contracts. |
| Authentication | Audited public login markup and password toggle. The existing show/hide pair, checklist mask and currentColor contrast remain in place. The public theme icon still comes from the central registry. |
| Studio and Design Lab | The dynamic RS-0446 JS wrapper and RS-0447 Python wrapper are retained. Section picker, configurable campaign icons and dynamic storefront thumbnails keep their existing behavior. |
| Desktop/mobile navigation | Platform and merchant sidebars and public mobile toggle use approved icons. Storefront header and mobile dock retain existing currentColor, variant geometry and active-state styling. |
| Brands and legal text | Existing public social marks, RastiSi wordmarks and legal copyright stay in their established slots. RS-0370 stays preserved pending reliable identification of the original branch. |

## Runtime and rollback

Django resolves only keys in the registry. Unknown standalone keys fall back to a local folder icon. Unknown values in dedicated icon fields retain escaped text. No database icon data becomes SVG markup. The source cache is bounded to the 335 files and reads each SVG once per process on demand. Inline gradients get per-render IDs, including across separately rendered HTMX responses. Inline SVG adds HTML bytes in repeated icon lists. Public header and footer gradients, along with browser theme-state icons, use same-origin static URLs and browser caching. Keeping the shared gradients in image documents preserves byte-for-byte equality across authentication failure pages. The automatic contrast glyph remains inline with currentColor.

The branch contains no migrations, data rewrites, CI policy changes or deployment changes. Roll back before merge by closing the draft. If later merged and released, use a verified revert of the integration and the standard RastiSi release workflow. No schema rollback is needed.

## Local verification

- Django system check and static collection passed. All 335 collected SVGs matched the source assets byte for byte.
- The first targeted run passed 129 tests, covering platform admin, merchant dashboard, wishlist and cross-store access, storefront campaign contracts and the SVG registry.
- The second targeted run passed 165 tests, covering public pages, uploaded product images, checkout, shipping, mobile storefront navigation, Design Lab and the expanded registry tests. The two runs overlap.
- The dedicated public theme regression passed. Chromium decoded the local sun SVG after keyboard activation in dark mode.
- The first GitHub run caught the original inline public-shell gradients in authentication response equality and legal-page HTML checks. Moving those shared gradients to local image documents retains the existing security and legal tests.
- GitHub CI applies its existing full workflow to the draft. The PR check suite is the source of truth for CI and PostgreSQL/Redis results.

## Browser evidence

Chromium captured 14 paired views at 1440 × 900 and 390 × 844 using separate freshly seeded SQLite databases for the baseline and branch. The images include public light/dark, sign-in, industries, platform and merchant navigation, shipping, storefront, Studio, the open Design Lab, cart, checkout, a seeded payment result and journal. Sampled pages kept RTL and had no duplicate gradient IDs. The mobile captures cover desktop and mobile menu variants through separate viewport runs.

- [Desktop before and after](premium-icons-v3-desktop.webp)
- [Mobile before and after](premium-icons-v3-mobile.webp)

## Local owner preview

Use Python 3.12 in a fresh checkout without a production environment file. SQLite, media and static outputs stay in the new checkout. These commands seed synthetic records only. Enter a new local username and password at the superuser prompt.

```powershell
git clone --branch codex/rastisi-premium-icons-v3 --single-branch https://github.com/manouchehr94-ux/Rasti_on_server-14050824.git rastisi-icon-preview
Set-Location rastisi-icon-preview
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
$env:DJANGO_DEBUG = "True"
.\.venv\Scripts\python.exe manage.py migrate --noinput
.\.venv\Scripts\python.exe manage.py ensure_industry_registry --apply
.\.venv\Scripts\python.exe manage.py seed_shop
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8765
```

Public preview: [home](http://rastisi.localhost:8765/) and [supported industries](http://rastisi.localhost:8765/supported-industries/). Platform owner preview: [platform admin](http://platformadmins.rastisi.localhost:8765/). Log in with the newly created local superuser. If the browser does not resolve the local names, point them to 127.0.0.1 in the local hosts file. Stop with Ctrl+C.

To enable the merchant and storefront hosts with the same synthetic store, run this in the new checkout after creating the local superuser. Replace `LOCAL_USERNAME` with that username. Use `python manage.py shell` inside the virtual environment.

```python
from django.contrib.auth import get_user_model
from django.utils import timezone
from apps.stores.models import Store, StoreDomain, StoreMembership

store = Store.objects.get(slug="akhlaghi")
store.admin_subdomain = "icon-merchant"
store.save(update_fields=["admin_subdomain"])
StoreDomain.objects.update_or_create(
    hostname="icon-shop.rastisi.localhost",
    defaults={"store": store, "verification_status": "verified", "verified_at": timezone.now()},
)
owner = get_user_model().objects.get(username="LOCAL_USERNAME")
StoreMembership.objects.get_or_create(
    store=store, user=owner,
    defaults={"role": StoreMembership.Role.OWNER,
              "status": StoreMembership.MembershipStatus.ACTIVE, "accepted_at": timezone.now()},
)
```

Open [the merchant sign-in](http://icon-merchant.rastisi.localhost:8765/admin-portal/) and [the sample storefront](http://icon-shop.rastisi.localhost:8765/).
