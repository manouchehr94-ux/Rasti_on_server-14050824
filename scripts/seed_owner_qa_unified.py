"""Deterministic, idempotent Owner QA seed for Unified RS-HERO + Responsive Media.

Rules enforced:
- Refuses to run unless ``RASTISI_OWNER_QA_ISOLATED=1`` is set (protects real DBs).
- Creates a non-superuser store manager (``is_superuser=False``, ``role=owner``).
- Seeds TWO independent published Hero sliders (with distinct stable_ids) plus
  non-solid marked test images (borders, corner markers, circle/square, DESKTOP/MOBILE text)
  so crop/aspect/device switching are visually verifiable.
- Re-run safe: never publishes an unrelated Draft on subsequent runs.
"""

from __future__ import annotations

import io
import json
import os
import sys

from pathlib import Path

MARKER_FILENAME = ".rastisi_owner_qa_marker"
MARKER_TOKEN = "RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1"
EXPECTED_DB_NAME = "qa_isolated.sqlite3"


class IsolatedQAGuardError(RuntimeError):
    """Raised when the isolated Owner QA runtime guard fails closed."""


def _assert_no_symlink_in_path_or_parents(raw_path: Path, label: str) -> None:
    """Q4-04: Inspect raw/un-resolved path AND every parent component BEFORE .resolve()
    so symlinks/junctions/reparse points on the leaf or any ancestor directory are rejected."""
    abs_unnormalized = Path(os.path.abspath(str(raw_path)))
    for candidate in (abs_unnormalized, *abs_unnormalized.parents):
        if candidate.is_symlink() or os.path.islink(str(candidate)):
            raise IsolatedQAGuardError(
                f"REFUSED: symlink/reparse point detected in {label}: {candidate}"
            )
        try:
            st = os.lstat(str(candidate))
            # Windows reparse point attribute (0x0400) when available
            if getattr(st, "st_file_attributes", 0) & 0x0400:
                raise IsolatedQAGuardError(
                    f"REFUSED: reparse point detected in {label}: {candidate}"
                )
        except FileNotFoundError:
            continue


def assert_isolated_qa_runtime(db_cfg: dict, media_root, private_media_root, *, env=None) -> Path:
    """Q4-03 / Q4-04: Fail-closed isolated QA guard.

    Verifies BEFORE any DB or media mutation:
    1. RASTISI_OWNER_QA_ISOLATED=1
    2. SQLite engine with exact filename ``qa_isolated.sqlite3``
    3. Raw path + every parent component of DB, sidecars (wal/shm/journal), marker,
       MEDIA_ROOT, and PRIVATE_MEDIA_ROOT contain ZERO symlinks/reparse points (checked BEFORE resolve)
    4. Canonical QA root contains a regular, non-symlink ``.rastisi_owner_qa_marker`` whose
       UTF-8 (with or without BOM, CRLF or LF) content matches ``MARKER_TOKEN`` strictly
    5. DB, MEDIA_ROOT, and PRIVATE_MEDIA_ROOT are all strict children inside the canonical QA root.
    """
    active_env = os.environ if env is None else env
    if active_env.get("RASTISI_OWNER_QA_ISOLATED") != "1":
        raise IsolatedQAGuardError(
            "REFUSED: set RASTISI_OWNER_QA_ISOLATED=1 via scripts/owner_qa_unified_integration.ps1"
        )
    if not isinstance(db_cfg, dict) or db_cfg.get("ENGINE") != "django.db.backends.sqlite3":
        raise IsolatedQAGuardError(
            "REFUSED: seed_owner_qa_unified.py only runs against isolated SQLite QA DB."
        )
    raw_db_str = str(db_cfg.get("NAME", "") or "").strip()
    if not raw_db_str or raw_db_str == ":memory:":
        raise IsolatedQAGuardError("REFUSED: isolated QA DB path is missing or in-memory.")

    raw_db_path = Path(raw_db_str)
    if raw_db_path.name != EXPECTED_DB_NAME:
        raise IsolatedQAGuardError(
            f"REFUSED: isolated QA DB filename must be '{EXPECTED_DB_NAME}', got '{raw_db_path.name}'."
        )

    _assert_no_symlink_in_path_or_parents(raw_db_path, "DB path")
    raw_qa_root = Path(os.path.abspath(str(raw_db_path))).parent
    qa_root = raw_qa_root.resolve()
    resolved_db = raw_db_path.resolve(strict=False)
    if resolved_db.name != EXPECTED_DB_NAME or resolved_db.parent != qa_root:
        raise IsolatedQAGuardError(
            f"REFUSED: DB path '{resolved_db}' is not a direct child of canonical QA root '{qa_root}'."
        )

    # Check SQLite WAL/SHM/journal sidecars if present
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(raw_db_path) + suffix)
        _assert_no_symlink_in_path_or_parents(sidecar, f"SQLite sidecar ({suffix})")

    # Check ownership marker (accept UTF-8 with or without BOM, CRLF or LF, exact strict token)
    raw_marker = raw_qa_root / MARKER_FILENAME
    _assert_no_symlink_in_path_or_parents(raw_marker, "QA ownership marker")
    if not raw_marker.is_file():
        raise IsolatedQAGuardError(
            "REFUSED: isolated QA ownership marker missing or invalid for DB directory."
        )
    try:
        marker_text = raw_marker.read_bytes().decode("utf-8-sig").rstrip("\r\n")
    except Exception as exc:
        raise IsolatedQAGuardError(
            f"REFUSED: isolated QA ownership marker could not be decoded as UTF-8: {exc}"
        )
    if marker_text != MARKER_TOKEN:
        raise IsolatedQAGuardError(
            "REFUSED: isolated QA ownership marker content mismatch."
        )

    # Enforce strict containment of MEDIA_ROOT and PRIVATE_MEDIA_ROOT inside canonical qa_root
    for label, raw_val in (("MEDIA_ROOT", media_root), ("PRIVATE_MEDIA_ROOT", private_media_root)):
        raw_str = str(raw_val or "").strip()
        if not raw_str:
            raise IsolatedQAGuardError(f"REFUSED: {label} is empty.")
        raw_p = Path(raw_str)
        _assert_no_symlink_in_path_or_parents(raw_p, label)
        resolved_p = raw_p.resolve(strict=False)
        try:
            rel = resolved_p.relative_to(qa_root)
        except ValueError:
            raise IsolatedQAGuardError(
                f"REFUSED: {label} '{resolved_p}' resolves outside canonical QA root '{qa_root}'."
            )
        if str(rel) in ("", "."):
            raise IsolatedQAGuardError(
                f"REFUSED: {label} must be a dedicated subdirectory inside QA root '{qa_root}'."
            )
    return qa_root


def _bootstrap_and_guard_cli() -> None:
    if os.environ.get("RASTISI_OWNER_QA_ISOLATED") != "1":
        sys.stderr.write("REFUSED: set RASTISI_OWNER_QA_ISOLATED=1 via scripts/owner_qa_unified_integration.ps1\n")
        sys.exit(2)
    repo_root = str(Path(__file__).resolve().parents[1])
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
    import django
    django.setup()
    from django.conf import settings as _qa_settings
    try:
        assert_isolated_qa_runtime(
            _qa_settings.DATABASES["default"],
            _qa_settings.MEDIA_ROOT,
            _qa_settings.PRIVATE_MEDIA_ROOT,
        )
    except IsolatedQAGuardError as exc:
        sys.stderr.write(f"{exc}\n")
        sys.exit(2)


def _ensure_models_loaded():
    global get_user_model, transaction, ContentFile, Image, ImageDraw
    global BlogPost, Brand, Category, Product, ProductImage, Vendor
    global FooterSettings, HeroSlide, PromotionalBanner, StoryRailItem
    global StorefrontLayout, StorefrontSection, layout_service, live_hero_service
    global timezone, ShopSettings, Store, StoreDomain, StoreMembership
    global generate_unique_platform_code, User
    from django.contrib.auth import get_user_model
    from django.db import transaction
    from django.core.files.base import ContentFile
    from PIL import Image, ImageDraw
    from apps.blog.models import BlogPost
    from apps.catalog.models import Brand, Category, Product, ProductImage, Vendor
    from apps.content.models import FooterSettings, HeroSlide, PromotionalBanner, StoryRailItem
    from apps.storefront_builder.models import StorefrontLayout, StorefrontSection
    from apps.storefront_builder.services import layout_service, live_hero_service
    from django.utils import timezone
    from apps.core.models import ShopSettings
    from apps.stores.models import Store, StoreDomain, StoreMembership
    from apps.stores.services.platform_code_service import generate_unique_platform_code
    User = get_user_model()


if __name__ == "__main__":
    _bootstrap_and_guard_cli()
    _ensure_models_loaded()


def _make_marked_png(width: int, height: int, bg_rgb: tuple, label: str) -> bytes:
    """Create a non-solid marked PNG with border frame, corner squares, center circle, and label."""
    img = Image.new("RGB", (width, height), bg_rgb)
    draw = ImageDraw.Draw(img)
    draw.rectangle([2, 2, width - 3, height - 3], outline=(255, 255, 255), width=6)
    draw.rectangle([10, 10, width - 11, height - 11], outline=(20, 20, 20), width=3)
    cs = max(24, min(width, height) // 10)
    for (x0, y0) in ((16, 16), (width - 16 - cs, 16), (16, height - 16 - cs), (width - 16 - cs, height - 16 - cs)):
        draw.rectangle([x0, y0, x0 + cs, y0 + cs], fill=(250, 204, 21), outline=(15, 23, 42), width=3)
    r = max(30, min(width, height) // 5)
    cx, cy = width // 2, height // 2
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255), width=5)
    draw.text((cx - r + 12, cy - 8), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _ensure_section(page, section_key: str, *, order: int, settings: dict) -> tuple[StorefrontSection, bool]:
    existing = StorefrontSection.objects.filter(page=page, section_key=section_key).order_by("order", "id").first()
    if existing is not None:
        return existing, False
    sec = StorefrontSection.objects.create(
        page=page, section_key=section_key, order=order, is_active=True, settings=settings,
    )
    return sec, True


def _seed_banner_media(store, sec: StorefrontSection, *, prefix: str, count: int = 1) -> None:
    for b_idx in range(1, count + 1):
        banner = PromotionalBanner(
            store=store,
            section=sec,
            title=f"بنر {prefix} #{b_idx}",
            description="بنر نمونه آماده برای بررسی واکنش‌گرا",
            destination_type="none",
            display_order=b_idx,
            is_active=True,
        )
        banner.desktop_image.save(
            f"qa_{sec.section_key}_{b_idx}_desktop.png",
            ContentFile(_make_marked_png(1400, 480, (29, 78, 216), f"{sec.section_key.upper()} D-{b_idx}")),
            save=False,
        )
        banner.mobile_image.save(
            f"qa_{sec.section_key}_{b_idx}_mobile.png",
            ContentFile(_make_marked_png(800, 600, (180, 83, 9), f"{sec.section_key.upper()} M-{b_idx}")),
            save=False,
        )
        banner.full_clean()
        banner.save()


def _seed_story_media(store, sec: StorefrontSection) -> None:
    for st_idx in (1, 2):
        st = StoryRailItem(
            store=store,
            section=sec,
            title=f"استوری نمونه {st_idx}",
            destination_type="none",
            display_order=st_idx,
            is_active=True,
        )
        st.image.save(
            f"qa_story_{st_idx}.png",
            ContentFile(_make_marked_png(600, 600, (190, 24, 93) if st_idx == 1 else (4, 120, 87), f"STORY-{st_idx}")),
            save=False,
        )
        st.full_clean()
        st.save()


def _seed_slider_media(store, sec: StorefrontSection, idx: int) -> None:
    with transaction.atomic():
        cset = live_hero_service.get_or_create_content_set_locked(store, sec)
    d_bytes = _make_marked_png(1600, 640, (30, 64, 175) if idx == 1 else (15, 118, 110), f"DESKTOP SLIDER-{idx}")
    m_bytes = _make_marked_png(780, 650, (180, 83, 9) if idx == 1 else (126, 34, 206), f"MOBILE SLIDER-{idx}")
    slide = HeroSlide(
        store=store,
        content_set=cset,
        title=f"اسلاید نمونه {idx}",
        subtitle="تصویر نشان‌دار برای بررسی بدون برش ناخواسته",
        destination_type="none",
        show_button=False,
        button_label="",
        display_order=1,
        is_active=True,
    )
    slide.desktop_image.save(f"qa_slider_{idx}_desktop.png", ContentFile(d_bytes), save=False)
    slide.mobile_image.save(f"qa_slider_{idx}_mobile.png", ContentFile(m_bytes), save=False)
    slide.full_clean()
    slide.save()


def _detect_legacy_button_slides(store) -> list[int]:
    return list(
        HeroSlide.objects.filter(
            store=store, show_button=True, destination_type="none",
        ).order_by("pk").values_list("pk", flat=True)
    )


def _emit_info(host: str, port: str, store, *, seed_action: str, repaired_legacy_slides: list[int], added_samples: list[str]) -> None:
    layout = StorefrontLayout.objects.filter(store=store).select_related("published_version", "draft_version").first()
    slider_count = 0
    if layout and layout.published_version:
        pub_home = layout.published_version.pages.filter(page_type="home").first()
        if pub_home:
            slider_count = StorefrontSection.objects.filter(
                page=pub_home, section_key__in=("hero_banner", "image_slider"),
            ).count()
    info = {
        "storefront_url": f"http://{host}:{port}/",
        "admin_login_url": f"http://{host}:{port}/admin-portal/login/",
        "studio_v4_url": f"http://{host}:{port}/admin-portal/storefront-builder/r4/v4/",
        "sliders_hub_url": f"http://{host}:{port}/admin-portal/storefront-builder/sliders/",
        "media_hub_url": f"http://{host}:{port}/admin-portal/storefront-builder/media/",
        "history_url": f"http://{host}:{port}/admin-portal/storefront-builder/history/",
        "username": "qa_merchant_owner",
        "password": "QaMerchant12345!",
        "slider_count": slider_count,
        "seed_action": seed_action,
        "added_samples": added_samples,
        "legacy_button_warnings": _detect_legacy_button_slides(store),
        "repaired_legacy_slides": repaired_legacy_slides,
    }
    print(json.dumps(info, ensure_ascii=False))
    return info


def main(argv=None):
    import argparse
    _ensure_models_loaded()

    parser = argparse.ArgumentParser(description="RastiSi non-destructive isolated Owner QA seeder")
    parser.add_argument(
        "--seed-missing-samples",
        action="store_true",
        help="Explicitly add missing QA sample sections (single_banner, multi_banner, story_rail, linked_image, draft-only sample) into Draft without overwriting existing owner content or publishing Draft.",
    )
    parser.add_argument(
        "--repair-legacy-slides",
        action="store_true",
        help="Explicitly repair legacy HeroSlide records with show_button=True and destination_type=none by setting show_button=False.",
    )
    args = parser.parse_args(argv)

    port = os.environ.get("RASTISI_QA_PORT", "8023")
    slug = "arflex-qa"
    host = f"{slug}.rastisi.localhost"

    existing_store = Store.objects.filter(slug=slug).first()

    # =========================================================================
    # EXISTING STORE PATH — STRICTLY NON-DESTRUCTIVE BY DEFAULT
    # Never overwrites owner edits, never recreates deliberately deleted images,
    # covers, banners, or stories, and never auto-publishes an existing Draft.
    # =========================================================================
    if existing_store is not None:
        # Repair only a missing singleton; never overwrite existing footer choices.
        FooterSettings.provision_for(existing_store)
        repaired_legacy: list[int] = []
        added_samples: list[str] = []

        if args.repair_legacy_slides:
            legacy_ids = _detect_legacy_button_slides(existing_store)
            if legacy_ids:
                HeroSlide.objects.filter(store=existing_store, pk__in=legacy_ids).update(show_button=False)
                repaired_legacy = legacy_ids

        if args.seed_missing_samples:
            user = User.objects.filter(username="qa_merchant_owner").first()
            draft = layout_service.get_or_create_draft(existing_store, user=user)
            draft_home = draft.pages.filter(page_type="home").first()
            if draft_home is not None:
                sample_specs = (
                    ("single_banner", 50, {"title": "بنر تکی نمونه QA"}, "تکی نمونه", 1),
                    ("multi_banner", 51, {"title": "بنر چندتایی نمونه QA"}, "چندتایی نمونه", 2),
                    ("story_rail", 52, {"title": "استوری نمونه QA"}, "", 0),
                    ("linked_image", 53, {"title": "تصویر لینک‌دار نمونه QA"}, "لینک‌دار نمونه", 1),
                )
                for skey, order, cfg, prefix, count in sample_specs:
                    if not StorefrontSection.objects.filter(page=draft_home, section_key=skey).exists():
                        sec = StorefrontSection.objects.create(
                            page=draft_home, section_key=skey, order=order, is_active=True, settings=cfg,
                        )
                        if skey == "story_rail":
                            _seed_story_media(existing_store, sec)
                        else:
                            _seed_banner_media(existing_store, sec, prefix=prefix, count=count)
                        added_samples.append(skey)
                if not StorefrontSection.objects.filter(
                    page=draft_home, section_key="single_banner", settings__title="بنر پیش‌نویس آزمایشی",
                ).exists():
                    draft_only_sec = StorefrontSection.objects.create(
                        page=draft_home,
                        section_key="single_banner",
                        order=99,
                        is_active=True,
                        settings={"title": "بنر پیش‌نویس آزمایشی"},
                    )
                    _seed_banner_media(existing_store, draft_only_sec, prefix="پیش‌نویس آزمایشی", count=1)
                    added_samples.append("draft_only_single_banner")

        action = "updated_samples_on_existing_store" if (added_samples or repaired_legacy) else "preserved_existing_store"
        return _emit_info(host, port, existing_store, seed_action=action, repaired_legacy_slides=repaired_legacy, added_samples=added_samples)
        return

    # =========================================================================
    # FRESH STORE PATH — ONE-TIME INITIAL TURNKEY QA SEED
    # =========================================================================
    user, created = User.objects.get_or_create(
        username="qa_merchant_owner",
        defaults={
            "email": "qa-merchant@example.invalid",
            "is_staff": True,
            "is_superuser": False,
            "is_active": True,
        },
    )
    if created or not user.check_password("QaMerchant12345!"):
        user.set_password("QaMerchant12345!")
        user.is_staff = True
        user.is_superuser = False
        user.is_active = True
        user.save()

    store = Store.objects.create(
        slug=slug,
        name="فروشگاه آزمایشی آرفلکس",
        admin_subdomain=slug,
        status=Store.Status.ACTIVE,
        platform_code=generate_unique_platform_code(),
    )
    StoreDomain.objects.get_or_create(
        store=store,
        hostname=host,
        defaults={
            "is_primary": True,
            "verification_status": StoreDomain.VerificationStatus.VERIFIED,
            "verified_at": timezone.now(),
        },
    )
    ShopSettings.provision_for(store)
    FooterSettings.provision_for(store)
    StoreMembership.objects.update_or_create(
        store=store,
        user=user,
        defaults={
            "role": StoreMembership.Role.OWNER,
            "status": StoreMembership.MembershipStatus.ACTIVE,
            "accepted_at": timezone.now(),
        },
    )

    root_cat = Category.objects.create(store=store, slug="qa-digital", name="دیجیتال و صوتی", icon="🎧", is_active=True)
    root_cat.image.save("qa_cat_root.png", ContentFile(_make_marked_png(800, 800, (37, 99, 235), "CAT ROOT")), save=True)
    leaf_cat = Category.objects.create(store=store, slug="qa-headphones", name="هدفون بی‌سیم", parent=root_cat, icon="🎵", is_active=True)
    leaf_cat.image.save("qa_cat_leaf.png", ContentFile(_make_marked_png(800, 800, (124, 58, 237), "CAT LEAF")), save=True)

    brand = Brand.objects.create(store=store, slug="qa-rastisound", name="راستی‌ساوند", is_active=True)
    brand.logo.save("qa_brand_logo.png", ContentFile(_make_marked_png(480, 240, (15, 23, 42), "BRAND")), save=True)

    vendor = Vendor.objects.create(store=store, slug="qa-arflex-vendor", name="فروشگاه آرفلکس", owner=user, is_active=True)
    product = Product.objects.create(
        store=store,
        sku="QA-ARF-1001",
        name="هدفون بی‌سیم آرفلکس X1",
        slug="qa-arflex-x1",
        vendor=vendor,
        category=leaf_cat,
        brand=brand,
        price=2450000,
        stock=12,
        status=Product.Status.ACTIVE,
    )
    pimg = ProductImage(product=product, is_cover=True, order=0)
    pimg.image.save("qa_product_1.png", ContentFile(_make_marked_png(1000, 1000, (14, 116, 144), "PRODUCT-1")), save=False)
    pimg.save()

    post = BlogPost.objects.create(
        store=store,
        slug="qa-headphones-buying-guide",
        title="راهنمای انتخاب هدفون بی‌سیم مناسب",
        excerpt="نکات کاربردی برای انتخاب هدفون باکیفیت و ماندگار.",
        body="برای انتخاب هدفون مناسب به کیفیت صدا، عمر باتری و راحتی روی گوش دقت کنید.",
        category_label="راهنمای خرید",
        published_at=timezone.now(),
    )
    post.cover_image.save("qa_journal_cover.png", ContentFile(_make_marked_png(1200, 675, (153, 27, 27), "JOURNAL COVER")), save=True)

    draft = layout_service.get_or_create_draft(store, user=user)
    home = draft.pages.filter(page_type="home").first()
    _ensure_section(home, "hero_banner", order=1, settings={"title": "اسلایدر اصلی صفحه نخست", "hero_style": "overlay"})
    _ensure_section(home, "image_slider", order=2, settings={"title": "اسلایدر دوم کمپین", "hero_style": "clean_slider"})
    _ensure_section(home, "story_rail", order=3, settings={"title": "استوری‌های ویژه"})
    _ensure_section(home, "category_grid", order=4, settings={"title": "دسته‌بندی‌های منتخب", "tile_visual_mode": "image"})
    _ensure_section(home, "single_banner", order=5, settings={"title": "بنر تکی کمپین"})
    _ensure_section(home, "multi_banner", order=6, settings={"title": "بنرهای چندتایی"})
    _ensure_section(home, "linked_image", order=7, settings={"title": "تصویر لینک‌دار ویژه"})
    layout_service.publish(store, user=user)
    layout = StorefrontLayout.objects.select_related("published_version", "draft_version").get(store=store)

    pub_home = layout.published_version.pages.filter(page_type="home").first()
    pub_heroes = list(StorefrontSection.objects.filter(page=pub_home, section_key__in=("hero_banner", "image_slider")).order_by("order", "id"))
    for idx, sec in enumerate(pub_heroes[:2], start=1):
        _seed_slider_media(store, sec, idx)

    for sec in StorefrontSection.objects.filter(page=pub_home, section_key__in=("single_banner", "multi_banner", "linked_image")).order_by("order", "id"):
        _seed_banner_media(store, sec, prefix=sec.section_key, count=2 if sec.section_key == "multi_banner" else 1)

    for sec in StorefrontSection.objects.filter(page=pub_home, section_key="story_rail").order_by("order", "id"):
        _seed_story_media(store, sec)

    # Seed one Draft-only section WITH valid, full_clean()-verified PromotionalBanner media
    draft = layout_service.get_or_create_draft(store, user=user)
    draft_home = draft.pages.filter(page_type="home").first()
    if draft_home is not None:
        draft_only_sec = StorefrontSection.objects.create(
            page=draft_home,
            section_key="single_banner",
            order=99,
            is_active=True,
            settings={"title": "بنر پیش‌نویس آزمایشی"},
        )
        _seed_banner_media(store, draft_only_sec, prefix="پیش‌نویس آزمایشی", count=1)

    return _emit_info(host, port, store, seed_action="initialized_fresh_store", repaired_legacy_slides=[], added_samples=["initial_full_set"])


if __name__ == "__main__":
    main()
