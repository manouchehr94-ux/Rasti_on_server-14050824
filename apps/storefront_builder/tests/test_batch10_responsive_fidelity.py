"""Batch 10: Responsive Fidelity, Device-Scoped Overrides, Mobile Nav, and Commercial Preview tests."""

from __future__ import annotations

import io
import uuid
import zipfile
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings

from apps.catalog.models import Category, Product, Vendor
from apps.stores.models import Store
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..composition_schema import CompositionError, validate_composition
from ..services import ai_manifest_import, composition_commands, html_template_import
from ..templatetags.sfb_composition import composition_document_region


def _png_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (180, 140, 70)).save(buf, format="PNG")
    return buf.getvalue()


def _zip_from_files(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()


def _minimal_region_with_node(node_id: str, node: dict) -> tuple[str, dict]:
    region_id = str(uuid.uuid4())
    root_id = str(uuid.uuid4())
    cell_id = str(uuid.uuid4())
    return region_id, {
        "placement": "home_start",
                "root": root_id,
        "nodes": {
            root_id: {
                "type": "container",
                "layout": {"axis": "block", "tracks": [{"cell": cell_id, "weight": 10000}]},
                "children": [cell_id],
            },
            cell_id: {
                "type": "cell",
                "children": [node_id],
            },
            node_id: node,
        },
    }


def _minimal_composition_with_node(node_id: str, node: dict) -> dict:
    region_id, region = _minimal_region_with_node(node_id, node)
    return {
        "schema_version": 1,
        "regions": {
            region_id: region,
        },
    }


class Batch10ResponsiveFidelityTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name="Batch 10 Watch Store",
            slug="b10-unit-store",
            admin_subdomain="b10-unit-store",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        self.vendor = Vendor.objects.create(
            store=self.store,
            name="Batch 10 Vendor",
            slug="b10-unit-vendor",
        )
        self.category = Category.objects.create(
            store=self.store,
            name="کلاسیک",
            slug="classic",
            is_active=True,
        )

    def test_schema_accepts_white_space_object_fit_aspect_ratio_and_breakpoint_hidden(self):
        node_id = str(uuid.uuid4())
        comp = _minimal_composition_with_node(node_id, {
            "type": "image",
            "props": {"asset_id": 1, "alt": "watch"},
            "style": {
                "white_space": "normal",
                "object_fit": "cover",
                "aspect_ratio": "16/9",
            },
            "overrides": {
                "tablet": {"hidden": False, "style": {"aspect_ratio": "4/3"}},
                "mobile": {"hidden": True, "style": {"object_fit": "contain", "aspect_ratio": "auto"}},
            },
        })
        validate_composition(comp, asset_ids={1})
        region = next(iter(comp["regions"].values()))
        node = region["nodes"][node_id]
        self.assertEqual(node["style"]["white_space"], "normal")
        self.assertEqual(node["style"]["object_fit"], "cover")
        self.assertEqual(node["style"]["aspect_ratio"], "16/9")
        self.assertIs(node["overrides"]["mobile"]["hidden"], True)
        self.assertEqual(node["overrides"]["mobile"]["style"]["aspect_ratio"], "auto")

        bad = _minimal_composition_with_node(str(uuid.uuid4()), {
            "type": "image",
            "props": {"asset_id": 1, "alt": "bad"},
            "style": {"aspect_ratio": "16/9; color: red"},
        })
        with self.assertRaises(CompositionError):
            validate_composition(bad, asset_ids={1})

    def test_importer_preserves_responsive_media_visibility_partial_padding_categories_and_mobile_nav(self):
        html = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="utf-8">
  <title>خانه</title>
  <link rel="stylesheet" href="assets/style.css">
</head>
<body>
  <header>
    <div class="bar">
      <a class="logo" href="/">برند</a>
      <nav class="menu">
        <a href="/">خانه</a>
        <a href="/products">محصولات</a>
      </nav>
      <a href="/account/wishlist/" data-r4-element="wishlist">علاقه‌مندی‌ها</a>
    </div>
    <nav class="mnav" data-r4-element="mobile_nav" aria-label="منو">
      <a href="/">خانه</a>
      <a href="/products">محصولات</a>
    </nav>
  </header>
  <main>
    <section class="hero">
      <div class="hero-copy">
        <h1>عنوان اصلی واکنش‌گرا</h1>
        <p>توضیح کامل برای بررسی عدم بریدگی متن در موبایل</p>
        <a class="btn" href="/products">مشاهده مجموعه</a>
      </div>
      <img class="hero-img" src="assets/hero.png" alt="ساعت">
    </section>
    <section class="cats">
      <a class="cat-card" href="/products?category=classic">
        <img src="assets/cat.png" alt="کلاسیک">
        <span>ساعت کلاسیک</span>
      </a>
    </section>
    <section class="products">
      <div class="g3" data-r4-element="catalog_grid"></div>
    </section>
  </main>
  <footer><p>کپی‌رایت</p></footer>
</body>
</html>"""
        css = """
        .menu { display: flex; gap: 16px; }
        .mnav { display: none; }
        .hero { display: grid; grid-template-columns: 1fr 1fr; padding: 48px 64px; gap: 24px; }
        .hero h1 { font-size: 52px; white-space: normal; }
        .hero-img { object-fit: cover; aspect-ratio: 4/3; }
        .g3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 20px; }
        @media (max-width: 1024px) {
          .hero { grid-template-columns: 1fr; padding-left: 32px; padding-right: 32px; }
          .hero h1 { font-size: 40px; }
          .g3 { grid-template-columns: 1fr 1fr; }
        }
        @media (max-width: 640px) {
          .menu { display: none; }
          .mnav { display: flex; }
          .hero { padding-left: 16px; padding-right: 16px; }
          .hero h1 { font-size: 30px; }
          .g3 { grid-template-columns: 1fr 1fr; gap: 12px; }
        }
        """
        pkg = _zip_from_files({
            "index.html": html,
            "assets/style.css": css,
            "assets/hero.png": _png_bytes(),
            "assets/cat.png": _png_bytes(),
        })
        upload = SimpleUploadedFile("responsive.zip", pkg, content_type="application/zip")
        res, bundle = html_template_import.analyze_html_package_with_preview(upload)
        self.assertTrue(res["convertible"], res["blocking_errors"])
        comp = bundle["document"]
        validate_composition(comp, asset_ids=set(bundle["data_uri_assets"].keys()))

        all_nodes = []
        for region in comp.get("regions", {}).values():
            all_nodes.extend(region.get("nodes", {}).values())

        # 1. Hero H1 has Desktop=52, Tablet=40, Mobile=30
        h1 = next(n for n in all_nodes if n["type"] == "heading" and "عنوان اصلی" in n.get("props", {}).get("text", ""))
        self.assertEqual(h1["style"]["font_size_px"], 52)
        self.assertEqual(h1["overrides"]["tablet"]["style"]["font_size_px"], 40)
        self.assertEqual(h1["overrides"]["mobile"]["style"]["font_size_px"], 30)

        # 2. Hero section partial padding inheritance (top/bottom 48 preserved on tablet & mobile)
        hero = next(
            n for n in all_nodes
            if n["type"] == "container" and n.get("style", {}).get("padding_edges") == [48, 64, 48, 64]
        )
        self.assertEqual(hero["style"]["padding_edges"], [48, 64, 48, 64])
        self.assertEqual(hero["overrides"]["tablet"]["style"]["padding_edges"], [48, 32, 48, 32])
        self.assertEqual(hero["overrides"]["mobile"]["style"]["padding_edges"], [48, 16, 48, 16])

        # 3. Hero image preserves object_fit & aspect_ratio
        hero_img = next(n for n in all_nodes if n["type"] == "image" and n.get("props", {}).get("alt") == "ساعت")
        self.assertEqual(hero_img["style"].get("object_fit"), "cover")
        self.assertEqual(hero_img["style"].get("aspect_ratio"), "4/3")

        # 4. Header desktop menu hidden on mobile; mobile_nav hidden on base and visible on mobile with short label
        menu_node = next(n for n in all_nodes if n.get("overrides", {}).get("mobile", {}).get("hidden") is True and n["type"] == "container")
        self.assertFalse(menu_node.get("hidden", False))
        self.assertTrue(menu_node.get("overrides", {}).get("mobile", {}).get("hidden"))

        mnav_node = next(n for n in all_nodes if n["type"] == "mobile_nav")
        self.assertTrue(mnav_node.get("hidden", False))
        self.assertIs(mnav_node.get("overrides", {}).get("mobile", {}).get("hidden"), False)
        self.assertEqual(mnav_node["props"].get("label"), "منو")

        # 5. Header wishlist link without product_slot stays a navigation link, not unbound wishlist widget
        wishlist_links = [n for n in all_nodes if n["type"] == "link" and "علاقه‌مندی‌ها" in n.get("props", {}).get("text", "")]
        self.assertEqual(len(wishlist_links), 1)

        # 6. Category card <a><img><span>...</span></a> preserves its image
        cat_imgs = [n for n in all_nodes if n["type"] == "image" and n.get("props", {}).get("alt") == "کلاسیک"]
        self.assertEqual(len(cat_imgs), 1)

        # 7. catalog_grid preserves responsive grid_columns (base 3, tablet 2, mobile 2)
        cg = next(n for n in all_nodes if n["type"] == "catalog_grid")
        self.assertEqual(cg["props"].get("columns"), 3)
        self.assertEqual(cg["overrides"]["tablet"]["style"].get("grid_columns"), 2)
        self.assertEqual(cg["overrides"]["mobile"]["style"].get("grid_columns"), 2)

    def test_device_scoped_update_preserves_other_breakpoints_and_resets_cleanly(self):
        node_id = str(uuid.uuid4())
        _, region = _minimal_region_with_node(node_id, {
            "type": "heading",
            "props": {"text": "عنوان", "level": 1},
            "style": {"font_size_px": 48},
            "overrides": {
                "tablet": {"style": {"font_size_px": 36}},
                "mobile": {"style": {"font_size_px": 28}},
            },
        })
        # Edit mobile font_size_px, white_space, and mobile hidden -> tablet & base untouched
        composition_commands._update(region, {
            "node_id": node_id,
            "breakpoint": "mobile",
            "style": {"font_size_px": 24, "white_space": "normal"},
            "hidden": True,
        })
        node = region["nodes"][node_id]
        self.assertEqual(node["style"]["font_size_px"], 48)
        self.assertEqual(node["overrides"]["tablet"]["style"]["font_size_px"], 36)
        self.assertEqual(node["overrides"]["mobile"]["style"]["font_size_px"], 24)
        self.assertEqual(node["overrides"]["mobile"]["style"]["white_space"], "normal")
        self.assertIs(node["overrides"]["mobile"]["hidden"], True)

        # Reset mobile override -> mobile cleared, tablet & base still intact
        composition_commands._update(region, {
            "node_id": node_id,
            "breakpoint": "mobile",
            "reset_all": True,
        })
        self.assertEqual(node["style"]["font_size_px"], 48)
        self.assertEqual(node["overrides"]["tablet"]["style"]["font_size_px"], 36)
        self.assertNotIn("mobile", node.get("overrides", {}))

    @override_settings(RASTISI_R4_COMPOSITION_ENABLED=True)
    def test_catalog_grid_distinguishes_real_store_products_from_design_samples(self):
        comp = _minimal_composition_with_node(str(uuid.uuid4()), {
            "type": "catalog_grid",
            "props": {"columns": 3},
            "style": {"grid_columns": 3},
            "overrides": {"mobile": {"style": {"grid_columns": 2}}},
        })
        rf = RequestFactory()
        req = rf.get("/")
        req.store = self.store
        from django.template import Context
        base_ctx = Context({"request": req, "store": self.store, "composition_page_path": "/"})

        # 1. Empty store -> renders design-time sample cards explicitly marked as design-sample
        empty_html = str(composition_document_region(base_ctx, self.store, comp, "draft", "home_start"))
        self.assertIn('data-catalog-source="design-sample"', empty_html)
        self.assertIn('data-design-sample="true"', empty_html)

        # 2. Store with real active product -> renders real isolated store product in store-preview mode
        Product.objects.create(
            store=self.store,
            vendor=self.vendor,
            category=self.category,
            name="ساعت کلاسیک تست",
            slug="classic-test-watch",
            sku="B10-UNIT-01",
            price=Decimal("18500000"),
            stock=5,
            status=Product.Status.ACTIVE,
        )
        live_html = str(composition_document_region(base_ctx, self.store, comp, "draft", "home_start"))
        self.assertIn('data-catalog-source="store-preview"', live_html)
        self.assertIn("ساعت کلاسیک تست", live_html)
        self.assertNotIn('data-design-sample="true"', live_html)

    def test_preservation_counts_match_batch10_requirements(self):
        snapshot = ai_manifest_import.build_capability_snapshot_v02()
        counts = snapshot["counts"]
        self.assertEqual(counts["registered_storefront_templates"], 69)
        self.assertEqual(counts["registered_storefront_template_versions"], 104)
        self.assertEqual(counts["registered_sections"], 40)
        self.assertEqual(counts["row_container_presets"], 9)
        self.assertEqual(counts["premium_v3_icons"], 335)
        self.assertEqual(counts["commercial_components"], 31)
