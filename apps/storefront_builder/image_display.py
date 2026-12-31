"""R4-11 — the image display contract: ONE table says how every kind of storefront picture is shown.

The storefront CSS (``IMAGE DISPLAY CONTRACT`` block in ``static/css/storefront_builder.css``) implements this table through the
``data-img-role`` attribute every storefront ``<img>`` carries; the Design Studio image controls (``design_image_fit`` /
``design_image_position`` / ``design_image_ratio`` / ``design_image_zoom`` capabilities) override it per section through ``--img-fit`` / ``--img-pos`` /
``--img-ratio``. Uploaded files are never cropped, resized or re-encoded: the frame decides what is visible.

Adding a role means adding a row here AND its default rule in the CSS block; ``tests/test_r411_image_display_contract.py`` fails
if either side is missing.
"""

from __future__ import annotations

from dataclasses import dataclass

CONTAIN = "contain"
COVER = "cover"


@dataclass(frozen=True)
class ImageRole:
    key: str
    fit: str  # default object-fit: contain = the whole picture, cover = the frame is filled
    description: str


IMAGE_ROLES: dict[str, ImageRole] = {r.key: r for r in (
    ImageRole("product", CONTAIN, "عکس محصول (کارت، محصول ویژه، گالری): کل محصول دیده می‌شود، هرگز کشیده نمی‌شود"),
    ImageRole("thumb", CONTAIN, "تصویر کوچک محصول (سبد، پرداخت، بندانگشتی گالری)"),
    ImageRole("logo", CONTAIN, "لوگو (برند، فروشگاه، اعتماد/پرداخت): در یک قاب استاندارد، بدون برش"),
    ImageRole("category", COVER, "تصویر دسته‌بندی در قاب استاندارد"),
    ImageRole("article", COVER, "تصویر شاخص مقاله در قاب استاندارد ۱۶:۱۰"),
    ImageRole("collection", COVER, "تصویر مجموعه در قاب استاندارد ۴:۳"),
    ImageRole("banner", COVER, "بنر: قاب نسبت‌دار با تصویر موبایل جدا در صورت وجود"),
    ImageRole("hero", COVER, "هیرو/اسلایدر: تمام‌عرض، نقطهٔ تمرکز قابل تنظیم"),
    ImageRole("story", COVER, "استوری: قاب دایره‌ای/عمودی ثابت"),
)}

# sections that own pictures and therefore offer the matching Design Studio controls (see section_registry capabilities)
IMAGE_CONTROLS_BY_SECTION: dict[str, frozenset[str]] = {
    "brand_carousel": frozenset({"fit", "position"}),
    "amazing_offers": frozenset({"fit", "position", "zoom"}),
    "collection_tiles": frozenset({"fit", "position", "ratio"}),
    "newest_products": frozenset({"fit", "position", "ratio", "zoom"}),
    "best_sellers": frozenset({"fit", "position", "ratio", "zoom"}),
    "discounted_products": frozenset({"fit", "position", "ratio", "zoom"}),
    "hero_banner": frozenset({"fit", "position"}),
    "image_slider": frozenset({"fit", "position"}),
    "single_banner": frozenset({"fit", "position"}),
    "multi_banner": frozenset({"fit", "position", "ratio"}),
    "linked_image": frozenset({"fit", "position", "ratio"}),
    "image_text": frozenset({"fit", "position"}),
}


#: FINAL-03 — Single source of truth for category_grid tile visual contract,
#: shared between storefront rendering (``render_service`` / ``category_grid.html``)
#: and upload guidance (``upload_frames._category_frames``).
CATEGORY_ICON_ONLY_DISPLAY_MODES: frozenset[str] = frozenset({"icon_tiles"})
CATEGORY_CONTAIN_DISPLAY_MODES: frozenset[str] = frozenset({
    "circular",
    "ring_circles",
    "grey_circles",
    "image_strip",
    "beauty_icons",
    "chocolate_badges",
    "gradient_tiles",
    "icon_rail",
})
CATEGORY_TILE_MODES_WITH_VISUAL_TOGGLE: frozenset[str] = frozenset({"grid", "carousel", "tiles"})
CATEGORY_SPECIALIZED_PHOTO_DISPLAY_MODES: frozenset[str] = frozenset({
    "fashion_flat",
    "fashion_mosaic",
    "ring_circles",
    "photo_cards",
    "icon_rail",
    "label_tiles",
    "beauty_icons",
    "chocolate_story",
    "chocolate_badges",
    "atelier_mosaic",
    "luxury_shortcuts",
    "image_strip",
    "pastel_tiles",
    "grey_circles",
    "gradient_tiles",
    "circular",
})


def resolve_category_tile_visual(settings: dict | None) -> dict:
    """Resolve how a ``category_grid`` section displays category visuals.

    Contract:
    - ``display_mode == 'icon_tiles'`` is always icon-only (``shows_photo=False``).
    - Specialized photo display modes (``circular``, ``photo_cards``, etc.) always
      render category media using their CSS-pinned ``default_fit`` (``contain`` vs ``cover``).
    - Default tile modes (``grid``, ``carousel``, legacy ``tiles``, or any fallback
      reaching the default ``.tiles`` branch of ``category_grid.html``) default to
      photo tiles (``tile_visual_mode='image'``, including legacy sections where
      ``tile_visual_mode`` was not persisted yet) with ``default_fit='cover'``
      (matching ``.tile.tile--has-photo .tile-photo-bg``), unless
      ``tile_visual_mode == 'icon'`` (icon-only, ``shows_photo=False``).
      When a category has no uploaded image, the template falls back to its icon.
    - ``design.image_fit`` (when ``'contain'`` or ``'cover'``) overrides ``default_fit``.
    """
    cfg = settings if isinstance(settings, dict) else {}
    display_mode = str(cfg.get("display_mode") or "grid").strip() or "grid"
    raw_visual_mode = str(cfg.get("tile_visual_mode") or "").strip()
    tile_visual_mode = raw_visual_mode if raw_visual_mode in ("image", "icon") else "image"

    if display_mode in CATEGORY_ICON_ONLY_DISPLAY_MODES:
        shows_photo = False
        effective_visual_mode = "icon"
    elif display_mode in CATEGORY_SPECIALIZED_PHOTO_DISPLAY_MODES:
        shows_photo = True
        effective_visual_mode = "image"
    else:
        shows_photo = tile_visual_mode != "icon"
        effective_visual_mode = tile_visual_mode

    default_fit = CONTAIN if display_mode in CATEGORY_CONTAIN_DISPLAY_MODES else COVER
    design = cfg.get("design") if isinstance(cfg.get("design"), dict) else {}
    override_fit = design.get("image_fit") if design.get("image_fit") in (CONTAIN, COVER) else None
    effective_fit = override_fit or default_fit

    return {
        "display_mode": display_mode,
        "tile_visual_mode": effective_visual_mode,
        "shows_photo": shows_photo,
        "default_fit": default_fit,
        "effective_fit": effective_fit,
    }
