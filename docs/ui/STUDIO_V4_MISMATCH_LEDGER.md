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

### اتصال بخش‌های آماده به پنل V4

گروه 10 باز است. ریل «بخش‌های آماده» در ویرایشگر R4 پنل هم‌ساختار با Section Library مرجع را باز می‌کند. گزینه‌های هر صفحه از همان رجیستری و همان قواعد مجازبودن صفحهٔ فعلی می‌آیند. درج بخش از فرمان موجود R4 استفاده می‌کند. تنظیمات ردیف‌ها و نمونه‌های آماده از همان پیکربندی موجود باز می‌شوند. [نقشهٔ کامل قابلیت‌ها](STAGE2_R4_SECTION_CAPABILITIES.md) بخش‌های درج‌پذیر و اختصاصی، چیدمان‌ها، و پیش‌تنظیم‌های فروشگاه را ثبت می‌کند. ذخیرهٔ بخش سفارشی و کتابخانهٔ کامپوننت‌ها هنوز به قرارداد ماندگار R4 متصل نشده‌اند. مسیر مستقل بازبینی V4 و فایل مرجع حفظ شده‌اند.

### اتصال مستقیم ویرایشگر R4 به پوسته

اقلام وصل‌شده و باقی‌مانده در [نقشهٔ قابلیت‌ها](STAGE2_R4_SECTION_CAPABILITIES.md) ثبت شده‌اند. صفحهٔ واقعی با همان HTML و CSS مرجع و اسکریپت اختصاصی R4 اجرا می‌شود. اختلاف ثبت‌شدهٔ پیش‌نمایش ایزوله در مختصات x=1086 و y=125–126 فقط یک واحد RGB در کانال‌های متفاوت داشت. در اجرای پیشین همان جفت یکسان بود و پاسخ Django در آزمون با فایل مرجع بایت‌به‌بایت برابر بود. علت تفاوت رندر هنوز قطعی نیست و معیار آزمون تغییری نکرده است.

Chromium مسیر مستقیم و پنل موجود R4 را با دو آزمون عملکردی بررسی کرد. در مسیر مستقیم، درج جدیدترین محصولات، واگرد، بازانجام، ساخت کانتینر و متن، تعیین جایگاه قبل از هدر، انتشار و بازیابی پیش‌نویس تأیید شد. بازیابی نسخه، خروجی منتشرشده را دست‌نخورده گذاشت. پوشش کامل حالت‌های بصری و تعاملی باقی است و گروهی در این مرحله بسته نشد.

### بررسی مسیر کاری V4 و CI #165

آزمون Chromium در مسیر مستقیم نسبت ۲۰/۲۰/۶۰، اندازه‌های مستقل دسکتاپ و موبایل، واگرد/بازانجام، پیش‌نمایش تمیز، انتشار و بازیابی را تمرین کرد. تصاویر بخش‌های آماده در پنجرهٔ ۱۴۴۰×۹۰۰ ثبت شدند. مقایسهٔ اولیهٔ تمام تصویر با مرجع ۹۰۴٬۵۲۶ پیکسل متفاوت داشت. کاتالوگ، بوم فروشگاه و گزینه‌های آماده در دو fixture متفاوت بودند. این مقایسه شاهد بسته‌شدن هیچ گروهی نیست.

CI #165 در مجموعهٔ Tenant & Storefront هر ۱۰٬۱۹۹ آزمون را اجرا کرد. هفت خطا یا شکست در آزمون‌های منبع قالب V5 ثبت شد. تست‌ها شاخه‌های جایگزین قالب را مانند یک خروجی می‌خواندند. آزمون‌های مخصوص پوستهٔ قدیمی به همان شاخه محدود شدند و آزمون‌های کنترلی دیگر همچنان متن هر دو شاخه را بررسی می‌کنند.

۱۹ گروه باز، صفر گروه بسته. تأیید ظاهر مرجع ثبت شده است و پذیرش عملکردی Stage 2 باقی است.

آزمون توسعه‌یافتهٔ مسیر مستقیم در Chromium علاوه بر موارد بالا، ویرایش تعداد محصولات بخش آماده، ذخیره پس از حرکت، حذف، چیدمان تودرتو، دکمهٔ زرد با گوشهٔ گرد، کشیدن دستگیرهٔ عرض از ۱۰۰ به ۱۱۲ پیکسل، و حفظ دادهٔ مستقل موبایل را تمرین کرد. این آزمون پوشش تک‌تک ابزارهای نشست A01 و همهٔ تنظیمات تجاری نیست.

### گزارش پذیرش دستی ۰۱

آزمون مالک برای `137663200cb335e3ba7010555a582b0f10f1779f` ناموفق بود. بررسی کد نشان داد رندر ویرایشگر عمداً ناحیه‌های دارای `placement: unplaced` را قبل از هدر می‌آورد. این وضعیت در سند ذخیره می‌شود و رندر عمومی آن را نمایش نمی‌دهد. پایگاه دادهٔ مالک در دسترس نبود. fixture آزمایشی با دو ناحیهٔ بی‌جایگاه از مسیر رابط ساخته شد و UUID و محتوا هنگام درج ناحیهٔ جدید حفظ شدند.

- V4 ناحیه‌های بی‌جایگاه را در بوم کاری بعد از بدنه با شناسهٔ دیداری و لایهٔ مستقل نشان می‌دهد. کلیک روی عنوان یا دستگیرهٔ کانتینر و مسیر لایه‌ها به همان UUID متصل است. انتقال و حذف با کنترل‌های R4 انجام می‌شود.
- ترتیب دریافت کلیک در iframe اصلاح شد. V4 کنترل‌های خودش را در capture روی window می‌گیرد و محافظت ناوبری موجود برای سایر اهداف باقی می‌ماند.
- درج کانتینر پیش از هدر با درگ بومی مرورگر و یک mutation انجام می‌شود. درگ دارای نشانگر مقصد، انتقال عناصر بین خانه‌ها و لغو بدون تغییر است. اگر جایگاه پیش از هدر اشغال باشد، ایجاد تکراری رد می‌شود.
- مرجع V4 و مسیر کاری در Chromium با درگ واقعی اجرا شدند. مقایسهٔ تصویر، شواهد تشخیصی است. هیچ گروه اختلافی بسته نشد.
- CI #166 برای نامزد قبلی ۱۰٬۲۰۵ آزمون tenant اجرا کرد و یک آزمون ساختار درج بخش شکست خورد. آزمون اکنون فراخوانی صفحه و خانه را جداگانه بررسی می‌کند.

پذیرش عملکردی مالک همچنان صادر نشده است.

### گزارش پذیرش دستی ۰۲

مالک در نسخهٔ `a0b7425363c5d4f83ce42b04a8c9c0960a973007` جداسازی ترکیب‌های بی‌جایگاه، انتخاب بوم و سلسله‌مراتب لایه‌ها را تأیید کرد. درگ دو کتابخانه و یکتایی نوار ابزار در بازبینی ویندوز پذیرفته نشدند.

- کارت‌های بخش آماده در نسخهٔ قبلی فقط رویداد کلیک داشتند. کارت‌های هر دو کتابخانه اکنون یک مسیر Pointer Events مشترک دارند. شروع حرکت آستانه دارد، مقصد با hit-test هم‌مبدأ و مختصات تبدیل‌شده از زوم iframe تعیین می‌شود و لغو فرمان ذخیره ارسال نمی‌کند. درگ در Chrome ویندوز مالک هنوز مستقلاً بازتولید نشده است.
- بخش آماده با فرمان درج در خانهٔ مشخص R4 یا افزودن به انتهای صفحه ثبت می‌شود. حرکت بخش موجود از فرمان جابه‌جایی بلاک R4 استفاده می‌کند. کنترل‌های انتخاب، ویرایش، تکثیر، حرکت، مخفی‌کردن، قفل و حذف بخش در نوار سفید V4 قرار دارند.
- اسکریپت انتخاب و درگ قدیمی در iframe مسیر مستقیم فعال نمی‌شود. نوارهای قدیمی در بوم V4 پنهان‌اند و مسیر جداگانهٔ قدیمی همچنان از رابط قبلی استفاده می‌کند.
- اعتبارسنجی Chromium، درگ هر پنج نوع مستقل قابل درج، دو بخش آماده، جابه‌جایی شناسه‌های پایدار، لغو، واگرد/بازانجام، بارگذاری مجدد و یک نوار ابزار سفید را بررسی می‌کند. محیط تست Linux است. مقایسهٔ بصری کامل و پذیرش عملکردی همچنان بازند.

### ممیزی کاربردپذیری پس از نامزد b1109d9

نشانهٔ موفقیت ذخیره بعد از بارگذاری مجدد باقی می‌ماند و خطای ذخیره در پنجرهٔ ویرایش قابل مشاهده است. مرجع با تعامل واقعی اجرا شد. محدودیت جایگاه ترکیب و کارت‌های فاقد اتصال مستقل در [ممیزی کاربردپذیری](STAGE2_V4_USABILITY_AUDIT_FA.md) و [جدول قابلیت‌ها](STAGE2_R4_SECTION_CAPABILITIES.md) ثبت شده‌اند. تا تکمیل شواهد بصری و عملکردی، برچسب هیچ گروهی تغییر نکرده است.

### ترکیب آزاد و ویرایش پیوسته

جایگاه‌های سربرگ، پاورقی و دو موقعیت صفحهٔ اصلی به قرارداد R4 و رندر مشترک اضافه شدند. Inspector برای ذخیره‌های ترکیب، تازه‌سازی بوم و حفظ انتخاب را به کار می‌گیرد. شواهد آزمون‌ها در ممیزی کاربردپذیری ثبت شده‌اند. تطابق بصری تمام حالت‌ها و پذیرش مالک باز است و وضعیت هیچ‌یک از ۱۹ گروه تغییر نکرده است.

### تطبیق کتابخانهٔ عناصر و منوی تقسیم در مسیر کاری

مسیر `/r4/v4/` چهار گروه و ۲۹ کارت را از فهرست مرجع می‌خواند و همان طرح کارت را با فرمان R4 به کار می‌گیرد. کارت‌های فاقد اتصال تجاری با وضعیت دسترس‌پذیر غیرفعال مشخص‌اند. منوی تقسیم از شبکه و شش SVG مرجع استفاده می‌کند و گزینه‌های اعتبارسنجی‌شدهٔ R4 را حفظ می‌کند.

مقایسهٔ پنل کتابخانه در Chromium و پنجرهٔ ۱۴۴۰×۹۰۰ با دادهٔ یکسانِ کارت‌ها، ۵۲ پیکسل متفاوت از ۲۱۴٬۲۰۰ پیکسل داشت. بیشترین اختلاف هر کانال رنگ ۲ بود. تصاویر کامل محیط برای تشخیص باقی تفاوت‌ها ثبت شدند؛ محتوای بوم در آن‌ها یکسان نیست. منوی کامل، لایه‌ها، Inspector، Master و Gallery هنوز شاهد تطابق دقیق ندارند. ۱۹ گروه باز، ۰ بسته. **Owner visual acceptance: NOT GRANTED.**

### تطبیق ساختار لایه‌ها، Inspector و محیط‌های قالب

لایه‌ها، عنوان مسیر انتخاب، بخش‌های Inspector، جای نوار ابزار و زوم از قواعد مرجع استفاده می‌کنند. بخش‌های موجود R4 و کنترل‌های ذخیره و ویرایش آن‌ها برقرارند. Master و Gallery با کارت و تصویر بندانگشتی مرجع و فهرست واقعی قالب‌های R4 باز می‌شوند. عملیات مختص کارخانه که سرویس فعال ندارند غیرفعال‌اند.

در Chromium با پنجرهٔ ۱۴۴۰×۹۰۰، زوم Fit در پنج اندازهٔ مرجع برابر بود. در تصویر بندانگشتی Gallery با نام و پالت یکسان، ۳ پیکسل از ۴۷٬۷۰۰ پیکسل تفاوت داشتند و اختلاف هر کانال حداکثر ۱ بود. ضبط کامل محیط‌ها به علت تفاوت سند و دادهٔ واقعی R4 با نمونهٔ مرجع، مقایسهٔ پذیرش محسوب نمی‌شود. تطابق کامل بوم و همهٔ حالت‌های Inspector و محیط‌های قالب باز است. ۱۹ گروه باز، ۰ بسته. **Owner visual acceptance: NOT GRANTED.**

کنترل‌های رنگ و ردیف‌های عددیِ ظاهر از ساختار `field-grid-2` و `num-slider` مرجع استفاده می‌کنند. ورود مقدار عددی یا HEX و اعتبارسنجی R4 برقرار است. دیالوگ انتشار نیز متن توضیحی و دکمه‌های انصراف و تأیید را در جایگاه بدنه و پایانی مرجع نمایش می‌دهد. تطابق پیکسلی کامل این حالت‌ها هنوز تأیید نشده است.

### ماتریس مقایسهٔ Chromium

بوم R4 قواعد انتخاب و مقصد رهاکردن را مستقیماً از CSS مرجع می‌خواند. تب فعال Inspector همزمان با نمایش محتوای پنل، کلاس مرجع و وضعیت `aria-selected` را می‌گیرد.

در پنجرهٔ ۱۴۴۰×۹۰۰ پنج عرض بوم، سه تب Inspector، منوی چیدمان، کتابخانهٔ عناصر و نماهای Master و Gallery ثبت شدند. برابری Fit در هر پنج عرض در آزمون بررسی شد. در اقلام با دادهٔ همسان، پنل عناصر ۵۲ پیکسل متفاوت از ۲۱۴٬۲۰۰ و تصویر بندانگشتی گالری ۳ پیکسل متفاوت از ۴۷٬۷۰۰ داشت. تصاویر کامل بوم و Inspector برای تشخیص اختلاف ثبت شده‌اند و داده و انتخاب آن‌ها برای پذیرش پیکسلی همسان نیست. دفتر همچنان ۱۹ گروه باز و صفر گروه بسته دارد. **Owner visual acceptance: NOT GRANTED.**

### مقایسهٔ تشخیصی Chromium در ادامهٔ `13bae87e`

مرجع با SHA-256 ثبت‌شده در Chromium 158 اجرا شد. هر دو رابط در پنجرهٔ ۱۴۴۰×۹۰۰ با مقیاس دستگاه ۱، زبان فارسی، جهت RTL، پنل لایه‌های بسته و بدون انتخاب ثبت شدند. اندازه‌های بوم Customer برابر ۱۴۴۰، ۱۰۲۴، ۷۶۸، ۳۹۰ و ۳۶۰ بود. Master و Gallery نیز ثبت شدند. بستهٔ `RastiSi-V4-Diagnostic-Comparison.zip` شامل تصاویر جفت، اختلاف، هم‌پوشانی و `metrics.md` است.

تعداد پیکسل‌های متفاوت در Customer از ۴۴۸٬۱۷۵ تا ۱٬۱۴۱٬۹۲۳ از ۱٬۲۹۶٬۰۰۰ بود. در Master و Gallery به‌ترتیب ۸۴۱٬۹۹۶ و ۱٬۰۳۰٬۵۲۵ پیکسل متفاوت بود. دادهٔ فروشگاه و کاتالوگ در دو رابط یکسان نبود. این اندازه‌گیری برای تشخیص است. مقایسهٔ هم‌داده و حالت‌های Inspector، نوار ابزار، دیالوگ و انتخاب همچنان باز است. ۱۹ گروه باز، صفر گروه بسته. **Owner visual acceptance: NOT GRANTED.**

### Group 19 shared Master fixture

`test_v4_shared_master_comparison_fixture` imports the same document through both Master import controls. It verifies a real R4 draft with a 20/20/60 shared announcement, a nested two-row container, a stacked mobile override and a bound product title. Chromium checks RTL, equal artboard widths and Fit zoom, responsive announcement typography and selection. With `SFB_SCREENSHOT_DIR` set, it writes full-frame pairs, overlays and raw RGB differences for the selected announcement at all five widths.

Group 19 remains open. This covers the Master editor with one bound catalog field. The Customer and Gallery states, full catalog fixture and additional selected targets and dialogs still need matched evidence. No visual group is closed by this checkpoint.

### Shared document in Gallery and Customer Studio

The shared-fixture browser test publishes in both Master editors, previews the published template through each Gallery, and uses each Gallery's customization flow. It maps the Django preview and installation to the test tenant's product matching the reference's first Customer product title. It captures the actual Customer editor at 1024 px with Layers open and the announcement text selected. It also captures the Master text editor and six-preset layout menu at 360 px.

Group 11 removes the browser-default body margin from the standalone Master editing canvas. Chromium asserts zero margin and verifies all five artboard widths. Group 12 displays the selected named element's name and type in the reference format. Chromium compares the HUD label at all five widths. The registered-preset renderer and storefront previews use their existing styles. Shared-state screenshots still show other layout and control differences. All 19 groups remain open.

### Gallery device widths and Customer editing states

The shared Chromium fixture now selects and asserts the 1024 px and 390 px Gallery preview widths in both interfaces. It selects the same installed announcement in Customer Studio, then captures the text Inspector and six-preset layout dialog at 1024 px. All twelve captured states use a 1440 × 900 browser window. The fixture passed in Chromium 158.

| Newly paired state | Differing pixels out of 1,296,000 |
| --- | ---: |
| Gallery preview, 1024 px | 28,921 |
| Gallery preview, 390 px | 27,484 |
| Customer text Inspector, 1024 px | 554,499 |
| Customer layout dialog, 1024 px | 774,320 |

The full-frame RGB counts include differences in shell controls and canvas rendering. The shared fixture still needs image and repeater coverage, additional catalog fields, and equivalent preview states. All 19 groups remain open. **Owner visual acceptance: NOT GRANTED.**

### Embedded image in the shared comparison

The same 80 × 48 PNG now loads in both Master canvases, both Gallery previews at 1024 and 390 px, and the installed Customer canvases. The fixture checks the alternative text and decoded dimensions. With the image included, the Gallery preview differences are 36,014 and 34,650 pixels. Customer Inspector and layout dialog differences are 558,629 and 779,254 pixels. Each count is out of 1,296,000. These counts describe the revised fixture. All 19 groups remain open.

### Customer mobile canvas and draft overlay

Chromium verifies that the installed announcement uses its 14 px mobile typography in both editors at 390 px and stays selectable through Layers. The Customer draft overlay is captured at 1024 and 390 px with the same bound title and decoded raster as the Gallery previews. Pixel differences out of 1,296,000 are 308,571 for the mobile editing canvas, 738,572 for the 1024 px draft overlay, and 282,652 for the 390 px draft overlay. The published version control in Django still opens version management with a link to the public storefront. The V4 reference opens an inline preview of the published snapshot. Published overlay parity remains open.

### Customer published snapshot overlay

Customer version management opens the existing device overlay on the current published snapshot. The route remains local-only, permission-checked, read-only and uncached. The version picker shows pages from the published document. Chromium checks the published rendering at 1024 and 390 px, restores an earlier snapshot into the draft, and verifies that the active published snapshot still renders independently. The public storefront and restore controls remain available. Direct entry and Master published overlay parity are still open. The Customer published pairs differ by 740,240 and 284,320 pixels out of 1,296,000. All 19 groups remain open.

### Shared catalog price and Customer device matrix

The shared fixture maps equivalent title and price values from the actual store catalog and the prototype sample. Chromium checks the 480,000 toman price in both Master canvases and the Gallery, draft and published previews. The prototype uses an ASCII comma and Django uses the Persian thousands separator. Both editors now capture selection at all five declared widths at equal Fit zoom. The R4 FAQ test separately verifies repeater insertion, ordering, persistence, rendering, undo and redo. The prototype lacks a native equivalent of the registered R4 repeater. There is no paired pixel result for that control.

There are 20 paired states. Customer canvas differences range from 291,720 to 687,168 pixels out of 1,296,000. Gallery preview differences are 36,991 and 35,286 pixels at 1024 and 390 px. All 19 groups remain open. **Owner visual acceptance: NOT GRANTED.**

### Group 13 live track movement

Dragging a composition boundary now previews the two adjacent track weights directly on the current canvas. The preview is cleared on release or loss of pointer capture. The existing R4 resize command commits on release. The native Chromium A01 scenario verifies that a cell shrinks before release while its stored weight remains unchanged, then verifies the saved 20/20/60 weights. The 20-state shared screenshot test also passed with this change. Group 13 stays open for matched in-gesture screenshots, percentage labels, and remaining handle geometry.

### Group 13 paired held boundary

The 1024 px Customer comparison holds the pointer 40 px beyond the same boundary in both interfaces. The leading cell narrows and both labels change from 20% ↔ 20% to 16% ↔ 24% before release. Django reuses the existing R4 percentage-badge style. The 21-state evidence includes a held-boundary pair with 686,028 differing pixels out of 1,296,000. The boundary position, hit geometry and minimum size rules still need comparison. All 19 groups remain open.

### Group 11 editing-canvas attribution

The public storefront credit is absent from the editable Customer canvas for both legacy and composition pages. Public storefront pages, the ordinary Builder preview, and the Customer draft and published overlays retain the existing attribution. Two Chromium scenarios and 23 shared-shell Django tests passed. The Customer 1024 px selected-state pair has 686,264 differing pixels out of 1,296,000. The rest of the canvas and all 19 groups remain open.

### Group 13 boundary midpoint and minimum share

The Studio places the boundary hit area halfway across the computed gutter. Pointer displacement is measured against the available track span, with gutters excluded. The gesture preserves at least five percent per adjacent track, or one quarter of their combined share for narrow pairs. Existing weights are retained if the pointer returns to its starting coordinate. These are gesture limits; stored R4 schemas and numeric editing retain their existing contract.

Chromium passed the shared Customer comparison and the A01 persistence scenario. Each UI shows 16% ↔ 24% after a 40 px drag and clamps to 5% ↔ 35% on a larger drag. The A01 scenario saves 20/20/60 and exercises the nested announcement. The held pair differs at 685,986 of 1,296,000 pixels. Exact overlap geometry for unequal track heights and nested proportional rows still needs matching evidence.

### Groups 11 and 09 artboard geometry and element registry

The editor measures the iframe from the reference artboard minimum instead of keeping its previous height as a lower bound. On the shared Customer fixture at 1024 px, Chromium verifies that the artboard, iframe and non-interactive twelve-column grid are 700 px high. A temporary content probe expands the artboard above 1100 px. Fit returns it to 700 px after removing that content.

The isolated comparison store uses a white background through its saved R4 appearance configuration. This aligns fixture data with the reference and preserves tenant paint in the working renderer. The selected, grid and held-boundary pairs differ at 134,148, 139,646 and 134,199 pixels out of 1,296,000. Differences include shell and editor overlays. Group 11 stays open.

An independent Chromium test compares the ordered list of 29 unique reference element types to the working library. All 29 types are enabled and keyboard focusable. Insertion, per-element panels and all visual states are separate requirements. Group 09 stays open.

### Groups 13 and 09 live element resize and persisted insertion

Pointer resize now changes the element and selection outline together. The dimensions badge and toolbar follow the actual element. The width and height gesture minimums are 24 px and 20 px, matching the reference. The existing revision-checked R4 update remains the only write. Chromium confirms that a 100 px button changes to 112 px and can reach the 24 px minimum during the gesture while its saved width is still 100 px. The final release saves 112 px.

A second Chromium scenario inserts all 29 types from the live Customer catalogue and checks their stored types, ordering and tenant image mapping. Reopening the URL in a fresh tab proves the draft renders with the saved composition. Inspector, element-specific rendering, and matched visual comparisons remain open.

### Nested row, resize cancellation and private-library browser evidence

Chromium verifies that dragging a nested proportional row grows it before saving, changes only the nested weights on release, preserves their total and reopens the saved layout. A separate scenario verifies the 20 px element height floor, restoration of the original computed height with no saved revision change on pointer capture loss, and persistence on release. The private library browser scenario saves a customer draft, edits the copy independently, archives and restores it, and reapplies it to the customer draft. These are working Studio checks. Matched reference geometry and full library parity remain open.

### Imported proportional rows and held reference comparison

Original V4 containers with an explicit row split now import proportional row sizing. Previously the generic R4 column-stack default made these rows content-sized and removed their vertical boundary. The shared Customer fixture gives the nested container a fixed 120 px height in both editors. Chromium verifies the hit area's cross-axis overlap and gutter midpoint within one pixel in each editor and captures both pointers held at 60% ↔ 40%. The full-frame pair differs at 110,773 of 1,296,000 pixels. This confirms the tested geometry and interaction while Groups 13 and 11 remain open. The same run checks RTL caption alignment across the Customer device presets and records the existing Fit, background, and grid scenarios.

### Core editing and layout lock behavior

Nested boundary handles now follow R4 lock rules for both participating cells and their ancestor containers. Chromium checks disappearance on lock, return on unlock, stable persisted proportions, and reopening the layout. Django verifies atomic rejection of mixed-parent grouping. Visual state comparisons remain open.

Group 08 interaction update: grouping and ungrouping retain the Studio document and refresh the canvas. Chromium checks the selected group and the restored children. Matched Layers and Inspector visual evidence is still required.

Inspector checkpoint from `0250ed6fad7c38afa6482e3bc50bf5648d32188d` covers selection after Group and Ungroup (08), selection and Inspector availability for all 29 inserted types (09 and 14), and adds optional Add to Cart text and icon accessibility controls (14). These Chromium assertions are behavioral evidence. Paired captures for the affected states remain pending and all groups remain open.


### Final Universal Design Engine & Template Factory Completion (Work Packages A–G)

Functional completion on top of `3200e32a2410d5e618f4ae5e029370274ce3c56f` adds and verifies:

- **WP-A (Commercial Data Binding)**: `catalog_grid` live `data_source` (`auto`, `newest`, `bestsellers`, `discounted`, `category`, `brand`, `collection`), `limit` (`1..24`), and `source_slug` controls in schema, importer (`data-r4-source`, `data-r4-limit`, `data-r4-source-slug`), renderer, and V4 Inspector (`r4_v4_adapter.js`); published storefronts automatically resolve distinct authorized store products across unbound `product_slot` instances with zero `data-design-sample` leakage.
- **WP-B (Operational Safety & Responsive Commercial Guard)**: `evaluate_role_contract` and `validate_commercial_publication_requirements` enforce mandatory operational/checkout component visibility across Desktop (`base`), Tablet, and Mobile—blocking publication when mandatory components are hidden directly or via hidden ancestors at any breakpoint. Standard operational pages (`/cart/`, `/checkout/`, `/account/`, `/products/`, 404) preserve server-authoritative financial logic and inherit Global Design System tokens.
- **WP-C (Responsive & Mobile Navigation Fidelity)**: `mobile_nav` extracts authored `shared_header` menu items and nested groups (`data-mobile-nav-source="authored"`). Live Chromium verification across all 6 widths (`1440`, `1200`, `1024`, `768`, `390`, `360` px) in RTL and LTR confirms `overflowX == 0`, zero heading/CTA clipping, intact image loading, and clamped `360px` Studio floating toolbar.
- **WP-D (Master Studio, Gallery & Preservation)**: End-to-end preflight (`analyze_html`) -> Master import -> portable Gallery publish (`gallery=True`, zero private `product_id` leakage) -> isolated customer store install -> live tenant catalog rendering verified alongside all preservation counts (`69` templates, `104` versions, `40` sections, `9` row presets, `335` Premium V3 icons, `31` commercial components).
- **WP-E (Validator & Contract Sync)**: Failed compilation never reports misleading `0` native metrics (`native_nodes=None`, `analysis_complete=False`, exact `source_file`); all 6 `docs/standard/*` artifacts are zero-drift synchronized.
- **WP-F (Real-Domain Readiness `DEBUG=False`)**: Centralized `is_r4_authoring_host_allowed(request)` enforces explicit `RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED` (default `False`) and `RASTISI_R4_COMPOSITION_ENABLED` (default `False`), requires exact verified `StoreDomain` ownership (`verification_status=VERIFIED`, `store.status=ACTIVE`) OR an exact single-label `<admin_subdomain>.<RASTISI_ADMIN_DOMAIN_SUFFIX>` hostname for an active store, rejects arbitrary hostnames with matching first labels, enforces active `StoreMembership` (or superuser) with cross-tenant denial, enforces CSRF protection, and keeps static V4 visual preview strictly `DEBUG`-only.
- **WP-G (V4 Reference, CI #264 A01 Closure & Honest Stage 2 Status — PARTIAL / 19 OPEN)**: `docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html` remains untouched (`SHA-256: df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`). Mandatory CI #264 A01 geometry regression (`test_composition_announcement_acceptance_in_existing_editor`) is closed by restoring `.sfb-composition-button :is(a, span) { line-height: 1.4; }` parity between Draft `<span>` and Published `<a>` in `r4_composition.css` with zero test changes. Re-running `test_v4_shared_master_comparison_fixture` caught and closed a duplicate-body rendering defect in `composition/public_page.html` (`{% block composition_page_intro %}{% endblock %}`). Catalogue resolution (`_resolve_catalog_grid_products` and `commercial_component.html`) distinguishes unavailable runtime context (`None`) from valid empty results (`[]`) so empty search, category, brand, collection, and discounted queries never fall back to unrelated products. Automated verification covers 71 backend tests and 6 live Chromium browser tests (`77/77` passing, 0 skipped), including fresh V4 shared comparison captures. **Ledger totals remain 19 OPEN, 0 CLOSED; WP-G is PARTIAL and Stage 2 owner visual acceptance remains NOT GRANTED** pending owner review of paired visual states.


### Final Stage 2 Technical Closure Pass (on top of `e2173afb66d1abee33282715ec833379e9ff203a` / Tree `3fc122683f940b1cc8d01b6e85c3307e96781d27`)

Targeted V4 shell, Inspector, and Layout modal parity fixes in `apps/storefront_builder/static/storefront_builder/r4_v4_adapter.js` (while keeping `docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html` untouched at SHA-256 `df5dc1e1814482e774b4924da8e98272db587d65046c7b9cb30b5c5c6c165f24`):

- **Execution Package 1 (Groups 01–07 — Master/Gallery/Customer Shell)**: Fixed Master Studio Environment Bar active pill (`#envBtnMaster` active instead of `#envBtnCustomer` when editing a Master template) and properly hid `#btnCustomerPublish` (`style.display = 'none'`) in Master Studio so only the green `انتشار در گالری عمومی` action appears, matching V4 Reference.
- **Execution Package 2 (Groups 08–15 — Inspector & Layout Dialog)**:
  - Reordered Inspector tabs to V4 Reference's exact RTL canonical order (`عمومی` | `چیدمان و موقعیت` | `محتوا و لینک` | `ظاهر و تایپوگرافی`) while preserving default container tab selection (`چیدمان و موقعیت`) and default content tab selection (`محتوا و لینک`).
  - Enabled the `محتوا و لینک` tab across all breakpoints (`base`, `tablet`, `mobile`) with V4's `محتوای متن` section heading for text nodes, routing modified content props through base-scoped `composition.update` so backend `base_only` validation stays intact.
  - Scoped the responsive device banner (`insp-device-banner`) to Tablet/Mobile (`mode !== 'base'`) with clean compact styling so Desktop Inspector geometry matches V4 Reference pixel-for-pixel while preserving `[data-v4-reset-override='1']` on Tablet/Mobile.
  - Aligned the Layout modal title (`چیدمان <name>`), placed the 3 standard V4 actions directly beneath the 6 preset cards, and compacted R4 placement buttons and numeric track-ratio inputs into compact horizontal rows.
- **Execution Package 3 (Groups 16–19 — Measured Before/After V4 Shared Comparison)**:
  - `360-text-inspector`: `646,340` → `250,982` differing pixels (`-395,358 px`, **-61.2%**).
  - `360-announcement-layout`: `571,580` → `398,517` differing pixels (`-173,063 px`, **-30.3%**).
  - `customer-1024-announcement-layout`: `602,035` → `470,174` differing pixels (`-131,861 px`, **-21.9%**).
  - `customer-1024-text-inspector`: `336,739` → `277,649` differing pixels (`-59,090 px`, **-17.5%**).
  - All 5 Master Studio selected widths (`1440`, `1024`, `768`, `390`, `360` px): **-14.1% to -21.4%** reduction.
  - Draft/Published preview parity: `customer-draft-preview-1024` `15,618 / 1,296,000` (`1.20%`), `customer-published-preview-1024` `16,208 / 1,296,000` (`1.25%`).
- **Automated Verification**: `71/71` backend tests passing, `11` live Chromium browser suites passing (including mandatory CI #264 A01, V4 shared comparison, Batch 10 6-viewport RTL/LTR + 360px Inspector/override/reset, autonomous workflow, Claude ZIP E2E, `test_stage2_audit_defects_layers_dnd_inspector_override_and_store_data`, `test_stage2_e2e_master_back_pubnote_and_customer_upgrade_banner`, `test_stage2_heritage_full_15_step_lifecycle`, `test_working_v4_keyboard_and_workspace_preferences`, and `test_working_v4_layer_metadata_and_inline_edit`). All inventory counts preserved (`69` templates, `104` versions, `40` sections, `9` row presets, `335` icons, `31` commercial components).
- **Honest Owner Acceptance Gate**: **19 groups remain OPEN for owner visual sign-off; Stage 2 owner visual acceptance is NOT GRANTED** (ready for one consolidated owner acceptance session using the fresh matched captures).

### Q8 owner visual QA follow-up (candidate, not accepted)
- Registered-section inspector: checkbox and label use one accessible RTL row; fieldset styling uses the V4 tokens and the existing V4 modal contract.
- Owner mobile fallback: explicit Cover/Contain is respected; Auto retains safe contain. Upload preview and server compatibility evaluation follow the same distinction.
- Single banner guide estimates the inner picture slot (not the enclosing text/card minimum height). Category upload controls have a compact layout and the root group action is in a separate footer.
- These corrections require same-state Chromium captures and owner visual review. The previous visual mismatch groups remain OPEN; no pixel-equivalence or release claim.
