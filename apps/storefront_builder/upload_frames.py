"""R4-14 — the REAL frames an uploaded picture will be shown in, resolved from the store's own layout.

The upload guide used to print one fixed ratio per slot. A store's pictures are shown in frames that depend on the template (card style),
on each section's Design Studio settings (frame ratio / fit / focal side / zoom) and on the section kind. This module reads the store's
Draft layout (Published when there is no Draft; read-only — it never creates a Draft) and returns, for an upload *slot*, the list of
frames the picture will appear in, so the guide can recommend a ratio that matches the template and preview the exact crop.

Ratios come from the storefront CSS (``apps/catalog/static/css/product_card.css``, ``storefront_builder.css``, ``core/tokens.css``); the table
below is pinned to those files by ``tests/test_r414_upload_guide.py`` so the two cannot drift. Where a frame depends on the viewport or on text
height (hero on phones, wide single banner) the frame is flagged ``approx``.

Nothing here touches a file or a setting."""

from __future__ import annotations

from . import design_block, image_display, section_registry

SQUARE, PORTRAIT, LANDSCAPE = "square", "portrait", "landscape"

#: frame-ratio presets of the Design Studio «نسبت قاب تصویر» (design_block._RATIO_CSS) as width/height
_DESIGN_RATIO = {"square": (1, 1), "portrait": (3, 4), "landscape": (4, 3)}

#: product-card picture frame, width/height, from product_card.css. A style listed in ``_STYLE_FIXED`` ignores the card's own
#: «نسبت» setting (its rule is declared after the .ratio-* rules); the two styles in ``_STYLE_BY_RATIO`` honour it.
_DEFAULT_RATIO = {SQUARE: (1, 1), PORTRAIT: (3, 4), LANDSCAPE: (4, 3)}
_STYLE_FIXED = {
    "compact": (1, 1.03), "editorial_minimal": (4, 5), "shelf_editorial": (3, 4), "beauty_glass": (1, 1), "paper_frame": (4, 5),
    "portrait_round": (1, 1), "catalog_index": (4, 3), "chocolate_retail": (1, 1), "pastel_flat": (1, 1), "lifestyle_cart": (3, 4), "outline_plain": (3, 4),
}
_STYLE_BY_RATIO = {
    "beauty_retail": {SQUARE: (1.12, 1), PORTRAIT: (4, 5), LANDSCAPE: (1.12, 1)},
    "center_stepper": {SQUARE: (1, 1), PORTRAIT: (1, 1.2), LANDSCAPE: (4, 3)},
}
_STYLE_CIRCLE = {"portrait_round"}

PRODUCT_SECTIONS = ("product_section", "newest_products", "best_sellers", "discounted_products")

#: category_grid display modes → (ratio, shape, approx) of the picture frame (storefront_builder.css)
_CATEGORY_CIRCLE = {"fashion_flat", "chocolate_story", "luxury_shortcuts", "grey_circles", "circular", "icon_tiles"}
_CATEGORY_SQUARE = {"fashion_mosaic", "beauty_icons", "pastel_tiles"}
_CATEGORY_RECT = {"chocolate_badges": (124, 98), "image_strip": (3, 2), "atelier_mosaic": (4, 5), "gradient_tiles": (1, 1), "label_tiles": (3, 2), "icon_rail": (1, 1), "ring_circles": (1, 1), "photo_cards": (1, 1)}

#: hero / banner frames: (label, ratio, approx)
HERO_DESKTOP = (1053, 420)
HERO_TABLET = (16, 7)
HERO_PHONE = (6, 5)
HERO_POSTER = (1.89, 1)


def _num(value) -> float:
    return round(float(value), 4)


def _frame(label, ratio, *, shape="rect", fit="contain", pos="center", zoom=1.0, approx=False, section=None, can=(False, False, False), note="", breakpoint=None):
    w, h = ratio
    out = {
        "label": label, "ratio": _num(w / h), "w": w, "h": h, "shape": shape, "fit": fit, "pos": pos, "zoom": zoom, "approx": approx,
        "section": section or "", "can_fit": can[0], "can_pos": can[1], "can_zoom": can[2], "note": note,
    }
    if breakpoint:
        out["breakpoint"] = breakpoint
    return out


def card_ratio(card_style, card_ratio_setting) -> tuple:
    """The product-card picture frame (w, h) for a card style + the card's own «نسبت» setting (CSS-pinned)."""
    style = card_style or "standard"
    setting = card_ratio_setting if card_ratio_setting in _DEFAULT_RATIO else SQUARE
    if style in _STYLE_FIXED:
        return _STYLE_FIXED[style]
    if style in _STYLE_BY_RATIO:
        return _STYLE_BY_RATIO[style][setting]
    return _DEFAULT_RATIO[setting]


_POS = {"": "center", None: "center"}


def _design_of(section) -> dict:
    raw = (section.settings or {}).get("design") if isinstance(section.settings, dict) else None
    return raw if isinstance(raw, dict) else {}


def _caps(section_key) -> tuple[bool, bool, bool]:
    applicable = design_block.applicable_properties(section_key)
    return ("image_fit" in applicable, "image_position" in applicable, "image_zoom" in applicable)


def _design_fit(design, default):
    return design.get("image_fit") if design.get("image_fit") in ("contain", "cover") else default


def _design_pos(design):
    return design.get("image_position") if design.get("image_position") in ("top", "bottom", "left", "right", "center") else "center"


def _design_zoom(design):
    value = design.get("image_zoom")
    return {"110": 1.1, "125": 1.25, "150": 1.5, "175": 1.75}.get(str(value), 1.0)


def _section_label(section) -> str:
    title = ""
    if isinstance(section.settings, dict):
        title = str(section.settings.get("title") or "").strip()
    if not title:
        try:
            title = section_registry.get_definition(section.section_key).label_fa
        except Exception:  # pragma: no cover
            title = section.section_key
    return title


def _store_sections(store):
    """Active sections of the store's Draft (Published when there is no Draft). Read-only; never provisions a layout."""
    if store is None:
        return []
    from .models import StorefrontLayout, StorefrontSection

    layout = StorefrontLayout.objects.filter(store=store).select_related("draft_version", "published_version").first()
    version = (layout.draft_version or layout.published_version) if layout else None
    if version is None:
        return []
    return list(StorefrontSection.objects.filter(page__version=version, is_active=True).order_by("page_id", "order", "id"))


def _merge(frames: list[dict]) -> list[dict]:
    """Frames that look identical (ratio, shape, fit, focal, zoom) are shown once, with every section that uses them."""
    merged: dict[tuple, dict] = {}
    for fr in frames:
        key = (fr["ratio"], fr["shape"], fr["fit"], fr["pos"], fr["zoom"], fr["approx"], fr.get("fit_explicit", False), fr.get("preview_layout"), fr.get("breakpoint") or "", fr["label"] if not fr["section"] else "")
        if key in merged:
            names = merged[key].setdefault("sections", [])
            if fr["section"] and fr["section"] not in names:
                names.append(fr["section"])
        else:
            fr = dict(fr)
            fr["sections"] = [fr["section"]] if fr["section"] else []
            merged[key] = fr
    out = []
    for fr in merged.values():
        names = fr.pop("sections")
        fr.pop("section", None)
        fr["used_by"] = names[:4] + ([f"و {len(names) - 4} بخش دیگر"] if len(names) > 4 else [])
        out.append(fr)
    return out


# --------------------------------------------------------------------------------------------- per-slot resolvers
def _product_frames(sections):
    frames = []
    for s in sections:
        if s.section_key not in PRODUCT_SECTIONS:
            continue
        settings = s.settings if isinstance(s.settings, dict) else {}
        card = settings.get("card") if isinstance(settings.get("card"), dict) else {}
        design = _design_of(s)
        if design.get("image_ratio") in _DESIGN_RATIO:
            ratio, note = _DESIGN_RATIO[design["image_ratio"]], "نسبت قاب را در Design Studio تعیین کرده‌اید"
        else:
            ratio, note = card_ratio(card.get("card_style"), card.get("image_ratio")), "نسبت قاب از سبکِ کارت و تنظیمِ کارتِ این بخش می‌آید"
        shape = "circle" if (card.get("card_style") in _STYLE_CIRCLE and design.get("image_ratio") not in _DESIGN_RATIO) else "rect"
        frames.append(_frame("کارت کالا", ratio, shape=shape, fit=_design_fit(design, "contain"), pos=_design_pos(design), zoom=_design_zoom(design),
                             section=_section_label(s), can=_caps(s.section_key), note=note))
    for s in sections:
        if s.section_key == "amazing_offers":
            design = _design_of(s)
            frames.append(_frame("پیشنهاد شگفت‌انگیز", (4, 3), fit=_design_fit(design, "contain"), pos=_design_pos(design), zoom=_design_zoom(design),
                                 section=_section_label(s), can=_caps(s.section_key), approx=True,
                                 note="قاب ۴:۳ است؛ روی موبایل بالای متن و روی دسکتاپ کنار آن قرار می‌گیرد"))
    return frames


def _category_frames(sections):
    frames = []
    for s in sections:
        if s.section_key != "category_grid":
            continue
        settings = s.settings if isinstance(s.settings, dict) else {}
        visual = image_display.resolve_category_tile_visual(settings)
        if not visual["shows_photo"]:
            continue
        mode = visual["display_mode"]
        design = _design_of(s)
        if design.get("image_ratio") in _DESIGN_RATIO:
            ratio, shape, approx = _DESIGN_RATIO[design["image_ratio"]], "rect", False
        elif mode in _CATEGORY_CIRCLE:
            ratio, shape, approx = (1, 1), "circle", False
        elif mode in _CATEGORY_SQUARE:
            ratio, shape, approx = (1, 1), "rect", False
        elif mode in _CATEGORY_RECT:
            ratio, shape, approx = _CATEGORY_RECT[mode], "rect", True
        else:
            ratio, shape, approx = (3, 2), "rect", True
        frames.append(_frame("کاشی دسته‌بندی", ratio, shape=shape, fit=visual["effective_fit"], pos=_design_pos(design), zoom=_design_zoom(design),
                             section=_section_label(s), can=_caps(s.section_key), approx=approx,
                             note="دایره‌ای: گوشه‌ها بریده می‌شود؛ سوژه را در مرکز نگه دارید" if shape == "circle" else ""))
    return frames


def _brand_frames(sections):
    out = []
    for s in sections:
        if s.section_key == "brand_carousel":
            design = _design_of(s)
            out.append(_frame("لوگوی برند", (5, 2), fit=_design_fit(design, "contain"), pos=_design_pos(design), section=_section_label(s),
                              can=_caps(s.section_key), note="جعبهٔ ۱۴۰×۵۶ پیکسل؛ لوگو بریده نمی‌شود"))
    return out


def _collection_frames(sections):
    out = []
    for s in sections:
        if s.section_key == "collection_tiles":
            design = _design_of(s)
            ratio = _DESIGN_RATIO.get(design.get("image_ratio"), (4, 3))
            out.append(_frame("کارت کالکشن", ratio, fit=_design_fit(design, "cover"), pos=_design_pos(design), section=_section_label(s),
                              can=_caps(s.section_key), note="نسبت پیش‌فرض ۴:۳"))
    return out


def _journal_frames(sections):
    out = [_frame("فهرست مجله", (4, 3), fit="cover", note="کارتِ مقاله در صفحهٔ مجله")]
    for s in sections:
        if s.section_key == "blog_posts":
            design = _design_of(s)
            ratio = _DESIGN_RATIO.get(design.get("image_ratio"), (16, 10))
            out.append(_frame("بخش مطالب وبلاگ", ratio, fit=_design_fit(design, "cover"), pos=_design_pos(design), section=_section_label(s),
                              can=_caps(s.section_key)))
    return out


#: CSS-pinned hero geometry for all 10 registered HERO_STYLE_CHOICES in section_registry.py.
#: Sources: apps/catalog/static/css/home.css & apps/storefront_builder/static/css/storefront_builder.css
#: Fields: desktop_ratio, tablet_ratio, mobile_ratio, desktop_approx, mobile_approx, desktop_w_share, mobile_w_share, fit
HERO_VARIANT_SPECS = {
    "overlay": {
        "desktop_ratio": HERO_DESKTOP, "tablet_ratio": HERO_TABLET, "mobile_ratio": HERO_PHONE,
        "desktop_approx": False, "mobile_approx": True, "desktop_w_share": 1.0, "mobile_w_share": 1.0, "fit": "cover",
    },
    "split": {
        "desktop_ratio": (4, 3), "tablet_ratio": (4, 3), "mobile_ratio": (16, 10),
        "desktop_approx": False, "mobile_approx": False, "desktop_w_share": 0.5, "mobile_w_share": 1.0, "fit": "cover",
    },
    "split_open": {
        "desktop_ratio": (4, 3), "tablet_ratio": (4, 3), "mobile_ratio": (6, 5),
        "desktop_approx": True, "mobile_approx": True, "desktop_w_share": 0.45, "mobile_w_share": 1.0, "fit": "contain",
    },
    "beauty_editorial": {
        "desktop_ratio": (272, 100), "tablet_ratio": (9, 4), "mobile_ratio": (4, 3),
        "desktop_approx": False, "mobile_approx": True, "desktop_w_share": 1.0, "mobile_w_share": 1.0, "fit": "cover",
    },
    "chocolate_carousel": {
        "desktop_ratio": HERO_DESKTOP, "tablet_ratio": HERO_TABLET, "mobile_ratio": (16, 10),
        "desktop_approx": False, "mobile_approx": True, "desktop_w_share": 1.0, "mobile_w_share": 1.0, "fit": "cover",
    },
    "atelier_triptych": {
        "desktop_ratio": (68, 100), "tablet_ratio": (68, 100), "mobile_ratio": (68, 100),
        "desktop_approx": False, "mobile_approx": False, "desktop_w_share": 0.31, "mobile_w_share": 0.72, "fit": "cover",
    },
    "luxury_showcase": {
        "desktop_ratio": (7, 5), "tablet_ratio": (7, 5), "mobile_ratio": (6, 5),
        "desktop_approx": True, "mobile_approx": True, "desktop_w_share": 0.55, "mobile_w_share": 1.0, "fit": "cover",
    },
    "poster_wide": {
        "desktop_ratio": (189, 100), "tablet_ratio": (189, 100), "mobile_ratio": (16, 10),
        "desktop_approx": False, "mobile_approx": False, "desktop_w_share": 1.0, "mobile_w_share": 1.0, "fit": "cover",
    },
    "clean_slider": {
        "desktop_ratio": (218, 100), "tablet_ratio": (218, 100), "mobile_ratio": (64, 100),
        "desktop_approx": False, "mobile_approx": False, "desktop_w_share": 1.0, "mobile_w_share": 1.0, "fit": "cover",
    },
    "duo_carousel": {
        "desktop_ratio": (95, 100), "tablet_ratio": (95, 100), "mobile_ratio": (1, 1),
        "desktop_approx": False, "mobile_approx": False, "desktop_w_share": 0.38, "mobile_w_share": 0.88, "fit": "cover",
    },
}


def resolve_effective_hero_style(settings: dict) -> str:
    """Resolve the authoritative hero_style from section settings matching section_registry.HERO_STYLE_CHOICES."""
    if not isinstance(settings, dict):
        return "overlay"
    raw = str(settings.get("hero_style") or "").strip().lower()
    if raw in HERO_VARIANT_SPECS:
        return raw
    return "overlay"


def _hero_frames(sections, *, mobile=False):
    out = []
    keys = ("hero_banner", "image_slider")
    present = [s for s in sections if s.section_key in keys]
    spec = dict(HERO_VARIANT_SPECS["overlay"])
    desktop_ratio = spec["desktop_ratio"]
    tablet_ratio = spec["tablet_ratio"]
    mobile_ratio = spec["mobile_ratio"]
    desktop_approx = spec["desktop_approx"]
    mobile_approx = spec["mobile_approx"]
    desktop_w_share = spec["desktop_w_share"]
    mobile_w_share = spec["mobile_w_share"]
    default_fit = spec["fit"]

    for s in present[:1]:
        settings = s.settings if isinstance(s.settings, dict) else {}
        variant = resolve_effective_hero_style(settings)
        spec = HERO_VARIANT_SPECS[variant]
        desktop_ratio = spec["desktop_ratio"]
        tablet_ratio = spec["tablet_ratio"]
        mobile_ratio = spec["mobile_ratio"]
        desktop_approx = spec["desktop_approx"]
        mobile_approx = spec["mobile_approx"]
        desktop_w_share = spec["desktop_w_share"]
        mobile_w_share = spec["mobile_w_share"]
        default_fit = spec["fit"]

        # Split variants honor split_ratio (balanced / text_wide / image_wide)
        if variant in ("split", "split_open"):
            split_ratio = str(settings.get("split_ratio") or "balanced").strip().lower()
            if split_ratio == "text_wide":
                desktop_w_share = 0.4
            elif split_ratio == "image_wide":
                desktop_w_share = 0.6

        # Valid custom slider ratios on clean_slider / duo_carousel (exact Registry allowlist — RM-F02)
        if variant in ("clean_slider", "duo_carousel"):
            sr_str = str(settings.get("slider_ratio") or "").strip()
            if sr_str in section_registry.HERO_SLIDER_RATIOS[1:]:
                val = float(sr_str)
                desktop_ratio = (val, 1.0)
                tablet_ratio = (val, 1.0)
                desktop_approx = False
        if variant == "clean_slider":
            srm_str = str(settings.get("slider_ratio_mobile") or "").strip()
            if srm_str in section_registry.HERO_SLIDER_RATIOS_MOBILE[1:]:
                val = float(srm_str)
                mobile_ratio = (val, 1.0)
                mobile_approx = False

    if mobile:
        fr = _frame(
            "اسلاید روی موبایل", mobile_ratio, fit=default_fit, approx=mobile_approx, breakpoint="mobile",
            note="در صورت بارگذاری تصویر اختصاصی موبایل، کادر متناسب پر می‌شود؛ اگر فقط تصویر دسکتاپ باشد، بدون برش ناخواسته نمایش داده می‌شود.",
        )
        fr["width_share"] = mobile_w_share
        out.append(fr)
    else:
        fr_d = _frame("اسلاید روی دسکتاپ", desktop_ratio, fit=default_fit, approx=desktop_approx, breakpoint="desktop")
        fr_d["width_share"] = desktop_w_share
        fr_t = _frame("اسلاید روی تبلت", tablet_ratio, fit=default_fit, approx=desktop_approx, breakpoint="tablet")
        fr_t["width_share"] = desktop_w_share
        out.append(fr_d)
        out.append(fr_t)
    for s in present[:1]:
        design = _design_of(s)
        for fr in out:
            fr["fit"] = _design_fit(design, default_fit)
            fr["fit_explicit"] = design.get("image_fit") in ("cover", "contain")
            if fr["fit_explicit"] and fr["fit"] == "cover":
                fr["note"] = "گزینه پر کردن قاب اعمال می‌شود؛ تصویر جایگزین نیز ممکن است از لبه‌ها بریده شود."
            fr["pos"] = _design_pos(design)
            fr["can_pos"] = "image_position" in design_block.applicable_properties(s.section_key)
            fr["section"] = _section_label(s)
    return out


#: CSS-pinned banner geometry for all 12 registered MULTI_BANNER_KNOWN_LAYOUT_VARIANTS in section_registry.py.
#: Sources: apps/storefront_builder/static/css/storefront_builder.css
BANNER_VARIANT_SPECS = {
    "promo-4":      {"d_ratio": (6, 5),     "m_ratio": (1, 1),     "d_approx": True,  "m_approx": True,  "d_share": 0.24, "m_share": 0.48, "fit": "cover"},
    "wide-single":  {"d_ratio": (3, 1),     "m_ratio": (16, 9),    "d_approx": True,  "m_approx": True,  "d_share": 1.00, "m_share": 1.00, "fit": "cover"},
    "mini-4":       {"d_ratio": (5, 2),     "m_ratio": (2, 1),     "d_approx": True,  "m_approx": True,  "d_share": 0.24, "m_share": 0.48, "fit": "cover"},
    "strip":        {"d_ratio": (6, 1),     "m_ratio": (3, 1),     "d_approx": True,  "m_approx": True,  "d_share": 1.00, "m_share": 1.00, "fit": "cover"},
    "atelier-duo":  {"d_ratio": (4, 3),     "m_ratio": (4, 3),     "d_approx": True,  "m_approx": True,  "d_share": 0.49, "m_share": 1.00, "fit": "cover"},
    "atelier-wide": {"d_ratio": (3, 1),     "m_ratio": (16, 10),   "d_approx": True,  "m_approx": True,  "d_share": 1.00, "m_share": 1.00, "fit": "cover"},
    "tile-4":       {"d_ratio": (1, 1),     "m_ratio": (1, 1),     "d_approx": False, "m_approx": False, "d_share": 0.24, "m_share": 0.48, "fit": "cover"},
    "duo-round":    {"d_ratio": (24, 10),   "m_ratio": (22, 10),   "d_approx": False, "m_approx": False, "d_share": 0.49, "m_share": 1.00, "fit": "cover"},
    "trio-round":   {"d_ratio": (155, 100), "m_ratio": (155, 100), "d_approx": False, "m_approx": False, "d_share": 0.32, "m_share": 1.00, "fit": "cover"},
    "people-4":     {"d_ratio": (3, 4),     "m_ratio": (3, 4),     "d_approx": False, "m_approx": False, "d_share": 0.24, "m_share": 0.48, "fit": "cover"},
    "panel-4":      {"d_ratio": (1, 1),     "m_ratio": (1, 1),     "d_approx": False, "m_approx": False, "d_share": 0.13, "m_share": 0.17, "fit": "contain"},
}

#: Per-slot CSS geometry for mosaic-5 (grid-template-columns: 1fr 1.5fr 1.1fr; aspect-ratio: 2.2/1; 2 rows)
MOSAIC5_SLOTS = (
    # Slot 1 (nth-child 1): tall right column (1.1/3.6 width, full height) -> 2.2 * (1.1/3.6) ≈ 0.67:1; mobile full-width 1.4:1
    {"label": "بنر ۱ (بلند کناری)", "d_ratio": (67, 100), "m_ratio": (14, 10), "d_share": 0.305, "m_share": 1.00},
    # Slots 2 & 4 (nth-child 2,4): center column (1.5/3.6 width, half height) -> 2.2 * (1.5/3.6) * 2 ≈ 1.83:1; mobile 1:1
    {"label": "بنرهای ۲ و ۴ (میانی)", "d_ratio": (183, 100), "m_ratio": (1, 1), "d_share": 0.416, "m_share": 0.48},
    # Slots 3 & 5 (nth-child 3,5): left column (1.0/3.6 width, half height) -> 2.2 * (1.0/3.6) * 2 ≈ 1.22:1; mobile 1:1
    {"label": "بنرهای ۳ و ۵ (کناری)", "d_ratio": (122, 100), "m_ratio": (1, 1), "d_share": 0.278, "m_share": 0.48},
)


def _mosaic5_slot_entry(slot_index: int | None):
    if slot_index is None:
        return None
    if slot_index == 0:
        return MOSAIC5_SLOTS[0]
    if slot_index in (1, 3):
        return MOSAIC5_SLOTS[1]
    return MOSAIC5_SLOTS[2]


def _banner_frames(sections, *, mobile=False, slot_index: int | None = None):
    out = []
    keys = ("single_banner", "multi_banner")
    present = [s for s in sections if s.section_key in keys]
    ratio = (1, 1) if mobile else (4, 3)
    approx = True
    w_share = 1.0
    default_fit = "cover"

    for s in present[:1]:
        settings = s.settings if isinstance(s.settings, dict) else {}
        design = _design_of(s)
        variant = str(settings.get("layout_variant") or "").strip().lower()

        if s.section_key == "single_banner":
            # The promo-dark card contains a separate image slot, not a full-bleed banner.
            fr = _frame(
                "تصویر داخل بنر تکی — " + ("موبایل" if mobile else "دسکتاپ"),
                _DESIGN_RATIO.get(design.get("image_ratio"), (16, 9)),
                fit=_design_fit(design, "cover"), pos=_design_pos(design),
                approx=True, section=_section_label(s),
                can=_caps(s.section_key), breakpoint="mobile" if mobile else "desktop",
                note="پیش‌نمایش فقط قاب تصویر داخل کارت بنر است؛ عنوان و دکمه بیرون از تصویر قرار دارند.",
            )
            fr["fit_explicit"] = design.get("image_fit") in ("cover", "contain")
            fr["preview_layout"] = "single_banner_image"
            return [fr]

        if variant == "mosaic-5" and design.get("image_ratio") not in _DESIGN_RATIO:
            specific = _mosaic5_slot_entry(slot_index)
            entries = [specific] if specific is not None else list(MOSAIC5_SLOTS)
            for entry in entries:
                r = entry["m_ratio"] if mobile else entry["d_ratio"]
                sh = entry["m_share"] if mobile else entry["d_share"]
                fr = _frame(
                    f"{entry['label']} — {'موبایل' if mobile else 'دسکتاپ'}",
                    r, fit=_design_fit(design, "cover"), pos=_design_pos(design), approx=False,
                    section=_section_label(s),
                    can=("image_fit" in design_block.applicable_properties(s.section_key),
                         "image_position" in design_block.applicable_properties(s.section_key), False),
                    note="هندسه واقعی این جایگاه در چیدمان موزاییک پنج‌تایی محاسبه شده است.",
                )
                fr["width_share"] = sh
                fr["fit_explicit"] = design.get("image_fit") in ("cover", "contain")
                out.append(fr)
            return out

        if variant in BANNER_VARIANT_SPECS:
            b = BANNER_VARIANT_SPECS[variant]
            ratio = b["m_ratio"] if mobile else b["d_ratio"]
            approx = b["m_approx"] if mobile else b["d_approx"]
            w_share = b["m_share"] if mobile else b["d_share"]
            default_fit = b["fit"]
        elif s.section_key == "multi_banner":
            # Default multi-banner grid columns when no named variant is set
            cols_d = max(1, min(6, int(settings.get("columns_desktop") or 2)))
            cols_m = max(1, min(3, int(settings.get("columns_mobile") or 1)))
            w_share = round(0.96 / cols_m, 3) if mobile else round(0.96 / cols_d, 3)

        if design.get("image_ratio") in _DESIGN_RATIO:
            ratio = _DESIGN_RATIO[design["image_ratio"]]
            approx = False

    fr = _frame(
        "بنر روی موبایل" if mobile else "بنر روی دسکتاپ",
        ratio, fit=default_fit, approx=approx, breakpoint="mobile" if mobile else "desktop",
        note="اگر فقط یک تصویر بارگذاری شود، در دستگاه دیگر بدون برش ناخواسته نمایش داده می‌شود.",
    )
    fr["width_share"] = w_share
    out.append(fr)
    for s in present[:1]:
        design = _design_of(s)
        out[0]["fit"] = _design_fit(design, default_fit)
        out[0]["fit_explicit"] = design.get("image_fit") in ("cover", "contain")
        if out[0]["fit_explicit"] and out[0]["fit"] == "cover":
            out[0]["note"] = "گزینه پر کردن قاب روی تصویر جایگزین نیز اعمال می‌شود."
        out[0]["pos"] = _design_pos(design)
        out[0]["can_pos"] = "image_position" in design_block.applicable_properties(s.section_key)
        out[0]["section"] = _section_label(s)
    return out


def _story_frames(sections):
    out = [_frame("آیتم استوری", (1, 1), shape="circle", fit="cover", note="دایرهٔ ۶۸ پیکسلی؛ چهره/سوژه را در مرکز بگذارید")]
    for s in sections:
        if s.section_key == "story_rail":
            out[0]["section"] = _section_label(s)
            break
    return out


# --------------------------------------------------------------------------------------------- real placement (V5)
_POS_FA = {"center": "وسط", "top": "بالا", "bottom": "پایین", "left": "چپ", "right": "راست"}


def _px(value) -> str:
    from apps.core.utils import to_fa_digits

    return to_fa_digits(int(value + 0.5))


def _placement_frame(section, *, mobile: bool):
    """The frame a linked image's picture gets in ITS Cell — width/height from the real Draft layout (``upload_placement``), phone separately."""
    from . import upload_placement as up

    placement = up.resolve_placement(section)
    if placement is None:
        return None
    side = placement["phone"] if mobile else placement["desktop"]
    width, height, kind = side["section_w"], side["h"], side["kind"]
    free = height is None or height < 24
    device = "موبایل" if mobile else "دسکتاپ"
    ref = f"صفحهٔ {_px(side['viewport'])} پیکسلی"
    ratio = (width, height) if not free else (4, 3)
    files = up.recommended_file(width, None if free else width / height)
    approx = not free and not side["exact"]
    fit = placement["fit"]
    if free:
        size_text = f"عرض حدود {_px(width)} پیکسل؛ ارتفاع را خودِ تصویر تعیین می‌کند"
        crop_note = "بریده نمی‌شود: ارتفاعِ این بخش از نسبتِ طبیعیِ تصویر می‌آید و هر نسبتی کامل دیده می‌شود."
        if side["kind"] == "shared":
            crop_note = "بریده نمی‌شود: چند بخش زیر هم در یک خانه‌اند و ارتفاعِ هر کدام از نسبتِ طبیعیِ تصویرِ خودش می‌آید."
        elif side["kind"] == "equal":
            crop_note += " (چیدمان «ارتفاع برابر» است؛ اگر خانهٔ کناری بلندتر باشد، قاب کشیده و حاشیه خالی می‌ماند.)"
    else:
        size_text = f"حدود {_px(width)}×{_px(height)} پیکسل" + (" (تقریبی)" if approx else "")
        where = {"manual": "ارتفاع را دستی تنظیم کرده‌اید", "siblings": "ارتفاع از تصویر واقعیِ خانه‌های کناری محاسبه شد",
                 "assumed": "ارتفاع به محتوای خانه‌های کناری و نسبت‌هایی که کشیده‌اید بستگی دارد؛ فرض: دو خانهٔ کوچکِ مربع"}.get(kind, "")
        pos = _POS_FA.get(placement["pos"], "وسط")
        if fit == "cover":
            crop_note = (f"«پر کردن قاب»: اگر نسبتِ فایل با {_ratio_text(width / height)} فرق کند لبه‌ها بریده می‌شود (کانون: {pos}). {where}.").strip()
        else:
            crop_note = (f"«نمایش کامل»: بریده نمی‌شود؛ اگر نسبتِ فایل با {_ratio_text(width / height)} فرق کند حاشیهٔ خالی می‌ماند. {where}.").strip()
    if side.get("manual_ignored"):
        crop_note += " (ارتفاع دستیِ این بخش در چیدمان «بزرگ + دو کوچک» اثری ندارد؛ ارتفاع را ردیف‌های چیدمان تعیین می‌کنند.)"
    note = f"{size_text} · {ref}"
    frame = _frame(f"{placement['name']} — {device}", ratio, fit=fit, pos=placement["pos"], approx=approx,
                   section=_section_label(section), can=(placement["fit_capable"], placement["pos_capable"], False), note=note)
    frame.update({
        "free": free, "w_px": int(width + 0.5), "h_px": None if free else int(height + 0.5), "rec": list(files["rec"]), "min": list(files["min"]),
        "placement": True, "size_text": size_text, "crop_note": crop_note, "layout_label": placement["layout_label"], "kind": kind,
        "slot_name": placement["name"], "ref_viewport": side["viewport"],
    })
    frame.pop("section", None)
    frame["used_by"] = []
    return frame


def _augment_with_placement(frames, slot, target):
    """Hero / banner frames incorporate the target Section's real width AND effective height (including manual per-breakpoint min_height overrides)
    so the upload guide and recommended dimensions always match the actual rendered geometry."""
    from . import upload_placement as up

    placement = up.resolve_placement(target)
    if placement is None:
        return frames
    mobile = slot.endswith("_mobile")
    for fr in frames:
        bp = fr.get("breakpoint") or ("mobile" if mobile else "desktop")
        side = placement["phone"] if bp == "mobile" else (placement["tablet"] if bp == "tablet" else placement["desktop"])
        base_width = side["section_w"]
        share = float(fr.get("width_share") or 1.0)
        width = max(48.0, base_width * share)
        natural_ratio = fr.get("ratio") or None
        if fr.get("preview_layout") == "single_banner_image":
            # CSS: 40px inline padding, 20px grid gap, 1.3fr/1fr; one column <=1000px.
            inner = max(0, base_width - 80)
            cell = inner if side["viewport"] <= 1000 else max(0, inner - 20) / 2.3
            width = max(1.0, min(276.0, cell - 24))
            eff_ratio = natural_ratio
            height = width / eff_ratio if eff_ratio else None
            approx = True
            kind = "ratio"
        elif side.get("h"):
            height = float(side["h"])
            eff_ratio = width / height if height > 0 else natural_ratio
            approx = not bool(side.get("exact"))
            kind = side.get("kind") or "manual"
        else:
            eff_ratio = natural_ratio
            height = width / eff_ratio if eff_ratio else None
            approx = bool(fr.get("approx"))
            kind = "ratio"
        files = up.recommended_file(width, eff_ratio)
        fr.update({
            "fit_explicit": placement["fit_explicit"],
            "placement": True, "slot_name": placement["name"], "layout_label": placement["layout_label"],
            "w_px": int(width + 0.5), "h_px": int(height + 0.5) if height else None,
            "ratio": round(eff_ratio, 4) if eff_ratio else fr.get("ratio"),
            "ratio_text": _ratio_text(eff_ratio) if eff_ratio else fr.get("ratio_text"),
            "approx": approx, "rec": list(files["rec"]), "min": list(files["min"]), "free": False,
            "ref_viewport": side["viewport"], "kind": kind,
            "size_text": f"حدود {_px(width)}×{_px(height)} پیکسل" + (" (تقریبی)" if approx else "") if height else f"عرض حدود {_px(width)} پیکسل",
            "crop_note": (
                "حداقل ارتفاع دستی برای این دستگاه تنظیم شده است (تقریبی؛ چون حداقل ارتفاع می‌تواند با محتوا بیشتر شود). ابعاد پیشنهادی فایل ۲ برابر عرض نمایش برای صفحه‌های رتینا محاسبه شده است."
                if kind == "manual"
                else (fr.get("note") or "")
            ),
        })
    return frames


def _ratio_text(value: float) -> str:
    from apps.core.utils import to_fa_digits

    return to_fa_digits(f"{value:.2f}".rstrip("0").rstrip(".")).replace(".", "٫") + ":۱"


_RESOLVERS = {
    "product_image": _product_frames, "category_image": _category_frames, "brand_logo": _brand_frames, "collection_image": _collection_frames,
    "journal_cover": _journal_frames, "hero_desktop": _hero_frames, "banner_desktop": _banner_frames, "story_item": _story_frames,
}


def slot_has_frames(slot: str) -> bool:
    return slot in _RESOLVERS or slot in ("hero_mobile", "banner_mobile")


def resolve_frames(slot: str, store=None, sections=None, target=None, slot_index: int | None = None) -> list[dict]:
    """The frames a picture uploaded to ``slot`` is shown in for this store (empty list: the guide falls back to its static ratio).

    ``target`` — the Section the picture is being added to (media form). A linked image is shown in the real frame of ITS Cell; every other
    slot keeps its resolver (the placement only adds the real width of the target Section where the frame depends on it)."""
    if store is None and sections is None:
        return []
    if not slot_has_frames(slot):
        return []
    if target is not None and getattr(target, "section_key", "") == "linked_image" and slot in ("banner_desktop", "banner_mobile"):
        frame = _placement_frame(target, mobile=(slot == "banner_mobile"))
        if frame is not None:
            return [frame]
    sections = _store_sections(store) if sections is None else sections
    target_key = getattr(target, "section_key", "") if target is not None else ""
    hero_sections = [target] if target is not None and target_key in ("hero_banner", "image_slider") else sections
    banner_sections = [target] if target is not None and target_key in ("single_banner", "multi_banner") else sections
    if slot == "hero_mobile":
        frames = _hero_frames(hero_sections, mobile=True)
    elif slot == "hero_desktop":
        frames = _hero_frames(hero_sections, mobile=False)
    elif slot == "banner_mobile":
        frames = _banner_frames(banner_sections, mobile=True, slot_index=slot_index)
    elif slot == "banner_desktop":
        frames = _banner_frames(banner_sections, mobile=False, slot_index=slot_index)
    else:
        resolver = _RESOLVERS.get(slot)
        frames = resolver(sections) if resolver else []
    if slot == "product_image":
        frames.append(_frame("صفحهٔ کالا (گالری)", (1, 1), fit="contain", approx=False, note="در طرحِ «مد» ۳:۴ است"))
    merged = _merge(frames)
    if target is not None and slot in ("hero_desktop", "hero_mobile", "banner_desktop", "banner_mobile") \
            and getattr(target, "section_key", "") in ("hero_banner", "image_slider", "single_banner", "multi_banner"):
        merged = _augment_with_placement(merged, slot, target)
    return merged
