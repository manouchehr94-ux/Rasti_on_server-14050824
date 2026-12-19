from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import zipfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code
from apps.storefront_builder.services.authoring_contract import (
    authoring_contract_digest,
    build_authoring_contract,
    compile_instruction_package,
)
from apps.storefront_builder.services.html_template_import import (
    MAX_DIAGNOSTICS,
    analyze_html_package,
)
from apps.storefront_builder.services.instruction_compiler import (
    COMPILER_VERSION,
    CONTRACT_SCHEMA_VERSION,
    SUPPORTED_PROVIDERS,
    build_review_summary,
    compile_instruction_contract,
    normalize_canonical_route,
    render_instruction_from_contract,
    validate_instruction_contract,
)


IRAN_SUIT_ZIP_PATH = Path(__file__).resolve().parent / "fixtures" / "iran-suit-store-r4-v1.0.0.zip"
IRAN_SUIT_EXPECTED_SHA256 = "4ace3ffeda18e43c000392449730a6f01b7695ed21b0e7f82e35624e53280e46"

EXPECTED_REQUIREMENT_IDS = [
    "CORE-001", "SCOPE-001",
    "PAGE-001", "PAGE-002", "PAGE-003",
    "HEADER-001", "FOOTER-001", "NAV-001",
    "ELEM-001", "BIND-001", "SLOT-001",
    "LAYOUT-001", "LAYOUT-002",
    "CSS-001", "ASSET-001", "ZIP-001",
    "SEC-001", "IMPORT-001", "STUDIO-001", "TEST-001",
]

SIX_INDUSTRY_FIXTURES = [
    {
        "key": "clothing_fashion",
        "template_name_fa": "بوتیک پوشاک مینیمال سروش",
        "template_name_en": "Soroush Minimal Fashion Boutique",
        "industry_fa": "پوشاک و مد معاصر",
        "industry_en": "Contemporary Clothing & Fashion",
        "business_desc_fa": "فروشگاه تخصصی پوشاک کژوال و اداری با پارچه‌های طبیعی و جدول سایزبندی دقیق",
        "business_desc_en": "Contemporary casual and tailored apparel store with natural fabrics and precise sizing",
        "target_audience_fa": "خریداران شهری علاقه‌مند به استایل مینیمال و کیفیت دوخت بالا",
        "target_audience_en": "Urban shoppers seeking minimal silhouettes and durable tailoring",
        "store_identity_fa": "تعویض رایگان سایز تا ۱۴ روز و تضمین اصالت پارچه",
        "store_identity_en": "14-day free size exchange and certified natural textiles",
        "style_fa": "ادیتوریال مینیمال و لوکس روشن",
        "style_en": "Bright Minimal Editorial Luxury",
        "color_preferences": "#1C1917, #C5A059, #FAF9F6",
        "typography_fa": "Vazirmatn با تیترهای بولد خوانا",
        "typography_en": "Inter and Playfair Display editorial pairing",
        "pages": ["/", "/products", "/product", "/categories", "/about", "/contact", "/size-guide"],
        "requested_elements": ["catalog_grid", "search", "cart", "product_price", "add_to_cart"],
        "requested_bindings": ["rastisi.data.product.card", "rastisi.data.product.price", "rastisi.data.catalog.search"],
    },
    {
        "key": "watches_luxury",
        "template_name_fa": "گالری ساعت لوکس کرونوس",
        "template_name_en": "Chronos Luxury Watch Atelier",
        "industry_fa": "ساعت‌های لوکس و کلکسیونی",
        "industry_en": "Luxury & Collector Timepieces",
        "business_desc_fa": "نمایشگاه رسمی ساعت‌های مکانیکی سوئیسی با گواهی اصالت و سرویس تخصصی",
        "business_desc_en": "Authorized mechanical timepiece salon with authentication certificates and horology servicing",
        "target_audience_fa": "کلکسیونرها و خریداران هدایای لوکس سازمانی",
        "target_audience_en": "Collectors and executive luxury gift buyers",
        "store_identity_fa": "ضمانت اصالت مادام‌العمر و ارسال بیمه‌شده اختصاصی",
        "store_identity_en": "Lifetime authenticity certificate and insured white-glove delivery",
        "style_fa": "تیره اشرافی با جزئیات برنزی و طلایی",
        "style_en": "Dark Horological Luxury with Brushed Gold",
        "color_preferences": "#0F1115, #B8964C, #F5F2EB",
        "typography_fa": "Vazirmatn با اعداد هم‌عرض برای رفرنس و قیمت",
        "typography_en": "Cormorant Garamond display with Inter tabular numerals",
        "pages": ["/", "/products", "/product", "/collections", "/about", "/contact", "/authentication"],
        "requested_elements": ["catalog_grid", "search", "product_gallery", "product_price"],
        "requested_bindings": ["rastisi.data.product.card", "rastisi.data.product.media", "rastisi.data.store.branding"],
    },
    {
        "key": "home_appliances_hvac",
        "template_name_fa": "مرکز تخصصی لوازم خانگی و تهویه دماگستر",
        "template_name_en": "DamaGostar Home Appliances & HVAC Center",
        "industry_fa": "لوازم خانگی برقی و سیستم‌های تهویه مطبوع",
        "industry_en": "Home Appliances & HVAC Systems",
        "business_desc_fa": "فروش تخصصی کولر گازی، پکیج دیواری، یخچال و ماشین لباسشویی با نصب رسمی",
        "business_desc_en": "Authorized retailer for inverter air conditioners, boilers, refrigerators, and washers with certified installation",
        "target_audience_fa": "خانواده‌ها، پیمانکاران ساختمان و مدیران تاسیسات",
        "target_audience_en": "Homeowners, building contractors, and facility engineers",
        "store_identity_fa": "نصب رایگان سراسری، گارانتی رسمی شرکتی و محاسبه‌گر ظرفیت BTU",
        "store_identity_en": "Nationwide certified installation, official warranty, and BTU sizing guidance",
        "style_fa": "مدرن فنی، تمیز، اعتمادساز و خوانا",
        "style_en": "Clean Technical Trustworthy Retail",
        "color_preferences": "#0B3B60, #0EA5E9, #F8FAFC",
        "typography_fa": "Vazirmatn با جدول مشخصات فنی خوانا",
        "typography_en": "Plus Jakarta Sans with clean spec tables",
        "pages": ["/", "/products", "/product", "/categories", "/installation", "/contact"],
        "requested_elements": ["catalog_grid", "catalog_filters", "search", "product_attributes"],
        "requested_bindings": ["rastisi.data.product.card", "rastisi.data.product.price", "rastisi.data.product.stock"],
    },
    {
        "key": "electronics",
        "template_name_fa": "فروشگاه تکنولوژی و گجت نوین‌تک",
        "template_name_en": "NovinTech Electronics & Gadgets",
        "industry_fa": "کالای دیجیتال و الکترونیک مصرفی",
        "industry_en": "Consumer Electronics & Digital Gear",
        "business_desc_fa": "فروش لپ‌تاپ، هدفون، لوازم جانبی هوشمند و تجهیزات گیمینگ با تست اصالت",
        "business_desc_en": "Laptops, audio gear, smart accessories, and creator hardware with verified warranty",
        "target_audience_fa": "برنامه‌نویسان، تولیدکنندگان محتوا و کاربران حرفه‌ای تکنولوژی",
        "target_audience_en": "Developers, creators, and tech-savvy shoppers",
        "store_identity_fa": "گارانتی اصالت کالا، تست ۷ روزه و مشاوره تخصصی سخت‌افزار",
        "store_identity_en": "Verified authenticity warranty, 7-day hardware test, and expert support",
        "style_fa": "های‌تک مینیمال با کنتراست بالا",
        "style_en": "High-Contrast Minimal Tech Storefront",
        "color_preferences": "#111827, #4F46E5, #F9FAFB",
        "typography_fa": "Vazirmatn با برچسب‌های مشخصات سخت‌افزاری",
        "typography_en": "Inter with crisp hardware spec badges",
        "pages": ["/", "/products", "/product", "/categories", "/deals", "/support"],
        "requested_elements": ["catalog_grid", "search", "product_variants", "add_to_cart"],
        "requested_bindings": ["rastisi.data.product.card", "rastisi.data.product.variants", "rastisi.data.product.discount"],
    },
    {
        "key": "furniture_home_decor",
        "template_name_fa": "خانه مبلمان و دکوراسیون چوبستان",
        "template_name_en": "Choobestan Furniture & Home Decor",
        "industry_fa": "مبلمان، نورپردازی و دکوراسیون داخلی",
        "industry_en": "Furniture, Lighting & Interior Decor",
        "business_desc_fa": "طراحی و فروش مبلمان چوب طبیعی، میز ناهارخوری و اکسسوری‌های دست‌ساز منزل",
        "business_desc_en": "Solid-wood furniture, dining sets, and handcrafted home decor curated by room",
        "target_audience_fa": "طراحان داخلی و خانواده‌های علاقه‌مند به دکوراسیون گرم و پایدار",
        "target_audience_en": "Interior designers and homeowners seeking warm sustainable interiors",
        "store_identity_fa": "ساخت سفارشی با چوب راش طبیعی و ارسال تخصصی درب منزل",
        "store_identity_en": "Made-to-order solid beechwood craftsmanship and white-glove home delivery",
        "style_fa": "ارگانیک گرم با پالت خاکی و فضای تنفس بالا",
        "style_en": "Warm Organic Earth-Tone Editorial",
        "color_preferences": "#3F2E21, #A67B5B, #FBF8F3",
        "typography_fa": "Vazirmatn با فضاهای سفید گسترده",
        "typography_en": "DM Serif Display with DM Sans body",
        "pages": ["/", "/products", "/product", "/rooms", "/about", "/contact", "/care-guide"],
        "requested_elements": ["catalog_grid", "search", "product_gallery", "related_products"],
        "requested_bindings": ["rastisi.data.product.card", "rastisi.data.product.media", "rastisi.data.store.identity"],
    },
    {
        "key": "grocery_food",
        "template_name_fa": "سوپرمارکت آنلاین و محصولات ارگانیک سبزینه",
        "template_name_en": "Sabzineh Fresh Grocery & Organic Market",
        "industry_fa": "مواد غذایی تازه، ارگانیک و سوپرمارکت آنلاین",
        "industry_en": "Fresh Grocery & Organic Food Market",
        "business_desc_fa": "تحویل سریع میوه و سبزیجات تازه، لبنیات محلی و خشکبار ارگانیک در همان روز",
        "business_desc_en": "Same-day delivery of farm-fresh produce, artisanal dairy, and organic pantry staples",
        "target_audience_fa": "خانواده‌های پرمشغله و خریداران تغذیه سالم",
        "target_audience_en": "Busy households and health-conscious shoppers",
        "store_identity_fa": "تضمین تازگی روزانه و ارسال یخچالی زیر ۲ ساعت",
        "store_identity_en": "Daily freshness guarantee and chilled delivery under 2 hours",
        "style_fa": "پرانرژی، تازه، سریع و کاربردی برای خرید روزمره",
        "style_en": "Fresh Vibrant Everyday Grocery Commerce",
        "color_preferences": "#14532D, #EA580C, #FAFAF5",
        "typography_fa": "Vazirmatn با تاکید بر قیمت، وزن و دکمه افزودن سریع",
        "typography_en": "Nunito Sans with bold weight/price tags and quick-add buttons",
        "pages": ["/", "/products", "/product", "/categories", "/fresh-deals", "/delivery-zones"],
        "requested_elements": ["catalog_grid", "search", "add_to_cart", "product_discount"],
        "requested_bindings": ["rastisi.data.product.card", "rastisi.data.product.price", "rastisi.data.product.discount"],
    },
]


class InstructionCompilerContractTests(SimpleTestCase):
    """Comprehensive deterministic contract compiler & cross-industry regression suite."""

    def test_canonical_contract_schema_and_requirement_registry(self):
        pkg = compile_instruction_package(
            {
                "template_name": "فروشگاه آزمایشی استاندارد",
                "industry": "لوازم خانگی",
                "business_desc": "فروشگاه تخصصی لوازم خانگی مدرن",
            },
            scope="platform",
            lang="fa",
            provider="universal",
        )
        contract = pkg["contract"]
        full_digest = authoring_contract_digest()
        self.assertEqual(contract["contract_schema_version"], CONTRACT_SCHEMA_VERSION)
        self.assertEqual(contract["compiler_version"], COMPILER_VERSION)
        self.assertEqual(contract["registry_digest"], full_digest)
        self.assertEqual(contract["registry_digest_short"], full_digest[:16])
        self.assertTrue(contract["canonical_contract_digest"])
        self.assertTrue(contract["canonical_contract_digest_short"])

        l1 = contract["layer_1_universal_contract"]
        l2 = contract["layer_2_store_brief"]
        self.assertIn("package_limits", l1)
        self.assertEqual(l1["package_limits"]["max_html_pages"], 32)
        self.assertEqual(l1["package_limits"]["native_max_depth"], 14)
        self.assertEqual(l1["package_limits"]["native_max_nodes"], 1536)
        self.assertEqual(l1["package_limits"]["max_recommended_html_container_nesting"], 6)

        req_ids = [r["id"] for r in l1["requirement_registry"]]
        self.assertEqual(req_ids, EXPECTED_REQUIREMENT_IDS)
        self.assertEqual(len(req_ids), 20)

        # Bindings must honestly separate direct composition-node bindings vs registry-only bindings
        bindings_info = l1["data_bindings"]
        self.assertGreaterEqual(len(bindings_info["direct_composition_node_bindings"]), 10)
        self.assertGreaterEqual(len(bindings_info["registry_only_runtime_bindings"]), 1)

        # Platform contract gaps must be honestly documented
        self.assertGreaterEqual(len(l1["platform_contract_gaps"]), 3)

        # Layer 2 scope & review summary
        self.assertEqual(l2["scope"], "platform")
        self.assertIn(contract["validation"]["status"], ("READY", "READY_WITH_WARNINGS"))
        self.assertTrue(contract["validation"]["valid"])
        self.assertEqual(contract["validation"]["counts_by_severity"]["BLOCKING_ERROR"], 0)

        summary = build_review_summary(contract)
        self.assertEqual(summary["requirement_count"], 20)
        self.assertEqual(summary["contract_digest"], contract["canonical_contract_digest_short"])
        self.assertEqual(summary["registry_digest"], contract["registry_digest_short"])
        self.assertIn(summary["validation_status"], ("READY", "READY_WITH_WARNINGS"))

    def test_deterministic_generation_invariance(self):
        opts = {
            "template_name": "Chronos Watch Gallery",
            "industry": "Luxury Watches",
            "business_desc": "Mechanical timepieces boutique",
            "style": "Dark Luxury",
            "color_preferences": "#0F1115, #B8964C, #F5F2EB",
            "pages": ["/", "/products", "/product", "/about", "/contact"],
        }
        pkg_a = compile_instruction_package(opts, scope="private", lang="en", provider="claude")
        pkg_b = compile_instruction_package(opts, scope="private", lang="en", provider="claude")

        self.assertEqual(
            pkg_a["contract"]["canonical_contract_digest"],
            pkg_b["contract"]["canonical_contract_digest"],
        )
        self.assertEqual(
            json.dumps(pkg_a["contract"], sort_keys=True, ensure_ascii=False),
            json.dumps(pkg_b["contract"], sort_keys=True, ensure_ascii=False),
        )
        self.assertEqual(pkg_a["instruction_fa"], pkg_b["instruction_fa"])
        self.assertEqual(pkg_a["instruction_en"], pkg_b["instruction_en"])

    def test_persian_and_english_semantic_parity(self):
        opts = {
            "template_name": "NovinTech Store",
            "industry": "Consumer Electronics",
            "business_desc": "Laptops and audio gear",
            "color_preferences": "#111827, #4F46E5, #F9FAFB",
            "pages": ["/", "/products", "/product", "/deals"],
            "requested_elements": ["catalog_grid", "search", "cart"],
        }
        pkg = compile_instruction_package(opts, scope="private", lang="fa", provider="universal")
        fa = pkg["instruction_fa"]
        en = pkg["instruction_en"]
        contract = pkg["contract"]

        # Every single normative requirement ID MUST appear verbatim in both FA and EN
        for req_id in EXPECTED_REQUIREMENT_IDS:
            self.assertIn(req_id, fa, f"Missing {req_id} in FA output")
            self.assertIn(req_id, en, f"Missing {req_id} in EN output")

        # Exact digests, routes, filenames, palette hexes, and hard limits must match across FA and EN
        for shared_token in [
            contract["canonical_contract_digest_short"],
            contract["registry_digest_short"],
            "NovinTech Store",
            "#111827",
            "#4F46E5",
            "#F9FAFB",
            "index.html",
            "products.html",
            "product-detail.html",
            "deals.html",
            "1536",
            "14",
            "32",
            "data-r4-icon",
        ]:
            self.assertIn(shared_token, fa, f"Token {shared_token!r} missing in FA")
            self.assertIn(shared_token, en, f"Token {shared_token!r} missing in EN")

    def test_six_industries_rtl_and_ltr_without_sample_leakage(self):
        leakage_tokens = ["ایران‌سوت", "ایران سوت", "Iran Suit", "iran-suit", "کت‌وشلوار"]
        for fx in SIX_INDUSTRY_FIXTURES:
            for locale, expected_dir in [("fa", "rtl"), ("en", "ltr")]:
                opts = {
                    "template_name": fx[f"template_name_{locale}"],
                    "industry": fx[f"industry_{locale}"],
                    "business_description": fx[f"business_desc_{locale}"],
                    "target_audience": fx[f"target_audience_{locale}"],
                    "store_identity": fx[f"store_identity_{locale}"],
                    "style": fx[f"style_{locale}"],
                    "color_preferences": fx["color_preferences"],
                    "typography_preferences": fx[f"typography_{locale}"],
                    "store_locale": locale,
                    "direction": expected_dir,
                    "pages": fx["pages"],
                    "requested_elements": fx["requested_elements"],
                    "requested_bindings": fx["requested_bindings"],
                }
                pkg = compile_instruction_package(
                    opts,
                    scope="private",
                    provider="universal",
                )
                contract = pkg["contract"]
                self.assertTrue(
                    contract["validation"]["valid"],
                    f"{fx['key']} ({locale}) not valid: {contract['validation']}",
                )
                self.assertEqual(contract["validation"]["counts_by_severity"]["BLOCKING_ERROR"], 0)
                self.assertEqual(contract["layer_2_store_brief"]["business_identity"]["direction"], expected_dir)

                brief = contract["layer_2_store_brief"]
                self.assertEqual(brief["scope"], "private")
                for name in ("business_description", "target_audience", "store_identity", "store_locale"):
                    self.assertEqual(brief["business_identity"][name], opts[name])
                for name in ("color_preferences", "typography_preferences"):
                    self.assertEqual(brief["design_system"][name], opts[name])
                self.assertEqual(brief["raw_pages_input"], opts["pages"])
                for name in ("requested_elements", "requested_bindings"):
                    self.assertEqual(brief["commercial_and_bindings"][name], opts[name])
                structured_contract = {key: value for key, value in contract.items() if key != "provenance"}
                for text in (pkg["instruction_fa"], pkg["instruction_en"]):
                    appendix = text.rsplit("```json\n", 1)[-1].removesuffix("\n```\n")
                    self.assertEqual(json.loads(appendix), structured_contract)
                    self.assertIn(contract["canonical_contract_digest_short"], text)
                    self.assertIn(contract["registry_digest_short"], text)

                    self.assertIn(fx[f"template_name_{locale}"], text)
                    self.assertIn(fx[f"industry_{locale}"], text)
                    self.assertIn(expected_dir, text.lower())
                    for page_entry in contract["layer_2_store_brief"]["page_inventory"]:
                        self.assertIn(page_entry["canonical_route"], text)
                        self.assertIn(page_entry["exact_html_filename"], text)

                    for leak in leakage_tokens:
                        self.assertNotIn(
                            leak,
                            text,
                            f"Hardcoded sample leakage {leak!r} found in {fx['key']} ({locale})",
                        )

    def test_instruction_language_store_locale_and_direction_are_independent(self):
        for scope in ("private", "platform"):
            for locale in ("fa", "en"):
                for direction in ("rtl", "ltr"):
                    with self.subTest(scope=scope, locale=locale, direction=direction):
                        options = {"store_locale": locale, "direction": direction}
                        fa = compile_instruction_package(options, scope=scope, instruction_language="fa")
                        en = compile_instruction_package(options, scope=scope, instruction_language="en")
                        self.assertTrue(fa["validation"]["valid"])
                        self.assertEqual(fa["contract"], en["contract"])
                        self.assertEqual(fa["review_summary"]["store_locale"], locale)
                        self.assertEqual(fa["review_summary"]["direction"], direction)
                        self.assertEqual(fa["review_summary"]["scope"], scope)
                        self.assertEqual(fa["instruction"], en["instruction_fa"])
                        self.assertEqual(en["instruction"], fa["instruction_en"])

    def test_diagnostics_at_and_above_display_cap(self):
        for count in (0, MAX_DIAGNOSTICS, MAX_DIAGNOSTICS + 1, 500):
            with self.subTest(diagnostic_count=count):
                upload = io.BytesIO()
                upload.name = "diagnostic-cap.zip"
                with zipfile.ZipFile(upload, "w", zipfile.ZIP_DEFLATED) as package:
                    package.writestr("index.html", (
                        '<!doctype html><html><head><title>Cap</title>'
                        '<link rel="stylesheet" href="assets/style.css"></head>'
                        '<body><main><h1>Cap</h1></main></body></html>'
                    ))
                    package.writestr("assets/style.css", "".join(
                        f'.sample-{i}:hover {{color:#123456;}}' for i in range(count)
                    ) or "h1 {color:#123456;}")
                upload.seek(0)
                report = analyze_html_package(upload)
                self.assertEqual(report["blocking_error_count"], 0)
                self.assertEqual(report["total_diagnostics_detected"], count)
                self.assertEqual(report["total_diagnostics_returned"], min(count, MAX_DIAGNOSTICS))
                self.assertEqual(report["diagnostics_dropped_count"], max(0, count - MAX_DIAGNOSTICS))
                self.assertEqual(sum(report["diagnostic_taxonomy_counts"].values()), count)
                expected = "UNVERIFIED" if count > MAX_DIAGNOSTICS else "READY_WITH_WARNINGS" if count else "READY"
                self.assertEqual(report["acceptance_outcome"], expected)

    def test_absolute_navigation_alias_uses_the_canonical_compiled_route(self):
        upload = io.BytesIO()
        upload.name = "navigation.zip"
        with zipfile.ZipFile(upload, "w") as package:
            package.writestr("index.html", (
                '<!doctype html><html><head><title>Home</title></head>'
                '<body><main><h1>Home</h1><a href="/ABOUT/index.html#info">About</a></main></body></html>'
            ))
            package.writestr("about.html", (
                '<!doctype html><html><head><title>About</title></head>'
                '<body><main><h1>About</h1></main></body></html>'
            ))
        upload.seek(0)
        from apps.storefront_builder.services.html_template_import import analyze_html_package_with_preview

        report, preview = analyze_html_package_with_preview(upload)
        self.assertEqual(report["acceptance_outcome"], "READY")
        self.assertTrue(any(
            node.get("props", {}).get("link", {}).get("value") == "/about#info"
            for region in preview["document"]["regions"].values() for node in region["nodes"].values()
        ))

    def test_duplicate_route_aliases_block_without_other_package_faults(self):
        source = b"<!doctype html><html><head><title>Test</title></head><body><main><h1>Test</h1></main></body></html>"
        for alias, canonical in (("about/index.html", "/about"), ("categories/index.html", "/collections")):
            with self.subTest(alias=alias):
                original = canonical.lstrip("/") + ".html"
                upload = io.BytesIO()
                upload.name = "aliases.zip"
                with zipfile.ZipFile(upload, "w") as package:
                    for name in ("index.html", original, alias):
                        package.writestr(name, source)
                upload.seek(0)
                report = analyze_html_package(upload)
                self.assertEqual(report["acceptance_outcome"], "CORRECTION_REQUIRED")
                self.assertFalse(report["convertible"])
                duplicates = [d for d in report["blocking_errors"] if d["code"] == "duplicate_canonical_route"]
                self.assertEqual(len(duplicates), 1)
                self.assertEqual(duplicates[0]["severity"], "BLOCKING_ERROR")
                self.assertEqual(duplicates[0]["requirement_id"], "PAGE-002")
                self.assertEqual(duplicates[0]["page"], canonical)
                self.assertEqual(duplicates[0]["source_files"], sorted([original, alias]))

    def test_master_vs_customer_scope_isolation(self):
        master_pkg = compile_instruction_package(
            {"template_name": "Master Kit", "industry": "Fashion"},
            scope="platform",
            lang="en",
        )
        customer_pkg = compile_instruction_package(
            {"template_name": "Customer Kit", "industry": "Fashion"},
            scope="private",
            lang="en",
        )
        self.assertEqual(master_pkg["contract"]["layer_2_store_brief"]["scope"], "platform")
        self.assertEqual(customer_pkg["contract"]["layer_2_store_brief"]["scope"], "private")
        self.assertIn("Master Studio", master_pkg["instruction_en"])
        self.assertIn("Customer Studio", customer_pkg["instruction_en"])
        self.assertNotEqual(
            master_pkg["contract"]["canonical_contract_digest"],
            customer_pkg["contract"]["canonical_contract_digest"],
        )

    def test_canonical_route_normalization_and_duplicate_route_blocking(self):
        for raw, expected in [
            ("/", "/"),
            ("/index.html", "/"),
            ("index.html", "/"),
            ("/about", "/about"),
            ("/about/", "/about"),
            ("about.html", "/about"),
            ("/about/index.html", "/about"),
            ("  /size-guide/  ", "/size-guide"),
        ]:
            route, note = normalize_canonical_route(raw)
            self.assertEqual(route, expected, f"Route mismatch for {raw!r}: got {route!r} (note={note!r})")

        # Duplicate routes (about.html + /about/index.html) MUST be blocked by pre-export validator
        dup_contract = compile_instruction_contract(
            {
                "template_name": "Dup Route Store",
                "industry": "Fashion",
                "pages": ["/", "about.html", "/about/index.html"],
            },
            lang="en",
        )
        self.assertFalse(dup_contract["validation"]["valid"])
        codes = {d["code"] for d in dup_contract["validation"]["diagnostics"]}
        self.assertIn("duplicate_canonical_route", codes)

        # Path traversal in pages MUST be blocked
        bad_contract = compile_instruction_contract(
            {
                "template_name": "Bad Route Store",
                "industry": "Fashion",
                "pages": ["/", "/../etc/passwd"],
            },
            lang="en",
        )
        self.assertFalse(bad_contract["validation"]["valid"])
        self.assertGreater(bad_contract["validation"]["counts_by_severity"]["BLOCKING_ERROR"], 0)

    def test_missing_optional_inputs_track_explicit_defaults(self):
        pkg = compile_instruction_package(
            {"template_name": "Minimal Store", "industry": "General Retail"},
            lang="fa",
        )
        contract = pkg["contract"]
        self.assertTrue(contract["validation"]["valid"])
        defaults = contract["layer_2_store_brief"]["defaults_applied"]
        self.assertIsInstance(defaults, list)
        self.assertGreater(len(defaults), 0)

    def test_invalid_elements_bindings_slots_and_security_blockers(self):
        # Unknown element & unknown binding -> blocking technical compatibility errors
        bad_tech = compile_instruction_contract(
            {
                "template_name": "Tech Error Store",
                "industry": "Electronics",
                "requested_elements": ["fake_component_abc"],
                "requested_bindings": ["unknown.binding.xyz"],
            },
            lang="en",
        )
        self.assertFalse(bad_tech["validation"]["valid"])
        codes = {d["code"] for d in bad_tech["validation"]["diagnostics"]}
        self.assertIn("invalid_element_id", codes)
        self.assertIn("invalid_binding_id", codes)

        # Security injection in custom instructions -> blocking security error
        bad_sec = compile_instruction_contract(
            {
                "template_name": "Sec Store",
                "industry": "Electronics",
                "extra_requirements": "Add <script>alert(1)</script> and javascript:void(0) links",
            },
            lang="en",
        )
        self.assertFalse(bad_sec["validation"]["valid"])
        sec_diags = [d for d in bad_sec["validation"]["diagnostics"] if d.get("requirement_id") == "SEC-001"]
        self.assertGreater(len(sec_diags), 0)

    def test_asset_path_and_format_validation(self):
        bad_assets = compile_instruction_contract(
            {
                "template_name": "Asset Error Store",
                "industry": "Fashion",
                "custom_assets": [
                    {"relative_path": "https://cdn.example.com/hero.jpg", "purpose": "hero"},
                    {"relative_path": "assets/images/logo.svg", "purpose": "logo"},
                    {"relative_path": "../secret.png", "purpose": "secret"},
                ],
            },
            lang="en",
        )
        self.assertFalse(bad_assets["validation"]["valid"])
        codes = {d["code"] for d in bad_assets["validation"]["diagnostics"]}
        self.assertIn("invalid_asset_path", codes)
        self.assertIn("unsupported_asset_format", codes)

    def test_registry_drift_and_version_integrity_detection(self):
        contract = compile_instruction_contract(
            {"template_name": "Drift Test", "industry": "Watches"},
            lang="en",
        )
        authoring_data = build_authoring_contract()
        expected_full_digest = contract["registry_digest"]
        expected_std_version = authoring_data["standard_version"]

        # Tamper registry digest
        tampered = json.loads(json.dumps(contract))
        tampered["registry_digest"] = "0" * 64
        val = validate_instruction_contract(
            tampered,
            expected_registry_digest=expected_full_digest,
            expected_standard_version=expected_std_version,
        )
        self.assertFalse(val["valid"])
        codes = {d["code"] for d in val["diagnostics"]}
        self.assertIn("stale_registry_digest", codes)

        # Tamper standard version
        tampered_v = json.loads(json.dumps(contract))
        tampered_v["standard_version"] = "0.0.1"
        val_v = validate_instruction_contract(
            tampered_v,
            expected_registry_digest=expected_full_digest,
            expected_standard_version=expected_std_version,
        )
        self.assertFalse(val_v["valid"])
        codes_v = {d["code"] for d in val_v["diagnostics"]}
        self.assertIn("contract_version_mismatch", codes_v)

    def test_model_adapter_invariance_across_all_providers(self):
        base_opts = {
            "template_name": "Adapter Parity Store",
            "industry": "Furniture",
            "pages": ["/", "/products", "/product", "/about"],
        }
        contract = compile_instruction_contract(base_opts, lang="en")
        rendered = {}
        for provider in SUPPORTED_PROVIDERS:
            out_en = render_instruction_from_contract(contract, lang="en", provider=provider)
            out_fa = render_instruction_from_contract(contract, lang="fa", provider=provider)
            rendered[provider] = (out_en, out_fa)
            self.assertIn(contract["canonical_contract_digest_short"], out_en)
            self.assertIn(contract["canonical_contract_digest_short"], out_fa)
            for req_id in EXPECTED_REQUIREMENT_IDS:
                self.assertIn(req_id, out_en)
                self.assertIn(req_id, out_fa)
        # Adapters are genuinely distinct thin headers while core digest is invariant
        self.assertNotEqual(rendered["gemini"][0], rendered["claude"][0])
        self.assertNotEqual(rendered["chatgpt"][0], rendered["developer"][0])

    def test_iran_suit_zip_permanent_regression_with_simulated_windows_webp(self):
        self.assertTrue(
            IRAN_SUIT_ZIP_PATH.exists(),
            f"Permanent Iran Suit fixture missing at {IRAN_SUIT_ZIP_PATH}",
        )
        zip_bytes = IRAN_SUIT_ZIP_PATH.read_bytes()
        actual_sha = hashlib.sha256(zip_bytes).hexdigest()
        self.assertEqual(actual_sha, IRAN_SUIT_EXPECTED_SHA256)

        # Simulate Windows where mimetypes.guess_type('*.webp') returns (None, None)
        real_guess = mimetypes.guess_type

        def _windows_guess_type(url, strict=True):
            if str(url).lower().endswith(".webp"):
                return (None, None)
            return real_guess(url, strict=strict)

        upload = io.BytesIO(zip_bytes)
        upload.name = "iran-suit-store-r4-v1.0.0.zip"
        with mock.patch("mimetypes.guess_type", side_effect=_windows_guess_type):
            report = analyze_html_package(upload)

        diags = report.get("diagnostics", [])
        # 1. Zero false WebP rejections even when OS mimetypes doesn't know .webp
        webp_errors = [
            d for d in diags
            if "webp" in str(d.get("message", "")).lower() and d.get("severity") == "error"
        ]
        self.assertEqual(webp_errors, [], f"False WebP errors returned: {webp_errors}")

        # 2. Zero false box-shadow unitless-0 rejections
        shadow_errors = [
            d for d in diags
            if "box-shadow" in str(d.get("message", "")).lower()
            and "0 4px 20px" in str(d.get("message", ""))
        ]
        self.assertEqual(shadow_errors, [], f"False box-shadow errors returned: {shadow_errors}")

        # 3. Real duplicate canonical routes (8 pairs: about.html + about/index.html etc.) MUST be detected
        dup_route_diags = [d for d in report["blocking_errors"] if d["code"] == "duplicate_canonical_route"]
        self.assertEqual(len(dup_route_diags), 8)

        # 4. Real contact.html nesting depth violation (native_depth > 14) MUST remain strictly enforced
        blocking = report.get("blocking_errors", [])
        depth_errors = [
            d for d in blocking
            if d.get("code") == "v4_node_limit"
            and d.get("source_file") == "contact.html"
            and d.get("actual_value") == 15
            and d.get("allowed_value") == 14
        ]
        self.assertGreaterEqual(len(depth_errors), 1, f"contact.html nesting limit not enforced: {blocking}")

        # 5. Truthful diagnostic totals past cap (120)
        self.assertTrue(report.get("diagnostics_truncated"))
        self.assertGreater(report.get("total_diagnostics_detected", 0), MAX_DIAGNOSTICS)
        self.assertGreater(report.get("diagnostics_dropped_count", 0), 0)
        self.assertNotEqual(report.get("acceptance_outcome"), "READY")
        self.assertEqual(
            report["total_diagnostics_detected"],
            report["total_diagnostics_returned"] + report["diagnostics_dropped_count"],
        )
        self.assertEqual(
            report["total_diagnostics_detected"], sum(report["diagnostic_taxonomy_counts"].values()),
        )
        self.assertEqual(report["blocking_error_count"], len(blocking))

    def test_importer_accepts_data_r4_icon_and_unitless_zero_box_shadow(self):
        html = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="utf-8">
  <title>Test Icon and Shadow</title>
  <link rel="stylesheet" href="assets/style.css">
</head>
<body>
  <main>
    <section class="card">
      <span data-r4-icon="shopping-bag" aria-hidden="true"></span>
      <h1>عنوان آزمایشی</h1>
    </section>
  </main>
</body>
</html>"""
        css = ".card { box-shadow: 0 4px 20px rgba(28, 25, 23, 0.05); padding: 16px; }\n"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("index.html", html)
            zf.writestr("assets/style.css", css)
        buf.seek(0)
        buf.name = "icon-shadow-test.zip"
        report = analyze_html_package(buf)
        self.assertEqual(report.get("blocking_errors"), [], f"Unexpected blocking errors: {report.get('blocking_errors')}")
        self.assertTrue(report.get("convertible"))
        # Zero unsupported box-shadow or icon warnings
        bad_diags = [
            d for d in report.get("diagnostics", [])
            if "box-shadow" in str(d.get("detail", "")).lower()
            or "data-r4-icon" in str(d.get("detail", "")).lower()
        ]
        self.assertEqual(bad_diags, [], f"Unexpected icon/shadow diagnostics: {bad_diags}")


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class InstructionBuilderApiContractTests(TestCase):
    """HTTP API tests for Master Studio Instruction Builder endpoints."""

    def setUp(self):
        User = get_user_model()
        slug = "ib-contract-owner"
        self.staff_user = User.objects.create_user(
            username=slug,
            email=f"{slug}@example.com",
            password="StaffPassword123!",
            is_staff=True,
            is_superuser=True,
        )
        self.store = Store.objects.create(
            name="IB Contract Owner Store",
            slug=slug,
            admin_subdomain=slug,
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=self.store,
            user=self.staff_user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.owner_client = Client(HTTP_HOST="platformadmins.rastisi.localhost")
        self.owner_client.force_login(self.staff_user)

    def test_post_instruction_builder_api_returns_canonical_contract_and_fa_en(self):
        payload = {
            "template_name": "فروشگاه قهوه تخصصی",
            "industry": "قهوه و نوشیدنی",
            "business_desc": "فروش دانه‌های قهوه تک‌خاستگاه",
            "pages": ["/", "/products", "/product", "/roast-guide"],
            "lang": "fa",
            "provider": "gemini",
        }
        resp = self.owner_client.post(
            "/template-factory/studio/master/instruction/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertIn("canonical_contract", data)
        self.assertIn("validation", data)
        self.assertIn("review_summary", data)
        self.assertIn("instruction_fa", data)
        self.assertIn("instruction_en", data)
        self.assertEqual(data["instruction"], data["instruction_fa"])
        self.assertEqual(
            data["contract_digest"],
            data["canonical_contract"]["canonical_contract_digest_short"],
        )
        self.assertEqual(data["registry_digest"], authoring_contract_digest()[:16])
        self.assertTrue(data["validation"]["valid"])

        # Attempting to spoof scope in POST body MUST be rejected with 403
        tenant_client = Client(HTTP_HOST=f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        tenant_client.force_login(self.staff_user)
        spoof_resp = tenant_client.post(
            "/admin-portal/storefront-builder/r4/v4/private/instruction/",
            data=json.dumps({**payload, "scope": "platform"}),
            content_type="application/json",
        )
        self.assertEqual(spoof_resp.status_code, 403)
        self.assertEqual(spoof_resp.json().get("error"), "scope_override_forbidden")

    def test_api_rejects_invalid_inputs_and_reports_legacy_defaults(self):
        url = "/template-factory/studio/master/instruction/"
        for field, value in (
            ("instruction_language", "de"), ("store_locale", "de"), ("direction", "auto"),
            ("pages", {"home": "/"}), ("requested_elements", [[]]), ("unmapped_name", "ignored"),
        ):
            with self.subTest(field=field):
                response = self.owner_client.post(url, {field: value}, content_type="application/json")
                self.assertEqual(response.status_code, 400)
        legacy = self.owner_client.post(url, {"lang": "en"}, content_type="application/json").json()
        self.assertEqual(legacy["instruction_language"], "en")
        self.assertEqual(legacy["store_locale"], "fa")
        self.assertEqual(legacy["direction"], "rtl")
        self.assertIn("store_locale", legacy["review_summary"]["defaults_applied"])
        self.assertIn("direction", legacy["review_summary"]["defaults_applied"])

        for payload, code in (
            ({"pages": ["/about"]}, "missing_homepage"),
            ({"pages": ["/", "/about", "/about/index.html"]}, "duplicate_canonical_route"),
            ({"requested_elements": ["unknown_fixture_node"]}, "invalid_element_id"),
            ({"requested_bindings": [{"binding_id": "rastisi.data.product.price", "node_type": "text"}]},
             "invalid_binding_node_combination"),
            ({"product_slots_count": "many"}, "invalid_product_slot_count"),
            ({"expected_registry_digest": "stale"}, "stale_registry_digest"),
            ({"expected_contract_schema_version": "2.0.0"}, "contract_schema_version_mismatch"),
        ):
            with self.subTest(code=code):
                response = self.owner_client.post(url, payload, content_type="application/json")
                self.assertEqual(response.status_code, 200)
                validation = response.json()["validation"]
                self.assertFalse(validation["valid"])
                self.assertIn(code, {item["code"] for item in validation["diagnostics"]})
                download = self.owner_client.post(url + "?download=json", payload, content_type="application/json")
                self.assertEqual(download.status_code, 422)

    def test_post_instruction_builder_api_download_json_contract(self):
        payload = {
            "template_name": "Chronos Watch Store",
            "industry": "Watches",
            "lang": "en",
            "download": "json",
        }
        resp = self.owner_client.post(
            "/template-factory/studio/master/instruction/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("application/json", resp["Content-Type"])
        contract = json.loads(resp.content.decode("utf-8"))
        self.assertEqual(contract["contract_schema_version"], CONTRACT_SCHEMA_VERSION)
        self.assertEqual(contract["registry_digest_short"], authoring_contract_digest()[:16])
        self.assertEqual(
            contract["layer_2_store_brief"]["business_identity"]["template_name"],
            "Chronos Watch Store",
        )
