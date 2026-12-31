"""RS-HERO-001 & RS-HERO-002 — Test-First Reproduction Suite (RED before fix)."""

from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.catalog.models import Brand, Category, Product, Vendor
from apps.content.models import DestinationType, HeroSlide, MediaAsset
from apps.storefront_builder.models import StorefrontSection
from apps.storefront_builder.services import layout_service as svc
from apps.stores.models import Store, StoreMembership

User = get_user_model()
HOST = "rs-hero-repro.rastisi.localhost"


def _png(name="hero.png", color=(40, 120, 200)):
    buf = BytesIO()
    Image.new("RGB", (1200, 500), color).save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


class RSHeroReproductionTests(TestCase):
    """Reproduces RS-HERO-001 (clickable hero image without CTA) and
    RS-HERO-002 (immediate live hero slide publication without Studio Publish)."""

    def setUp(self):
        cache.clear()
        self.store = Store.objects.get(slug="akhlaghi")
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.user = User.objects.create_user(
            username="rs_hero_repro_owner",
            password="pass-word-1234",
            is_staff=True,
        )
        StoreMembership.objects.create(
            store=self.store,
            user=self.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.client = Client(HTTP_HOST=HOST)
        self.client.login(username="rs_hero_repro_owner", password="pass-word-1234")

        self.vendor = Vendor.objects.create(store=self.store, name="فروشنده تست", slug="vendor-rs-repro")
        self.category = Category.objects.create(store=self.store, name="دسته تست", slug="cat-rs-repro")
        self.brand_arflex = Brand.objects.create(store=self.store, name="آرفلکس", slug="arflex")
        self.product = Product.objects.create(
            store=self.store,
            vendor=self.vendor,
            category=self.category,
            brand=self.brand_arflex,
            name="محصول آرفلکس",
            slug="arflex-item-1",
            sku="ARF-001",
            price=Decimal("250000"),
            stock=5,
        )

        # Ensure a published layout with hero_banner exists, plus a fresh Draft
        draft = svc.get_or_create_draft(self.store, user=self.user)
        if not draft.sections.filter(section_key="hero_banner").exists():
            StorefrontSection.objects.create(version=draft, section_key="hero_banner", order=0, is_active=True)
        self.published = svc.publish(self.store, user=self.user)
        self.draft = svc.get_or_create_draft(self.store, user=self.user)
        self.draft_hero = self.draft.sections.filter(section_key="hero_banner").first()
        self.pub_hero = self.published.sections.filter(section_key="hero_banner").first()

    def test_rs_hero_001_image_is_clickable_to_brand_without_cta_button(self):
        """RS-HERO-001: Clicking hero slide image must navigate to brand destination
        even when show_button=False and button_label is empty."""
        asset = MediaAsset.objects.create(store=self.store, image=_png("arflex_slide.png"))
        HeroSlide.objects.create(
            store=self.store,
            section=self.pub_hero,
            title="اسلاید آرفلکس",
            desktop_asset=asset,
            destination_type=DestinationType.BRAND,
            destination_brand=self.brand_arflex,
            open_in_new_tab=True,
            show_button=False,
            button_label="",
            display_order=0,
        )

        resp = self.client.get(reverse("catalog:home"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        expected_href = reverse("catalog:product-list") + "?brand=arflex"
        self.assertIn(f'href="{expected_href}"', html)
        self.assertIn('target="_blank"', html)
        self.assertIn('rel="noopener noreferrer"', html)
        self.assertNotIn("hero-cta", html)

    def test_rs_hero_002_saving_hero_slide_updates_public_storefront_without_publish(self):
        """RS-HERO-002: Adding a hero slide via media manager must immediately appear
        on the public storefront without calling layout_service.publish(), while
        keeping unpublished Draft design changes isolated."""
        self.draft.header_config = {
            **(self.draft.header_config or {}),
            "announcement_text": "UNPUBLISHED_DRAFT_ONLY_BANNER",
        }
        self.draft.save(update_fields=["header_config"])

        pub_pk_before = self.published.pk
        pub_ver_before = self.published.version_number
        pub_at_before = self.published.published_at

        add_url = reverse(
            "dashboard:storefront-builder-section-media-add",
            kwargs={"pk": self.draft_hero.pk, "kind": "hero-slides"},
        )
        post_resp = self.client.post(
            add_url,
            {
                "title": "کمپین زنده آرفلکس",
                "subtitle": "",
                "button_label": "",
                "is_active": "on",
                "destination_type": DestinationType.BRAND,
                "destination_brand": str(self.brand_arflex.pk),
                "open_in_new_tab": "on",
                "desktop_image": _png("live_arflex.png", (10, 200, 90)),
            },
        )
        self.assertIn(post_resp.status_code, (200, 302))

        public_resp = self.client.get(reverse("catalog:home"))
        self.assertEqual(public_resp.status_code, 200)
        html = public_resp.content.decode("utf-8")

        expected_href = reverse("catalog:product-list") + "?brand=arflex"
        self.assertIn("کمپین زنده آرفلکس", html)
        self.assertIn(f'href="{expected_href}"', html)
        self.assertNotIn("UNPUBLISHED_DRAFT_ONLY_BANNER", html)

        self.published.refresh_from_db()
        self.assertEqual(self.published.pk, pub_pk_before)
        self.assertEqual(self.published.version_number, pub_ver_before)
        self.assertEqual(self.published.published_at, pub_at_before)
