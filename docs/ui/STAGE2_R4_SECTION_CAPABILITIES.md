# R4 section and layout capability map

The V4 Section Library derives its insertable rows from the same page-filtered registry as the existing chooser. It calls R4 `section.add`. Existing blocks continue through the shared renderer and section inspector. The owner-approved isolated V4 reference remains unchanged.

| Section key | Existing label | Allowed page types | Access |
| --- | --- | --- | --- |
| `announcement_bar` | نوار اعلان | cart, collection, home, listing, product_detail, search | Existing blocks or dedicated flow |
| `hero_banner` | اسلایدر اصلی | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `fashion_lifestyle_hero` | هیرو کمپینی (سبک زندگی) | home | V4 Section Library |
| `hero_stage` | بوم هدر و هیرو | home | V4 Section Library |
| `image_slider` | اسلایدر تصویر | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `single_banner` | بنر تکی | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `linked_image` | عکس لینک‌دار | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `multi_banner` | ردیف چند بنری | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `category_grid` | گرید دسته‌بندی | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `featured_products` | محصولات ویژه | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `newest_products` | جدیدترین محصولات | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `best_sellers` | پرفروش‌ترین‌ها | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `discounted_products` | محصولات تخفیف‌دار | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `amazing_offers` | پیشنهادهای شگفت‌انگیز | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `brand_carousel` | کاروسل برندها | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `promo_cards` | کارت‌های تبلیغاتی | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `rich_text` | متن | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `image_text` | متن و تصویر | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `blog_posts` | مطالب وبلاگ | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `product_section` | بخش محصولات | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `catalog_product_wall` | دیوار محصولاتِ فروشگاه | home | V4 Section Library |
| `trust_features` | ردیف اعتماد و ویژگی‌ها | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `collection_tiles` | کارت‌های کالکشن | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `quick_links` | دسترسی سریع | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `faq` | سوالات متداول | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `testimonials` | نظرات مشتریان | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `video_section` | بخش ویدیو | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `story_rail` | ریلِ استوری | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `newsletter` | خبرنامه | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `decorative_strip` | نوار تزئینی | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `surface_panel` | پنل سطح خالی | cart, collection, home, listing, product_detail, search | V4 Section Library |
| `product_main` | گالری و خرید محصول | product_detail | V4 Section Library |
| `product_description` | توضیحات، مشخصات و نظرات | product_detail | V4 Section Library |
| `product_video` | ویدئوهای محصول | product_detail | V4 Section Library |
| `related_products` | محصولات مرتبط | product_detail | V4 Section Library |
| `product_listing` | فیلتر و گرید محصولات | listing, search | V4 Section Library |
| `collection_header` | عنوان و توضیح کالکشن | collection | V4 Section Library |
| `collection_products` | محصولات کالکشن | collection | V4 Section Library |
| `cart_items` | قلم‌های سبد خرید | cart | V4 Section Library |
| `cart_summary` | خلاصه سفارش و تسویه‌حساب | cart | V4 Section Library |

## Container layout contracts

| Preset | Spans | Access |
| --- | --- | --- |
| `single` | 12 | Existing simple-row action |
| `half` | 6 / 6 | Layout configurator |
| `quarter_left` | 3 / 9 | Layout configurator |
| `quarter_right` | 9 / 3 | Layout configurator |
| `third_left` | 4 / 8 | Layout configurator |
| `third_right` | 8 / 4 | Layout configurator |
| `thirds` | 4 / 4 / 4 | Layout configurator |
| `quarters` | 3 / 3 / 3 / 3 | Layout configurator |
| `big_right_two_left` | 8 / 4 / 4 | Layout configurator |

| Guided layout choice | R4 preset |
| --- | --- |
| سه ستون مساوی | `thirds` |
| بزرگ راست + دو کوچک چپ | `big_right_two_left` |
| چهار ستون مساوی | `quarters` |
| چهار ستون نامتقارن ۴/۲/۴/۲ | `quarters` |
| متن · تصویر · متن · تصویر | `quarters` |
| هیرو + پنل‌های کناری | `big_right_two_left` |

## Storefront layout presets and ready templates

Whole-store presets continue through the existing Gallery and template application service. The Gallery only offers templates allowed by the existing selection policy.

| Preset key | Label | Existing availability |
| --- | --- | --- |
| `clean_minimal` | ساده و مینیمال | Registered preset with existing access rules |
| `editorial_story` | روایت‌محور | Registered preset with existing access rules |
| `dense_catalog` | کاتالوگ فشرده | Registered preset with existing access rules |
| `premium_boutique` | پرمیوم بوتیک | Registered preset with existing access rules |
| `v5_golden_homepage` | فروشگاه رنگی و کاتالوگی — مرجع | Registered preset with existing access rules |
| `dense_marketplace` | بازار مکس | Registered preset with existing access rules |
| `premium_leather` | مونو | Registered preset with existing access rules |
| `warm_boutique` | کارگاه لاله | Selectable in Gallery |
| `fashion_promo_catalog` | تندر | Registered preset with existing access rules |
| `playful_lifestyle` | غنچه | Registered preset with existing access rules |
| `utility_catalog` | نسخه | Selectable in Gallery |
| `editorial_jewelry` | آتلیه نوآر | Registered preset with existing access rules |
| `dark_digital` | پالس نئون | Registered preset with existing access rules |
| `cedar_home` | سدر | Registered preset with existing access rules |
| `street_drop` | خیابان | Selectable in Gallery |
| `premium_leather_noir` | زر | Registered preset with existing access rules |
| `search_market` | میدان | Registered preset with existing access rules |
| `artisan_grain` | دانه | Registered preset with existing access rules |
| `pixel_play` | پیکسل | Registered preset with existing access rules |
| `simorgh_market` | سیمرغ | Registered preset with existing access rules |
| `coastal_product` | موج | Registered preset with existing access rules |
| `literary_catalog` | کتابخانه | Registered preset with existing access rules |
| `gallery_minimal` | گالری آب | Selectable in Gallery |
| `handmade_luxe` | چرم دست | Registered preset with existing access rules |
| `niloufar_glass` | نیلوفر | Registered preset with existing access rules |
| `tool_finder` | آچار | Selectable in Gallery |
| `green_workshop` | سبزه | Registered preset with existing access rules |
| `tower_department` | برج | Registered preset with existing access rules |
| `beauty_dew` | شبنم | Registered preset with existing access rules |
| `horizon_story` | افق | Registered preset with existing access rules |
| `mina_community` | مینا | Registered preset with existing access rules |
| `silk_editorial` | ابریشم | Registered preset with existing access rules |
| `tuska_bento` | توسکا | Registered preset with existing access rules |
| `rayan_tech` | رایان | Selectable in Gallery |
| `laleh_play` | لاله‌زار | Registered preset with existing access rules |
| `city_classic` | شهر | Registered preset with existing access rules |
| `collection_index` | کلکسیون | Registered preset with existing access rules |
| `kamand_artisan` | کمند | Registered preset with existing access rules |
| `almas_luxury` | الماس | Registered preset with existing access rules |
| `roosta_zigzag` | روستا | Registered preset with existing access rules |
| `mother_utility` | مادر | Registered preset with existing access rules |
| `aftab_price` | آفتاب | Registered preset with existing access rules |
| `mist_quiet` | مه | Registered preset with existing access rules |
| `night_catalog` | شبگرد | Registered preset with existing access rules |
| `watchmaker_round` | ساعت‌ساز | Registered preset with existing access rules |
| `kite_playful` | بادبادک | Registered preset with existing access rules |
| `pine_eco` | کاج | Registered preset with existing access rules |
| `mirror_beauty` | آینه | Registered preset with existing access rules |
| `charcoal_grill` | زغال | Registered preset with existing access rules |
| `calligraphy_paper` | خط | Registered preset with existing access rules |
| `harbor_imports` | بندر | Registered preset with existing access rules |
| `parnian_editorial` | پرنیان | Registered preset with existing access rules |
| `racer_tech` | تک‌سوار | Registered preset with existing access rules |
| `ferdowsi_department` | فردوسی | Registered preset with existing access rules |
| `anniversary_mosaic` | پنجاه | Registered preset with existing access rules |
| `stationery_spectrum` | تحریر رنگی | Selectable in Gallery |
| `magenta_beauty_retail` | زیبایی ارغوانی | Selectable in Gallery |
| `pastel_kawaii_stationery` | کاغذ پاستلی | Selectable in Gallery |
| `decor_sand_boutique` | بوتیک شنی (دکور و لوازم خانه) | Selectable in Gallery |
| `rose_beauty_store` | رز کرمی (آرایشی و بهداشتی) | Selectable in Gallery |
| `pink_beauty_gallery` | گالری فوشیا (زیبایی) | Selectable in Gallery |
| `campaign_beauty_hub` | هاب کمپینی عسلی (آرایشی) | Selectable in Gallery |
| `cocoa_gift_shop` | هدیه و ماگ کاکائویی | Selectable in Gallery |
| `neon_digital_store` | فروشگاه دیجیتال نئونی | Selectable in Gallery |
| `dual_atelier` | آتلیه دوپنل (هدر یکپارچه با دو تصویر) | Selectable in Gallery |
| `editorial_noir` | نشریهٔ نوآر (هیروی مجله‌ای با کارت محصول) | Selectable in Gallery |
| `glass_commerce` | تجارت شیشه‌ای (هیرو با نوار دسته‌بندی) | Selectable in Gallery |
| `asymmetric_canvas` | بوم نامتقارن (هدر شناور روی تصویر) | Selectable in Gallery |
| `lelefi_craft` | پف‌نخ | فروشگاه دست‌ساز | Registered preset with existing access rules |

## Shared region appearances

These use the existing global design inspector and remain separate from page section insertion.

| Region | Variant key | Existing label |
| --- | --- | --- |
| Header | `legacy_default` | فعلی / پیش‌فرض |
| Header | `marketplace_search_first` | بازارگاهی (جستجو-محور) |
| Header | `premium_three_column` | پرمیوم سه‌ستونه |
| Header | `boutique_centered` | بوتیک (لوگوی مرکزی) |
| Header | `dark_tech` | دیجیتال تیره |
| Header | `promo_search_nav` | کمپینی (نوار پیشنهاد + جستجو) |
| Header | `beauty_search_nav` | زیبایی (جستجو + ناوبری فروشگاهی) |
| Header | `chocolate_centered_search` | شکلاتی (جستجو + لوگوی مرکزی) |
| Header | `atelier_nav` | آتلیه (ناوبری مینیمال) |
| Header | `luxury_search` | لوکس (جستجوی برجسته) |
| Header | `stationery_search` | لوازم تحریر (جستجوی عریض + نوار ناوبری) |
| Header | `kawaii_center` | بوتیک ملایم (برند مرکزی + نوار اعلان دوگانه) |
| Header | `floating_card` | کارت شناور (برند بزرگ + نوار رنگی) |
| Header | `editorial_row` | ردیف نشریه‌ای |
| Header | `marketplace_search` | بازارگاهی جستجو-محور |
| Header | `centered_brand` | برند مرکزی |
| Header | `floating_compact` | شناور فشرده |
| Header | `compact_drawer` | کشوی فشرده |
| Header | `promo_bar` | نوار کمپینی |
| Header | `community_shortcuts` | میانبرهای اجتماعی |
| Header | `overlay_transparent` | شفاف روی تصویر |
| Header | `editorial_masthead` | سربرگ نشریه‌ای |
| Header | `compact_menu` | منوی فشرده |
| Header | `category_tabs` | زبانه‌های دسته‌بندی |
| Header | `playful_canopy` | سایه‌بان بازیگوش |
| Footer | `legacy_default` | فعلی / پیش‌فرض |
| Footer | `marketplace_dense` | بازارگاهی (فشرده) |
| Footer | `premium_columns` | پرمیوم چندستونه |
| Footer | `boutique_editorial` | بوتیک (نشریه‌ای) |
| Footer | `dark_tech` | دیجیتال تیره |
| Footer | `promo_columns` | کمپینی (چندستونه ساده) |
| Footer | `beauty_retail_columns` | زیبایی (اعتماد + چندستونه) |
| Footer | `chocolate_dark_columns` | شکلاتی (تیره چندستونه) |
| Footer | `stationery_dark` | لوازم تحریر (تیره با نوار خدمات) |
| Footer | `kawaii_minimal` | بوتیک ملایم (نوار پیوند روشن) |
| Footer | `centered_contact` | تماس مرکزی (تلفن + شبکه‌ها + نماد) |
| Footer | `minimal` | مینیمال |
| Footer | `marketplace_columns` | ستون‌های بازارگاهی |
| Footer | `editorial_wordmark` | نشریه‌ای با نشان‌نوشت |
| Footer | `brand_story` | روایت برند |
| Footer | `bold_columns` | ستون‌های جسور |
| Footer | `centered` | فشرده و مرکزی |
| Footer | `app_download` | پیوندهای همراه |
| Footer | `playful_wave` | موج بازیگوش |
| Mobile navigation | `hidden` | غیرفعال |
| Mobile navigation | `luxury_floating_cart` | لوکس شناور (سبد برجسته) |
| Mobile navigation | `four_item` | چهار مقصد |
| Mobile navigation | `five_item` | پنج مقصد |
| Mobile navigation | `raised_cart` | سبد برجسته |
| Mobile navigation | `floating_dock` | داک شناور |
| Mobile navigation | `glass_dock` | داک شیشه‌ای |
| Mobile navigation | `minimal_icons` | آیکن‌های مینیمال |
| Mobile navigation | `wide_cart` | سبد عریض |

## Other controls

- Independent elements continue through the existing R4 composition panel and mutation API.
- Shared header, footer and announcement use their existing global settings and inspector. The announcement uses the header update lifecycle.
- Existing cell-specific insertion, layout configuration, shared rendering, versioning and restore remain on their existing R4 routes.
- Custom section saving and reusable Components still require the roadmap's authoritative library contract. The V4 preview's prototype storage is isolated.
- Pages, Layers and Design System continue through the current R4 controls. The direct V4 preview is still visual-only.

## اتصال مستقیم به پوستهٔ V4

مسیر محلی `/admin-portal/storefront-builder/r4/v4/` ساختار و CSS فایل تأییدشده را بارگذاری می‌کند و پیش از اسکریپت آزمایشی آن متوقف می‌شود. آداپتور این مسیر داده را از Django می‌گیرد و به APIهای فعلی R4 درخواست می‌دهد. دسترسی با مجوز مدیریت چیدمان و میزبان محلی در حالت DEBUG کنترل می‌شود.

| قابلیت | مسیر در پوستهٔ مستقیم | وضعیت |
| --- | --- | --- |
| کتابخانهٔ آماده | پنل V4، فهرست مجاز صفحه و ویترین از رجیستری R4 | درج با فرمان فعلی R4 |
| چیدمان‌های ردیف | گزینه‌های ۹ الگوی رجیستری Container | درج ردیف خالی. تنظیم نمونه‌های آماده و محتوای خانه‌ها در R4 فعلی |
| صفحات و لایه‌ها | انتخاب صفحه در V4 و خواندن لایه‌های بوم واقعی | لایه‌های R4 و ترکیب مستقل، با عمق و امکانات محدود در پنل |
| عناصر مستقل | کانتینر، متن، دکمه، آیکون، پیوند | اتصال به فرمان‌های ترکیب R4 |
| انتخاب و ابزار زمینه‌ای | HUD مرجع روی عناصر مستقل | اتصال اولیه: انتخاب، تکثیر، حذف با تأیید، حرکت، تقسیم و تغییر اندازه |
| ویرایش و پاسخ‌گویی | بوم مشترک در اندازه‌های V4، ویرایشگر متن، پس‌زمینه و ابعاد عناصر | اتصال اولیه. تنظیمات کامل و همهٔ حالات Inspector هنوز باقی‌اند |
| واگرد، بازانجام، انتشار و بازیابی | فرمان‌های محافظت‌شدهٔ موجود، نسخه و شناسهٔ پیش‌نویس از سرور | عملیات سروری R4. بازیابی، پیش‌نویس را جایگزین می‌کند |
| پیش‌نمایش و خروجی منتشرشده | پیش‌نمایش تمیز فعلی و نشانی عمومی فروشگاه | در پنجرهٔ جداگانه. انطباق کامل با overlay مرجع باقی است |
| تنظیمات تجاری و طراحی سراسری | مسیر R4 فعلی | مهاجرت پنل‌ها به پوستهٔ مستقیم باقی است |
| Master، بخش سفارشی و کامپوننت قابل استفادهٔ مجدد | کنترل‌های متصل‌نشده در پوستهٔ مستقیم | تابع نقشهٔ مراحل. گالری فعلی R4 حفظ شده است. گالری مستقیم فهرست مجاز، جست‌وجو و اعمال قالب به پیش‌نویس را دارد. فیلترها و پیش‌نمایش کارت‌ها باقی‌اند.|

این مسیر هنوز جایگزین پیش‌فرض ویرایشگر R4 نیست. پیش‌نمایش بصری قبلی نیز همان فایل مرجع را بدون تغییر ارائه می‌کند.

### گسترش اتصال در مسیر مستقیم

| کنترل | قرارداد R4 | نتیجهٔ بررسی |
| --- | --- | --- |
| Inspector عنصر | `composition.update` با اندازهٔ Auto/Fixed/Fill، حداقل و حداکثر و شیوهٔ مستقل هر breakpoint | در Chromium، عرض ثابت ۱۰۰ پیکسل در دسکتاپ و Fill و Auto در موبایل پس از بارگذاری مجدد بررسی شدند |
| چیدمان | `composition.split` و `composition.resize` | نسبت‌های دقیق ۲۰/۲۰/۶۰ از کنترل عددی V4 در سند پیش‌نویس تأیید شدند. کنترل کشیدن مرز هم به همان فرمان متصل است |
| پیش‌نمایش | نمای تمیز R4 با مجوز مدیریت همان فروشگاه، در قاب هم‌مبدأ مسیر محلی | پیش‌نمایش ۳۹۰ پیکسل در Chromium نمایش داده شد |
| طراحی سراسری | `appearance.update`، `header.update` و `footer.update` | پالت و گونه‌های ثبت‌شدهٔ سربرگ، پاورقی و ناوبری موبایل در پنل V4 متصل‌اند. پوشش کامل تنظیمات پیشرفته باقی است |
| تنظیم بخش تجاری | دادهٔ Inspector محدود به پیش‌نویس و `section.update_settings` | گزینه‌های متنی، عددی، منطقی، رنگ و انتخاب متصل‌اند. انتخاب منابع، repeater و مدیریت رسانه داخل پنل هنوز کامل نیستند |
| جابه‌جایی، تکثیر و حذف بخش | `section.move`، `section.duplicate` و `section.remove` | فرمان‌ها به HUD متصل‌اند و همچنان اعتبارسنجی سمت سرور دارند |

این جدول وضعیت جدید کنترل‌هایی را که در جدول قبلی ناقص بودند ثبت می‌کند. هنوز پوشش کامل A01 و پذیرش عملکردی مالک باقی است.

### پوشش ۲۹ کارت مرجع در مسیر V4

| کارت مرجع | امکان فعلی در R4/V4 |
| --- | --- |
| `container` | درج، چیدمان و تودرتویی؛ جایگاه اعلان، سربرگ، پاورقی و ابتدا یا انتهای صفحهٔ اصلی |
| `frame` | قاب در جریان عادی چیدمان؛ جای‌گذاری آزاد مطلق غایب |
| `group` | گروه مستقل با قرارداد کانتینر و خانه |
| `section` | بخش آزاد در جریان ترکیب؛ کتابخانهٔ تجاری جداگانه حفظ شده است |
| `divider` | جداکنندهٔ معنایی مستقل |
| `spacer` | فاصله‌گذار مستقل با ارتفاع قابل ویرایش |
| `shape` | شکل مستطیلی قابل اندازه‌گذاری، رنگ و گردی |
| `heading` | عنوان مستقل با قابلیت ویرایش متن و سبک |
| `text` | درج و ویرایش متن |
| `image` | انتخاب از رسانهٔ موجود همان فروشگاه و متن جایگزین؛ بارگذاری از کارت درج پشتیبانی نشده است |
| `icon` | درج و انتخاب با شناسهٔ کتابخانهٔ V3 |
| `logo` | درج مستقل با داده و نشان واقعی فروشگاه |
| `link` | درج و ویرایش پیوند با اعتبارسنجی |
| `social_link` | درج و ویرایش مستقل پیوند اجتماعی با اعتبارسنجی عمومی |
| `button` | درج، سبک، اندازه و پیوند |
| `menu` | درج ناوبری موجود فروشگاه، با گزینه‌های فعلی منوی فروشگاه |
| `menu_item` | پیوند مستقل با عنوان و نشانی قابل ویرایش |
| `search` | درج فرم جستجوی واقعی کاتالوگ |
| `account` | درج کنترل ورود یا مراجعه به حساب مشتری |
| `cart` | درج کنترل و شمارندهٔ سبد خرید موجود |
| `product_image` | بخش‌های واقعی محصول؛ اتصال مستقل غایب |
| `product_title` | بخش‌های واقعی محصول؛ اتصال مستقل غایب |
| `product_price` | بخش‌های واقعی محصول؛ اتصال مستقل غایب |
| `product_old_price` | بخش‌های واقعی محصول؛ اتصال مستقل غایب |
| `product_discount` | بخش‌های واقعی محصول؛ اتصال مستقل غایب |
| `product_stock` | سطوح تجاری محصول؛ اتصال مستقل غایب |
| `product_variants` | سطوح تجاری محصول؛ اتصال مستقل غایب |
| `add_to_cart` | سطوح تجاری محصول؛ اتصال مستقل غایب |
| `wishlist` | سطوح تجاری پشتیبانی‌شده؛ اتصال مستقل غایب |

خانهٔ چیدمان (`cell`) نوع ساختاری R4 است و در شمار کارت‌های مرجع قرار نمی‌گیرد. موارد غایب برای پذیرش مرحلهٔ ۲ به‌عنوان قابلیت انجام‌شده شمارش نمی‌شوند. این جدول وجود رفتار یکسان در همهٔ قالب‌های تجاری را تأیید نمی‌کند.

### گسترش جایگاه و عناصر مستقل

| قابلیت | قرارداد فعلی |
| --- | --- |
| اعلان، سربرگ و پاورقی | همان سند JSON نسخهٔ ۱. کلیدهای `before_header`، `shared_header` و `shared_footer` مستقل‌اند. داده‌های موجود بدون migration پایگاه داده خوانده می‌شوند |
| بدنه | `home_start` و `home_end` در رندر مشترک صفحهٔ اصلی. درج بین بخش‌های تجاری یا در بدنهٔ صفحات دیگر باقی است |
| قاب، گروه و بخش آزاد | گونهٔ ساختاری اعتبارسنجی‌شدهٔ کانتینر در جریان عادی صفحه. قاب آزاد با جای‌گذاری مطلق در این مرحله پیاده نشده است |
| عنوان، تصویر، نمادهای ساختاری و پیوندها | عنوان و جداکننده معنایی، فاصله‌گذار و شکل قابل سبک‌دهی، تصویر با انتخاب از رسانه‌های همان فروشگاه، پیوند اجتماعی و گزینهٔ منو با اعتبارسنجی موجود نشانی |
| نشان، منو، جستجو، حساب و سبد | عناصر نوع‌دار که partialها و داده‌های فعلی فروشگاه را صدا می‌زنند. منو به ناوبری موجود متصل است. ساخت زیرمنوی مستقل در سازنده پوشش داده نشده است |
| عناصر محصول از کارت ۲۱ تا ۲۹ | درج مستقل در مراحل بعد. به زمینهٔ محصول معتبر، قیمت و موجودی جاری، گزینه‌های معتبر و عملیات حفاظت‌شدهٔ سبد یا علاقه‌مندی نیاز دارند. کد مرحلهٔ بعد در این تغییر اضافه نشده است |
