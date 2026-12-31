"""Owner Q8 regressions, without browser or mutable production fixtures."""
from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase
from apps.catalog.models import ProductImage
from apps.dashboard import navigation
from apps.storefront_builder import upload_frames

class Q8VisualQARepairTests(SimpleTestCase):
    def test_thumbnail_legacy_and_empty(self):
        image = ProductImage(image="products/legacy.jpg")
        self.assertEqual(image.display_thumbnail_url, image.image.url)
        image.thumbnail = "products/thumb.jpg"
        self.assertEqual(image.display_thumbnail_url, image.thumbnail.url)
        self.assertEqual(ProductImage().display_thumbnail_url, "")

    def test_kind_routes(self):
        from apps.dashboard.tests.test_admin_navigation import _all_flags
        for kind, expected in (("banners", "section-media"), ("hero-slides", "sliders"), ("story-items", "section-media")):
            nav = navigation.build_navigation(_all_flags(), "storefront-builder-section-media-edit-stable", media_kind=kind)
            self.assertEqual(nav.active_tab.key, expected)

    def test_single_banner_frame_is_actual_image_slot_not_section_height(self):
        section = SimpleNamespace(section_key="single_banner", settings={"design": {"image_fit": "cover"}})
        for mobile, width, viewport, expected in ((False, 1165, 1440, 276), (True, 340, 390, 236)):
            frames = upload_frames._banner_frames([section], mobile=mobile)
            self.assertEqual(frames[0]["preview_layout"], "single_banner_image")
            self.assertTrue(frames[0]["fit_explicit"])
            side = {"section_w": width, "viewport": viewport, "h": 700, "exact": True}
            placement = {"desktop":side, "tablet":side, "phone":side, "fit_explicit":True, "name":"banner", "layout_label":"test"}
            with patch("apps.storefront_builder.upload_placement.resolve_placement", return_value=placement):
                frame = upload_frames._augment_with_placement(frames, "banner_mobile" if mobile else "banner_desktop", section)[0]
            self.assertEqual(frame["w_px"], expected)
            self.assertAlmostEqual(frame["ratio"], 16/9, places=3)
            self.assertLess(frame["h_px"], 200)
