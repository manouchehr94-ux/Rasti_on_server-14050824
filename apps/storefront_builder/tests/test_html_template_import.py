from io import BytesIO
import struct
import zipfile
import zlib

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from apps.storefront_builder.composition_schema import validate_composition
from apps.storefront_builder.services.html_template_import import (
    HtmlImportError,
    analyze_html_package,
    build_v4_document_from_html,
    build_v4_document_from_pages,
    read_html_package,
    read_html_package_pages,
)
from apps.storefront_builder.services.v4_composition_import import convert_v4_template


def make_valid_png_bytes(width=4, height=4, rgb=(120, 80, 220)):
    """Deterministic minimal valid PNG generator without external assets."""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    def chunk(tag, data):
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


FIXTURE_A_BASIC_STOREFRONT = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
  <title>قالب پایه فروشگاه راستیسی</title>
  <style>
    :root { --brand: #6d28d9; --surface: #f8fafc; }
    body { font-family: Vazirmatn, sans-serif; background-color: var(--surface); }
    .announcement { background-color: var(--brand); color: #ffffff; padding: 8px 16px; text-align: center; }
    .hero { display: flex; flex-direction: row; gap: 20px; padding: 24px; }
    .products { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }
  </style>
</head>
<body>
  <header>
    <div class="announcement"><p>ارسال رایگان برای سفارش‌های بالای ۲ میلیون تومان</p></div>
    <a class="store-logo" href="/">فروشگاه نمونه</a>
    <nav><a href="/">خانه</a><a href="/products">محصولات</a></nav>
  </header>
  <main>
    <section class="hero">
      <h1>مجموعه فصل جدید</h1>
      <p>کیفیت عالی با ارسال سریع</p>
      <a data-r4-element="button" href="/products">مشاهده محصولات</a>
    </section>
    <section class="products">
      <article class="product-card" data-product-slot="0">
        <div class="product-image"></div>
        <h3 class="product-title">کالای نمونه</h3>
        <span class="product-price">۱۵۰٬۰۰۰</span>
      </article>
    </section>
  </main>
  <footer><p>تمامی حقوق محفوظ است</p></footer>
</body>
</html>"""

FIXTURE_B_MODERN_RESPONSIVE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
  <title>قالب مدرن واکنش‌گرا</title>
  <style>
    :root { --primary: #0f172a; --accent: #ec4899; }
    body { font-family: Vazirmatn, sans-serif; }
    p { color: #999999; }
    .lead { color: #111111; font-size: 18px; }
    #special-lead { color: #222222; }
    .forced { color: #008000 !important; }
    .grid-wrap { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; border-radius: 12px; box-shadow: 0px 4px 12px #00000020; }
    .free-stage { position: relative; width: 100%; height: 320px; }
    .badge-abs { position: absolute; left: 24px; top: 16px; padding: 6px 12px; }
    @media (max-width: 768px) {
      .grid-wrap { grid-template-columns: repeat(2, 1fr); gap: 12px; }
    }
    @media (max-width: 480px) {
      .flex-row { flex-direction: column; }
    }
  </style>
</head>
<body>
  <header><a class="store-logo" href="/">برند مدرن</a></header>
  <main>
    <section class="flex-row" style="display:flex; flex-direction:row; gap:12px;">
      <p id="special-lead" class="lead forced" style="color:#ff0000;">متن دارای اولویت CSS</p>
      <img src="assets/banner.png" alt="بنر مدرن" style="object-fit:cover;">
      <svg data-icon="cart" viewBox="0 0 24 24"><path d="M0 0h24v24H0z"/></svg>
    </section>
    <section class="grid-wrap">
      <div class="free-stage"><span class="badge-abs">ویژه</span></div>
      <a data-r4-element="button" href="/products">خرید آنلاین</a>
    </section>
  </main>
  <footer><p>پاورقی مدرن</p></footer>
</body>
</html>"""

FIXTURE_C_COMMERCIAL = """<!doctype html>
<html lang="fa" dir="rtl">
<head><title>قالب فروشگاهی کامل</title></head>
<body>
  <header>
    <a class="store-logo" href="/">فروشگاه تجاری</a>
    <input type="search" placeholder="جستجوی محصول...">
    <div class="store-account">حساب کاربری</div>
    <div class="store-cart">سبد خرید</div>
  </header>
  <main>
    <article class="product-card" data-product-slot="0">
      <div data-r4-element="product_image"></div>
      <div data-r4-element="product_title"></div>
      <div data-r4-element="product_price"></div>
      <div data-r4-element="product_old_price"></div>
      <div data-r4-element="product_discount"></div>
      <div data-r4-element="product_stock"></div>
      <div data-r4-element="product_variants"></div>
      <button data-r4-element="add_to_cart">افزودن به سبد</button>
      <button data-r4-element="wishlist">علاقه‌مندی</button>
    </article>
  </main>
  <footer><p>فروشگاه راستیسی</p></footer>
</body>
</html>"""


class HtmlTemplateImportTests(SimpleTestCase):
    def _convert(self, html, files=None, html_path="index.html", product_slots=None):
        imported, warnings, count = build_v4_document_from_html(html, files, html_path)
        metadata, document = convert_v4_template(
            imported, import_image=lambda source, path: 77, product_slots=product_slots,
        )
        validate_composition(document, asset_ids={77})
        return metadata, document, warnings, count

    def test_contact_submission_requires_a_managed_content_page_link(self):
        from apps.storefront_builder.services.authoring_contract import build_correction_instruction

        html = """<!doctype html><html lang="en" dir="ltr"><body><main>
          <h1>Contact us</h1>
          <form action="/third-party-destination/"><label>Name <input name="name"></label>
            <textarea name="message"></textarea><button type="submit">Send</button></form>
          <form><input type="search" placeholder="Search"></form>
          <a href="/pages/support/">Open store support</a>
        </main></body></html>"""
        upload = SimpleUploadedFile("index.html", html.encode(), content_type="text/html")
        analysis = analyze_html_package(upload)
        issues = [row for row in analysis["diagnostics"] if row["code"] == "unsupported_form_submission"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["requirement_id"], "IMPORT-001")
        self.assertEqual(issues[0]["source_file"], "index.html")
        self.assertEqual(issues[0]["page"], "/")
        self.assertNotIn("third-party-destination", str(issues[0]))
        for lang in ("en", "fa"):
            correction = build_correction_instruction(analysis, lang=lang)
            self.assertIn("unsupported_form_submission", correction)
            self.assertIn("/pages/support/", correction)
        _, document, _, _ = self._convert(html)
        nodes = [node for region in document["regions"].values() for node in region["nodes"].values()]
        self.assertIn("search", {node["type"] for node in nodes})
        self.assertIn(
            {"kind": "internal_path", "value": "/pages/support/"},
            [node["props"].get("link") for node in nodes if node["type"] == "link"],
        )
        self.assertNotIn("third-party-destination", str(document))

        package = BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("index.html", "<html><body><main><h1>Store</h1></main></body></html>")
            archive.writestr("contact/index.html", html)
        nested = analyze_html_package(SimpleUploadedFile("support.zip", package.getvalue()))
        issues = [row for row in nested["diagnostics"] if row["code"] == "unsupported_form_submission"]
        self.assertEqual([(row["source_file"], row["page"], row["page_role"]) for row in issues],
                         [("contact/index.html", "/contact", "contact")])

    def test_semantic_html_becomes_native_r4_regions_and_nodes(self):
        html = """
        <!doctype html>
        <html lang="fa" dir="rtl">
          <head>
            <title>فروشگاه آزمایشی</title>
            <style>
              .hero { display:flex; flex-direction:row; gap:16px; background-color:#f5f5f5; }
              .cards { display:grid; grid-template-columns:repeat(3, 1fr); }
              .hero h1 { font-size:32px; color:#111111; }
            </style>
          </head>
          <body>
            <header><nav><a href="/">خانه</a></nav></header>
            <main>
              <section class="hero"><h1>فروشگاه من</h1><p>توضیحات کوتاه</p></section>
              <section class="cards"><article><h2>کالا اول</h2></article><article><h2>کالا دوم</h2></article></section>
            </main>
            <footer><p>تماس با ما</p></footer>
            <script>window.pwned = true;</script>
          </body>
        </html>
        """
        metadata, document, warnings, count = self._convert(html)

        self.assertEqual(metadata["name"], "فروشگاه آزمایشی")
        self.assertEqual(len(document["regions"]), 3)
        placements = {region["placement"] for region in document["regions"].values()}
        self.assertEqual(placements, {"shared_header", "shared_footer", "home_start"})
        all_nodes = {
            node["type"]: node
            for region in document["regions"].values()
            for node in region["nodes"].values()
        }
        self.assertIn("heading", all_nodes)
        self.assertIn("text", all_nodes)
        self.assertTrue(count >= 8)
        self.assertFalse(any("script" in str(item) for item in warnings))

    def test_fixture_a_basic_storefront_converts_and_binds_slot(self):
        metadata, document, _, _ = self._convert(FIXTURE_A_BASIC_STOREFRONT, product_slots={"0": 101})
        self.assertEqual(metadata["name"], "قالب پایه فروشگاه راستیسی")
        self.assertIn("design_system", document)
        self.assertEqual(document["design_system"]["colors"].get("brand"), "#6d28d9")
        self.assertEqual(document["design_system"]["typography"].get("body"), "vazirmatn")
        nodes = [
            node for region in document["regions"].values() for node in region["nodes"].values()
        ]
        self.assertTrue(any(n["type"] == "logo" for n in nodes))
        self.assertTrue(any(n.get("product_id") == 101 for n in nodes))

    def test_fixture_b_css_cascade_important_responsive_free_pos_and_svg_icon(self):
        png = make_valid_png_bytes()
        _, document, _, _ = self._convert(FIXTURE_B_MODERN_RESPONSIVE, files={"assets/banner.png": png})
        nodes = [
            node for region in document["regions"].values() for node in region["nodes"].values()
        ]
        # !important in stylesheet beats non-important inline style
        forced_text = next(n for n in nodes if n["type"] == "text" and "اولویت CSS" in n["props"]["text"])
        self.assertEqual(forced_text["style"]["foreground"], "#008000")
        # Responsive tablet override on grid
        grid_node = next(n for n in nodes if n.get("style", {}).get("grid_columns") == 4)
        self.assertEqual(grid_node["overrides"]["tablet"]["style"]["grid_columns"], 2)
        # Safe SVG data-icon mapped to native icon node
        icon_nodes = [n for n in nodes if n["type"] == "icon"]
        self.assertEqual(len(icon_nodes), 1)
        self.assertEqual(icon_nodes[0]["props"]["key"], "RS-0185")
        # Free positioning on absolute child
        abs_node = next(n for n in nodes if n["type"] == "text" and n["props"]["text"] == "ویژه")
        self.assertEqual(abs_node["style"]["x_px"], 24)
        self.assertEqual(abs_node["style"]["y_px"], 16)

    def test_fixture_c_commercial_elements_and_preflight_analysis(self):
        upload = SimpleUploadedFile("commercial.html", FIXTURE_C_COMMERCIAL.encode("utf-8"))
        analysis = analyze_html_package(upload)
        self.assertEqual(len(analysis["product_slots"]), 1)
        self.assertEqual(analysis["product_slots"][0]["slot"], 0)
        self.assertIn("product_price", analysis["product_slots"][0]["elements"])
        self.assertIn("product_variants", analysis["product_slots"][0]["elements"])
        self.assertIn("add_to_cart", analysis["product_slots"][0]["elements"])
        self.assertIn("wishlist", analysis["product_slots"][0]["elements"])

        _, document, _, _ = self._convert(FIXTURE_C_COMMERCIAL, product_slots={"0": 55})
        types = {node["type"] for r in document["regions"].values() for node in r["nodes"].values()}
        for required in ("logo", "search", "account", "cart", "product_image", "product_title",
                         "product_price", "product_old_price", "product_discount", "product_stock",
                         "product_variants", "add_to_cart", "wishlist"):
            self.assertIn(required, types)

    def test_fixture_d_multipage_zip_with_linked_css_and_shared_override_regions(self):
        buffer = BytesIO()
        png = make_valid_png_bytes()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("theme/styles.css", ":root{--accent:#2563eb;} .hero{padding:24px;}")
            archive.writestr("theme/assets/hero.png", png)
            archive.writestr(
                "theme/index.html",
                '<!doctype html><html dir="rtl"><head><title>خانه</title><link rel="stylesheet" href="styles.css"></head>'
                '<body><header><nav><a href="index.html">خانه</a><a href="products.html">محصولات</a><a href="about.html">درباره ما</a></nav></header>'
                '<main><section class="hero"><img src="assets/hero.png" alt="هیرو"><h1>خوش آمدید</h1></section></main>'
                '<footer><p>فوتر مشترک</p></footer></body></html>',
            )
            archive.writestr(
                "theme/products.html",
                '<!doctype html><html dir="rtl"><head><title>فهرست محصولات</title></head>'
                '<body><header><nav><a href="index.html">خانه</a></nav></header>'
                '<main><h1>همه محصولات</h1></main><footer><p>فوتر مشترک</p></footer></body></html>',
            )
            archive.writestr(
                "theme/about.html",
                '<!doctype html><html dir="rtl"><head><title>درباره ما</title></head>'
                '<body><header><p>هدر اختصاصی درباره ما</p></header>'
                '<main><p>داستان برند ما</p></main><footer><p>فوتر مشترک</p></footer></body></html>',
            )
        upload = SimpleUploadedFile("multi.zip", buffer.getvalue())
        pages_input, files, primary = read_html_package_pages(upload)
        self.assertEqual(len(pages_input), 3)
        imported, warnings, _, _ = build_v4_document_from_pages(pages_input, files, primary)
        metadata, document = convert_v4_template(imported, import_image=lambda source, path: 77)
        validate_composition(document, asset_ids={77})

        self.assertIn("/", document["pages"])
        self.assertIn("/products", document["pages"])
        self.assertTrue(document["pages"]["/products"].get("native_listing"))
        self.assertIn("/about", document["pages"])
        self.assertEqual(document["pages"]["/about"]["header"], "override")
        # Relative .html links resolved to internal routes
        links = [
            n["props"]["link"]["value"]
            for r in document["regions"].values()
            for n in r["nodes"].values()
            if n["type"] == "link"
        ]
        self.assertIn("/products", links)
        self.assertIn("/about", links)

    def test_fixture_e_hostile_uploads_rejected_and_sanitized(self):
        # 1. Duplicate archive path
        dup_buf = BytesIO()
        with zipfile.ZipFile(dup_buf, "w") as zf:
            zf.writestr("index.html", "<html><body>A</body></html>")
            zf.writestr("index.html", "<html><body>B</body></html>")
        with self.assertRaises(HtmlImportError) as raised:
            read_html_package(SimpleUploadedFile("dup.zip", dup_buf.getvalue()))
        self.assertEqual(raised.exception.code, "duplicate_archive_path")

        # 2. Malformed ZIP
        with self.assertRaises(HtmlImportError) as raised:
            read_html_package(SimpleUploadedFile("bad.zip", b"not-a-zip"))
        self.assertEqual(raised.exception.code, "invalid_zip")

        # 3. Path traversal
        trav_buf = BytesIO()
        with zipfile.ZipFile(trav_buf, "w") as zf:
            zf.writestr("../outside.html", "<html><body>unsafe</body></html>")
        with self.assertRaises(HtmlImportError) as raised:
            read_html_package(SimpleUploadedFile("unsafe.zip", trav_buf.getvalue()))
        self.assertEqual(raised.exception.code, "unsafe_archive_path")

        # 4. Unsafe SVG script & Django template syntax & javascript: URL
        hostile_html = """<!doctype html><html><body><main>
          <a href="javascript:alert(1)">کلیک</a>
          <p>{{ request.user.password }} {% load admin %}</p>
          <svg data-icon="cart"><script>alert(1)</script></svg>
          <button onclick="steal()">دکمه</button>
        </main></body></html>"""
        _, document, warnings, _ = self._convert(hostile_html)
        serialized = str(document)
        self.assertNotIn("javascript:", serialized)
        self.assertNotIn("{{", serialized)
        self.assertNotIn("{%", serialized)
        self.assertNotIn("onclick", serialized)
        self.assertNotIn("alert", serialized)
        codes = {w["code"] for w in warnings}
        self.assertIn("template_syntax_stripped", codes)
        self.assertIn("unsafe_svg_script_rejected", codes)
        self.assertIn("inline_event_handler_stripped", codes)

    def test_local_raster_asset_is_resolved_without_remote_fetch(self):
        html = """
        <!doctype html><html><head><title>تصویر</title></head>
        <body><main><img src="assets/hero.png" alt="تصویر اصلی"></main></body></html>
        """
        png = make_valid_png_bytes()
        metadata, document, warnings, _ = self._convert(html, {"assets/hero.png": png})
        image_nodes = [
            node for region in document["regions"].values()
            for node in region["nodes"].values() if node["type"] == "image"
        ]
        self.assertEqual(len(image_nodes), 1)
        self.assertEqual(image_nodes[0]["props"]["asset_id"], 77)
        self.assertFalse(any(item["code"] == "image_asset_missing" for item in warnings))

    def test_remote_images_are_not_fetched_or_embedded(self):
        html = """
        <!doctype html><html><body><main>
          <img src="https://example.invalid/hero.png" alt="Remote">
        </main></body></html>
        """
        _, document, warnings, _ = self._convert(html)
        image_nodes = [
            node for region in document["regions"].values()
            for node in region["nodes"].values() if node["type"] == "image"
        ]
        self.assertEqual(image_nodes, [])
        self.assertTrue(any(item["code"] == "remote_asset_not_imported" for item in warnings))

    def test_scripts_and_event_attributes_never_enter_the_native_document(self):
        html = """
        <!doctype html><html><body>
          <main><button onclick="alert(1)">خرید</button><script>alert(2)</script></main>
        </body></html>
        """
        _, document, warnings, _ = self._convert(html)
        serialized = str(document)
        self.assertNotIn("onclick", serialized)
        self.assertNotIn("alert", serialized)
        self.assertTrue(any(item["code"] == "button_action_requires_binding" for item in warnings))

    def test_zip_package_reads_index_html_and_relative_assets(self):
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("site/index.html", "<!doctype html><html><body><main>OK</main></body></html>")
            archive.writestr("site/assets/hero.png", make_valid_png_bytes())
            archive.writestr("site/styles.css", ".hero{color:#000000}")
        upload = SimpleUploadedFile("site.zip", buffer.getvalue())
        html, files, html_path = read_html_package(upload)
        self.assertIn("<main>OK</main>", html)
        self.assertEqual(html_path, "site/index.html")
        self.assertIn("site/assets/hero.png", files)
        self.assertIn("site/styles.css", files)

    def test_page_root_groups_excess_native_tracks_without_losing_content(self):
        from ..composition_schema import MAX_TRACKS
        from ..services.v4_composition_import import convert_v4_template

        for count in (MAX_TRACKS, MAX_TRACKS + 1, MAX_TRACKS ** 2 + 1):
            with self.subTest(count=count):
                expected = [f"Distinct item {i}" for i in range(count)]
                source = "<!doctype html><html><body><main>" + "".join(
                    f"<p>{label}</p>" for label in expected
                ) + "</main></body></html>"
                imported, diagnostics, _ = build_v4_document_from_html(source)
                _, document = convert_v4_template(imported)
                body = next(region for region in document["regions"].values()
                            if any(node["type"] == "text" for node in region["nodes"].values()))
                nodes = body["nodes"]

                def contents(node_id):
                    node = nodes[node_id]
                    if node["type"] == "text":
                        yield node["props"]["text"]
                    for child in node.get("children", ()):
                        yield from contents(child)

                self.assertEqual(list(contents(body["root"])), expected)
                self.assertEqual(
                    any(item["code"] == "large_sibling_grouped" for item in diagnostics),
                    count > MAX_TRACKS,
                )

    def test_excessive_dom_nodes_fail_instead_of_truncating(self):
        from ..services.html_template_import import MAX_HTML_NODES_PER_PAGE
        children = "".join(f"<p>item {index}</p>" for index in range(MAX_HTML_NODES_PER_PAGE + 10))
        html = f"<!doctype html><html><body><main>{children}</main></body></html>"
        with self.assertRaises(HtmlImportError) as raised:
            build_v4_document_from_html(html)
        self.assertEqual(raised.exception.code, "html_structure_limit")
