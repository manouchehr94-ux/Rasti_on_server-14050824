from io import BytesIO
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from apps.storefront_builder.composition_schema import validate_composition
from apps.storefront_builder.services.html_template_import import (
    HtmlImportError,
    build_v4_document_from_html,
    read_html_package,
)
from apps.storefront_builder.services.v4_composition_import import convert_v4_template


class HtmlTemplateImportTests(SimpleTestCase):
    def _convert(self, html, files=None, html_path="index.html"):
        imported, warnings, count = build_v4_document_from_html(html, files, html_path)
        metadata, document = convert_v4_template(imported, import_image=lambda source, path: 77)
        validate_composition(document, asset_ids={77})
        return metadata, document, warnings, count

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

    def test_local_raster_asset_is_resolved_without_remote_fetch(self):
        html = """
        <!doctype html><html><head><title>تصویر</title></head>
        <body><main><img src="assets/hero.png" alt="تصویر اصلی"></main></body></html>
        """
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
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
            archive.writestr("site/assets/hero.png", b"\x89PNG\r\n\x1a\n")
            archive.writestr("site/styles.css", ".hero{color:#000000}")
        upload = SimpleUploadedFile("site.zip", buffer.getvalue())
        html, files, html_path = read_html_package(upload)
        self.assertIn("<main>OK</main>", html)
        self.assertEqual(html_path, "site/index.html")
        self.assertIn("site/assets/hero.png", files)
        self.assertIn("site/styles.css", files)

    def test_archive_path_traversal_is_rejected(self):
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("../outside.html", "<html><body>unsafe</body></html>")
        upload = SimpleUploadedFile("unsafe.zip", buffer.getvalue())
        with self.assertRaises(HtmlImportError) as raised:
            read_html_package(upload)
        self.assertEqual(raised.exception.code, "unsafe_archive_path")

    def test_excessive_dom_nodes_fail_instead_of_truncating(self):
        children = "".join(f"<p>item {index}</p>" for index in range(170))
        html = f"<!doctype html><html><body><main>{children}</main></body></html>"
        with self.assertRaises(HtmlImportError) as raised:
            build_v4_document_from_html(html)
        self.assertEqual(raised.exception.code, "html_structure_limit")
