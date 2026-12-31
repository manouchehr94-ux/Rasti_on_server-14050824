"""Isolated local Owner QA seeder for RS-HERO-001 & RS-HERO-002.

Safety guards (non-negotiable):
  - Refuses to run unless RASTISI_OWNER_QA_ISOLATED=1 is set.
  - Refuses to run unless the active Django DB engine is SQLite outside the repo.
  - Never creates or modifies a superuser (uses normal non-superuser Store OWNER
    membership: is_superuser=False, is_staff=True).
  - Re-running this script is idempotent and NEVER publishes an existing Draft.
"""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from io import BytesIO
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from apps.catalog.models import Brand, Category, Product, Vendor  # noqa: E402
from apps.content.models import FooterSettings, HeroSlide, MediaAsset  # noqa: E402
from apps.core.models import ShopSettings  # noqa: E402
from apps.storefront_builder.models import StorefrontLayout, StorefrontSection  # noqa: E402
from apps.storefront_builder.services import layout_service as svc  # noqa: E402
from apps.storefront_builder.services import live_hero_service as lhs  # noqa: E402
from apps.stores.models import Store, StoreDomain, StoreMembership  # noqa: E402

User = get_user_model()


def _assert_isolated_qa_environment() -> None:
    if os.environ.get("RASTISI_OWNER_QA_ISOLATED") != "1":
        raise SystemExit("REFUSED: RASTISI_OWNER_QA_ISOLATED=1 must be set (isolated QA only).")
    db_cfg = settings.DATABASES["default"]
    if db_cfg.get("ENGINE") != "django.db.backends.sqlite3":
        raise SystemExit(f"REFUSED: Owner QA seed only supports isolated SQLite, got {db_cfg.get('ENGINE')!r}.")
    db_name = str(db_cfg.get("NAME") or "")
    if not db_name or db_name == ":memory:":
        return
    resolved_db = Path(db_name).resolve()
    try:
        resolved_db.relative_to(REPO_ROOT.resolve())
        raise SystemExit(f"REFUSED: SQLite DB {resolved_db} is inside the repository directory.")
    except ValueError:
        pass


def _make_banner_png(
    name: str,
    size: tuple[int, int],
    bg: tuple[int, int, int],
    accent: tuple[int, int, int],
) -> SimpleUploadedFile:
    img = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([int(w * 0.04), int(h * 0.12), int(w * 0.96), int(h * 0.88)], outline=accent, width=6)
    draw.rectangle([int(w * 0.08), int(h * 0.22), int(w * 0.36), int(h * 0.78)], fill=accent)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@transaction.atomic
def seed_owner_qa() -> dict:
    _assert_isolated_qa_environment()

    port = os.environ.get("RASTISI_QA_PORT", "8099")
    host = "arflex-qa.rastisi.localhost"

    store, _ = Store.objects.get_or_create(
        slug="arflex-qa",
        defaults={
            "name": "فروشگاه آزمایشی آرفلکس",
            "admin_subdomain": "arflex-qa",
            "status": Store.Status.ACTIVE,
        },
    )
    if store.status != Store.Status.ACTIVE:
        store.status = Store.Status.ACTIVE
        store.save(update_fields=["status"])

    domain, _ = StoreDomain.objects.get_or_create(
        store=store,
        hostname=host,
        defaults={
            "is_primary": True,
            "verification_status": StoreDomain.VerificationStatus.VERIFIED,
            "verified_at": timezone.now(),
        },
    )
    if domain.verification_status != StoreDomain.VerificationStatus.VERIFIED or domain.verified_at is None:
        domain.verification_status = StoreDomain.VerificationStatus.VERIFIED
        domain.verified_at = timezone.now()
        domain.save(update_fields=["verification_status", "verified_at"])
    ShopSettings.provision_for(store)
    FooterSettings.provision_for(store)

    # Normal non-superuser Store OWNER (never creates/modifies a superuser)
    owner, created = User.objects.get_or_create(
        username="qa_merchant_owner",
        defaults={
            "email": "qa_merchant_owner@arflex-qa.local",
            "is_staff": True,
            "is_superuser": False,
            "is_active": True,
        },
    )
    if created:
        owner.set_password("QaMerchant12345!")
        owner.save()

    StoreMembership.objects.get_or_create(
        store=store,
        user=owner,
        defaults={
            "role": StoreMembership.Role.OWNER,
            "status": StoreMembership.MembershipStatus.ACTIVE,
            "accepted_at": timezone.now(),
        },
    )

    category, _ = Category.objects.get_or_create(
        store=store,
        slug="sports-health",
        defaults={"name": "ورزش و سلامت", "is_active": True},
    )

    brand_arflex, _ = Brand.objects.get_or_create(
        store=store,
        slug="arflex",
        defaults={"name": "آرفلکس", "is_active": True},
    )
    brand_bosch, _ = Brand.objects.get_or_create(
        store=store,
        slug="bosch",
        defaults={"name": "بوش", "is_active": True},
    )

    vendor, _ = Vendor.objects.get_or_create(
        store=store,
        slug="arflex-qa-vendor",
        defaults={"name": "تأمین‌کننده رسمی آرفلکس"},
    )
    Product.objects.get_or_create(
        store=store,
        slug="arflex-pro-supplement",
        defaults={
            "vendor": vendor,
            "name": "مکمل ورزشی آرفلکس مدل پرو",
            "sku": "ARF-QA-001",
            "brand": brand_arflex,
            "category": category,
            "price": Decimal("1850000"),
            "stock": 25,
        },
    )
    Product.objects.get_or_create(
        store=store,
        slug="arflex-ultra-shoes",
        defaults={
            "vendor": vendor,
            "name": "کفش تمرینی آرفلکس الترا",
            "sku": "ARF-QA-002",
            "brand": brand_arflex,
            "category": category,
            "price": Decimal("4200000"),
            "stock": 12,
        },
    )
    Product.objects.get_or_create(
        store=store,
        slug="bosch-gsr-drill",
        defaults={
            "vendor": vendor,
            "name": "دریل شارژی بوش مدل GSR",
            "sku": "BSH-QA-001",
            "brand": brand_bosch,
            "category": category,
            "price": Decimal("6900000"),
            "stock": 8,
        },
    )

    already_published = StorefrontLayout.objects.filter(
        store=store, published_version__isnull=False
    ).exists()

    draft = svc.get_or_create_draft(store, user=owner)
    hero_section = draft.sections.filter(section_key="hero_banner").order_by("order", "id").first()
    if hero_section is None:
        hero_section = StorefrontSection.objects.create(
            version=draft, section_key="hero_banner", order=0,
        )
    slider2_section = draft.sections.filter(section_key="image_slider").order_by("order", "id").first()
    if slider2_section is None:
        slider2_section = StorefrontSection.objects.create(
            version=draft, section_key="image_slider", order=10,
        )

    cs1 = lhs.get_or_create_content_set_locked(store, hero_section)
    if not cs1.slides.exists():
        a1_d = MediaAsset.objects.create(store=store, image=_make_banner_png("arflex-desktop.png", (1440, 560), (16, 42, 67), (242, 169, 0)))
        a1_m = MediaAsset.objects.create(store=store, image=_make_banner_png("arflex-mobile.png", (750, 820), (24, 58, 92), (242, 169, 0)))
        a2_d = MediaAsset.objects.create(store=store, image=_make_banner_png("bosch-desktop.png", (1440, 560), (20, 62, 52), (56, 189, 148)))
        a3_d = MediaAsset.objects.create(store=store, image=_make_banner_png("nolink-desktop.png", (1440, 560), (62, 34, 68), (212, 165, 255)))

        HeroSlide.objects.create(
            store=store, content_set=cs1,
            title="جشنواره برند آرفلکس",
            subtitle="کلیک مستقیم روی تصویر بدون دکمه CTA",
            desktop_asset=a1_d, mobile_asset=a1_m,
            destination_type="brand", destination_brand=brand_arflex,
            open_in_new_tab=False, show_button=False, button_label="",
            is_active=True, display_order=0,
        )
        HeroSlide.objects.create(
            store=store, content_set=cs1,
            title="محصولات منتخب بوش",
            subtitle="باز شدن در تب جدید با دکمه و کلیک تصویر",
            desktop_asset=a2_d,
            destination_type="brand", destination_brand=brand_bosch,
            open_in_new_tab=True, show_button=True, button_label="مشاهده محصولات بوش",
            is_active=True, display_order=1,
        )
        HeroSlide.objects.create(
            store=store, content_set=cs1,
            title="اسلاید اطلاع‌رسانی بدون لینک",
            subtitle="بدون مقصد — تصویر نباید قابل کلیک باشد",
            desktop_asset=a3_d,
            destination_type="none",
            open_in_new_tab=False, show_button=False, button_label="",
            is_active=True, display_order=2,
        )

    cs2 = lhs.get_or_create_content_set_locked(store, slider2_section)
    if not cs2.slides.exists():
        a4_d = MediaAsset.objects.create(store=store, image=_make_banner_png("slider2-desktop.png", (1440, 480), (74, 38, 22), (251, 146, 60)))
        HeroSlide.objects.create(
            store=store, content_set=cs2,
            title="اسلایدر مستقل دوم — ورزش و سلامت",
            subtitle="تغییر این اسلایدر نباید به اسلایدر اول سرایت کند",
            desktop_asset=a4_d,
            destination_type="category", destination_category=category,
            open_in_new_tab=False, show_button=False,
            is_active=True, display_order=0,
        )

    # Idempotency guard: only publish on initial seed; re-running NEVER publishes an existing Draft!
    if not already_published:
        published = svc.publish(store, user=owner)
    else:
        published = StorefrontLayout.objects.get(store=store).published_version

    pub_hero = published.sections.filter(section_key="hero_banner").order_by("order", "id").first()
    new_draft = svc.get_or_create_draft(store, user=owner)
    draft_hero = new_draft.sections.filter(section_key="hero_banner").order_by("order", "id").first()
    if not new_draft.sections.filter(section_key="trust_strip", settings__heading="UNPUBLISHED_DRAFT_SENTINEL").exists():
        StorefrontSection.objects.create(
            version=new_draft,
            section_key="trust_strip",
            order=99,
            settings={"heading": "UNPUBLISHED_DRAFT_SENTINEL"},
        )

    base_url = f"http://{host}:{port}"
    summary = {
        "store_slug": store.slug,
        "host": host,
        "base_url": base_url,
        "storefront_url": f"{base_url}/",
        "arflex_brand_url": f"{base_url}/products/?brand=arflex",
        "admin_login_url": f"{base_url}/admin-portal/login/",
        "hero_slides_admin_url": f"{base_url}/admin-portal/storefront-builder/sections/{draft_hero.pk}/media/hero-slides/",
        "published_hero_section_pk": pub_hero.pk if pub_hero else None,
        "draft_hero_section_pk": draft_hero.pk if draft_hero else None,
        "studio_url": f"{base_url}/admin-portal/storefront-builder/",
        "username": "qa_merchant_owner",
        "password": "QaMerchant12345!",
        "is_superuser": False,
        "role": "owner",
        "unpublished_draft_sentinel": "UNPUBLISHED_DRAFT_SENTINEL",
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    seed_owner_qa()
