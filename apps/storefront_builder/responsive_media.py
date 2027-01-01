"""RastiSi Unified Responsive Media Specification — Single Source of Truth.

This module is the central authority that connects:
- ``apps.core.image_specs`` (slot limits, formats, server-enforced byte/pixel caps)
- ``apps.storefront_builder.upload_frames`` (store template + section-variant geometry)
- ``apps.storefront_builder.upload_placement`` (R4 Container / Cell / Column / Gap / Padding / Width%)
- ``apps.storefront_builder.image_display`` (display roles and default object-fit policies)
- Deterministic Desktop / Mobile / Tablet media selection and safe fallback policy
- Centralized validation & compatibility thresholds shared by Backend and Frontend (``image_guide.js``)

Design invariants:
- Read-only: never mutates files, layouts, or settings, and never provisions a Draft layout.
- Tenant-isolated: all layout lookups are strictly scoped to the provided ``store``.
- Draft vs. Published separation: ``mode="draft"`` (default for Studio/forms) vs. ``mode="published"``
  (for live published storefront rendering).
- Zero ratio/dimension contradiction: recommended aspect ratio is always derived directly from
  the resolved geometry or recommended ``(w, h)`` pair.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import ceil

from apps.core.image_specs import SPECS
from apps.storefront_builder import upload_frames, upload_placement

#: Canonical responsive breakpoints matching storefront_builder.css & home.css
MOBILE_MAX_VW = upload_placement.PHONE_MAX_VW   # 680px — <= 680px uses mobile media
TABLET_MAX_VW = upload_placement.STACK_MAX_VW   # 1000px — 681..1000px tablet range (uses desktop media safely)
DESKTOP_REF_VW = upload_placement.REF_DESKTOP_VW
MOBILE_REF_VW = upload_placement.REF_MOBILE_VW

#: Centralized non-blocking compatibility warning thresholds (shared verbatim with image_guide.js)
VALIDATION_POLICY = {
    "ratio_tolerance_pct": 0.15,        # <= 15% ratio difference is treated as compatible (avoids noise on rounding)
    "max_cover_crop_warn": 0.18,        # > 18% crop in cover mode triggers yellow warning
    "max_contain_empty_warn": 0.35,     # > 35% unused frame area in safe-fallback contain mode triggers yellow warning
    "extreme_ratio_high": 4.0,          # > 4:1 ratio warning
    "extreme_ratio_low": 0.25,          # < 1:4 ratio warning
    "retina_ratio_warn": 0.60,          # < 60% of recommended width triggers soft retina quality warning
    "low_bitrate_bpp": 0.035,           # JPEG/WebP severe compression heuristic
}

#: Slots that support paired Desktop + Mobile uploads
DUAL_SLOTS: dict[str, tuple[str, str]] = {
    "hero": ("hero_desktop", "hero_mobile"),
    "banner": ("banner_desktop", "banner_mobile"),
    "popup": ("popup_desktop", "popup_mobile"),
}

#: Peer slot mapping for cross-device fallback compatibility evaluation
PEER_SLOT: dict[str, str] = {
    "hero_desktop": "hero_mobile",
    "hero_mobile": "hero_desktop",
    "banner_desktop": "banner_mobile",
    "banner_mobile": "banner_desktop",
    "popup_desktop": "popup_mobile",
    "popup_mobile": "popup_desktop",
}


@dataclass(frozen=True)
class ResponsiveMediaSelection:
    """Deterministic device selection result for a dual-image media item (HeroSlide / PromotionalBanner)."""

    desktop_url: str
    mobile_url: str
    effective_desktop_url: str
    effective_mobile_url: str
    mode: str                 # "both" | "desktop_only" | "mobile_only" | "empty"
    desktop_fit: str          # "cover" | "contain"
    mobile_fit: str           # "cover" | "contain"
    tablet_source: str        # "desktop" | "mobile_fallback" | "empty"
    has_desktop: bool
    has_mobile: bool
    has_any: bool

    def as_dict(self) -> dict:
        return asdict(self)


def resolve_responsive_pair(item, *, default_fit: str = "cover") -> ResponsiveMediaSelection:
    """Deterministic Desktop/Mobile/Tablet media resolution (Section 5.2).

    - Both exist: desktop -> desktop_url, mobile -> mobile_url, tablet -> desktop_url.
    - Desktop only: desktop -> desktop_url, mobile -> desktop_url with safe ``contain`` (no forced crop).
    - Mobile only: mobile -> mobile_url, desktop -> mobile_url with safe ``contain`` (no forced crop/stretch).
    - Empty: empty state.
    """
    desktop_url = (getattr(item, "desktop_image_url", "") or "").strip() if item is not None else ""
    mobile_url = (getattr(item, "mobile_image_url", "") or "").strip() if item is not None else ""
    has_desktop = bool(desktop_url)
    has_mobile = bool(mobile_url)

    if has_desktop and has_mobile:
        return ResponsiveMediaSelection(
            desktop_url=desktop_url,
            mobile_url=mobile_url,
            effective_desktop_url=desktop_url,
            effective_mobile_url=mobile_url,
            mode="both",
            desktop_fit=default_fit,
            mobile_fit=default_fit,
            tablet_source="desktop",
            has_desktop=True,
            has_mobile=True,
            has_any=True,
        )
    if has_desktop:
        return ResponsiveMediaSelection(
            desktop_url=desktop_url,
            mobile_url="",
            effective_desktop_url=desktop_url,
            effective_mobile_url=desktop_url,
            mode="desktop_only",
            desktop_fit=default_fit,
            mobile_fit="contain",
            tablet_source="desktop",
            has_desktop=True,
            has_mobile=False,
            has_any=True,
        )
    if has_mobile:
        return ResponsiveMediaSelection(
            desktop_url="",
            mobile_url=mobile_url,
            effective_desktop_url=mobile_url,
            effective_mobile_url=mobile_url,
            mode="mobile_only",
            desktop_fit="contain",
            mobile_fit=default_fit,
            tablet_source="mobile_fallback",
            has_desktop=False,
            has_mobile=True,
            has_any=True,
        )
    return ResponsiveMediaSelection(
        desktop_url="",
        mobile_url="",
        effective_desktop_url="",
        effective_mobile_url="",
        mode="empty",
        desktop_fit=default_fit,
        mobile_fit=default_fit,
        tablet_source="empty",
        has_desktop=False,
        has_mobile=False,
        has_any=False,
    )


@dataclass(frozen=True)
class ResponsiveMediaSpec:
    """Unified specification output for a media slot in a specific store/template/layout context."""

    slot_key: str
    device_type: str               # "desktop" | "mobile" | "shared"
    breakpoint_px: int | None
    store_id: int | None
    template_slug: str
    layout_mode: str               # "draft" | "published" | "static"
    layout_revision: int | None
    effective_display_width: int | None
    effective_display_height: int | None
    aspect_ratio: float
    aspect_ratio_label: str
    recommended_width: int
    recommended_height: int
    minimum_width: int
    minimum_height: int
    allowed_formats: tuple[str, ...]
    max_bytes: int
    max_enforced: bool
    max_pixels: int
    rendering_policy: str          # "cover" | "contain" | "natural"
    fallback_policy: str           # "safe_contain" | "none"
    geometry_type: str             # "fixed" | "fluid" | "content_driven"
    is_approximate: bool
    source: str                    # "placement" | "template_frame" | "static_spec"
    frames: list[dict] = field(default_factory=list)
    validation_policy: dict = field(default_factory=lambda: dict(VALIDATION_POLICY))

    def as_dict(self) -> dict:
        return asdict(self)


def _format_ratio_label(w: float, h: float) -> str:
    if not w or not h:
        return "آزاد"
    r = w / h
    # Check clean small integer ratios within 1% tolerance
    for num, den in ((1, 1), (4, 3), (3, 4), (16, 9), (16, 10), (16, 7), (3, 2), (2, 3), (5, 2), (6, 5), (5, 6), (4, 5), (5, 4), (2, 1), (3, 1)):
        if abs(r - (num / den)) <= 0.015 * (num / den):
            return f"{num}:{den}"
    text = f"{r:.2f}".rstrip("0").rstrip(".")
    return f"{text}:1"


def _store_layout_meta(store, mode: str = "draft") -> tuple[str, int | None, list]:
    """Read-only lookup of store's template slug, layout revision, and active sections."""
    if store is None:
        return ("default", None, [])
    from .models import StorefrontLayout, StorefrontSection

    layout = StorefrontLayout.objects.filter(store=store).select_related("draft_version", "published_version").first()
    if layout is None:
        return ("default", None, [])
    if mode == "published":
        version = layout.published_version
    else:
        version = layout.draft_version or layout.published_version
    if version is None:
        return ("default", None, [])
    cfg = version.effective_appearance_config() if hasattr(version, "effective_appearance_config") else {}
    template_slug = str((cfg or {}).get("template_slug") or "modern")
    revision = getattr(version, "edit_revision", None) or getattr(version, "version_number", None)
    sections = list(StorefrontSection.objects.filter(page__version=version, is_active=True).order_by("page_id", "order", "id"))
    return (template_slug, revision, sections)


def resolve_responsive_media_spec(
    slot_key: str,
    *,
    store=None,
    sections=None,
    target=None,
    mode: str = "draft",
    slot_index: int | None = None,
    layout_meta: tuple[str, int | None, list] | None = None,
) -> ResponsiveMediaSpec | None:
    """Resolve the authoritative ResponsiveMediaSpec for ``slot_key`` in the given store/layout context."""
    base = SPECS.get(slot_key)
    if base is None:
        return None

    device_type = "mobile" if slot_key.endswith("_mobile") else ("desktop" if slot_key.endswith("_desktop") else "shared")
    breakpoint_px = MOBILE_MAX_VW if device_type == "mobile" else (DESKTOP_REF_VW if device_type == "desktop" else None)

    template_slug = "default"
    layout_revision = None
    needs_frames = upload_frames.slot_has_frames(slot_key)
    if layout_meta is not None:
        template_slug, layout_revision, cached_sections = layout_meta
        if sections is None:
            sections = cached_sections
    elif needs_frames and sections is None and store is not None:
        template_slug, layout_revision, sections = _store_layout_meta(store, mode=mode)
    elif needs_frames and store is not None:
        template_slug, layout_revision, _ = _store_layout_meta(store, mode=mode)

    frames = []
    if needs_frames and (store is not None or sections is not None):
        frames = upload_frames.resolve_frames(
            slot_key, store=store, sections=sections, target=target, slot_index=slot_index
        )

    primary = next((f for f in frames if not f.get("approx")), frames[0] if frames else None)
    placed = next((f for f in frames if f.get("placement")), None)

    rec_w, rec_h = base.recommended
    min_w, min_h = base.minimum
    disp_w, disp_h = None, None
    is_approx = False
    geometry_type = "fixed"
    source = "static_spec"
    rendering_policy = "contain" if slot_key in ("brand_logo", "shop_logo", "footer_badge", "favicon", "product_image", "popup_desktop", "popup_mobile") else "cover"

    if placed is not None:
        rec_w, rec_h = int(placed["rec"][0]), int(placed["rec"][1])
        min_w, min_h = int(placed["min"][0]), int(placed["min"][1])
        disp_w = placed.get("w_px")
        disp_h = placed.get("h_px")
        is_approx = bool(placed.get("approx"))
        if placed.get("free"):
            geometry_type = "content_driven"
            rendering_policy = "natural"
        elif is_approx:
            geometry_type = "fluid"
        else:
            geometry_type = "fixed"
        rendering_policy = placed.get("fit") or rendering_policy
        source = "placement"
    elif primary is not None:
        is_approx = bool(primary.get("approx"))
        geometry_type = "fluid" if is_approx else "fixed"
        rendering_policy = primary.get("fit") or rendering_policy
        ratio_val = float(primary["ratio"])
        # Derive recommended dimensions directly from primary frame ratio so ratio & dimensions never contradict
        if ratio_val > 0:
            share = float(primary.get("width_share") or 1.0)
            rec_w = max(120, int(round(base.recommended[0] * share)))
            rec_h = max(1, int(round(rec_w / ratio_val)))
            min_w = max(80, int(round(base.minimum[0] * share)))
            min_h = max(1, int(round(min_w / ratio_val)))
        source = "template_frame"

    if geometry_type == "content_driven" or not rec_h:
        aspect_ratio = float(primary["ratio"]) if primary else (base.recommended[0] / base.recommended[1])
        aspect_ratio_label = "آزاد"
    else:
        aspect_ratio = round(rec_w / rec_h, 4)
        aspect_ratio_label = _format_ratio_label(rec_w, rec_h)

    fallback_policy = "safe_contain" if slot_key in PEER_SLOT else "none"

    return ResponsiveMediaSpec(
        slot_key=slot_key,
        device_type=device_type,
        breakpoint_px=breakpoint_px,
        store_id=getattr(store, "pk", None),
        template_slug=template_slug,
        layout_mode=mode if store is not None else "static",
        layout_revision=layout_revision,
        effective_display_width=disp_w,
        effective_display_height=disp_h,
        aspect_ratio=aspect_ratio,
        aspect_ratio_label=aspect_ratio_label,
        recommended_width=rec_w,
        recommended_height=rec_h,
        minimum_width=min_w,
        minimum_height=min_h,
        allowed_formats=tuple(base.formats),
        max_bytes=base.max_bytes,
        max_enforced=base.max_enforced,
        max_pixels=base.max_pixels,
        rendering_policy=rendering_policy,
        fallback_policy=fallback_policy,
        geometry_type=geometry_type,
        is_approximate=is_approx,
        source=source,
        frames=frames,
    )


def read_effective_image_dimensions(file_obj) -> tuple[int, int] | None:
    """Return effective (width, height) honoring EXIF orientation (tags 5, 6, 7, 8 swap axes).

    Rewinds the stream so callers can still validate or save the untouched bytes.
    """
    from PIL import Image

    if not file_obj:
        return None
    try:
        file_obj.seek(0)
    except Exception:
        pass
    try:
        with Image.open(file_obj) as img:
            w, h = img.size
            exif = img.getexif() if hasattr(img, "getexif") else None
            orientation = exif.get(274) if exif else None
            if orientation in (5, 6, 7, 8):
                w, h = h, w
            return (int(w), int(h))
    except Exception:
        return None
    finally:
        try:
            file_obj.seek(0)
        except Exception:
            pass


def _crop_metrics(width: int, height: int, target_ratio: float, fit: str, zoom: float = 1.0) -> tuple[float, float]:
    """Exact mathematical mirror of image_guide.js crop(iw, ih, fw, fh, fit, zoom)."""
    fw, fh = float(target_ratio), 1.0
    iw, ih = float(width), float(height)
    z = float(zoom) if zoom and zoom > 0 else 1.0
    s = (max(fw / iw, fh / ih) if fit == "cover" else min(fw / iw, fh / ih)) * z
    vw = min(1.0, fw / (iw * s))
    vh = min(1.0, fh / (ih * s))
    drawn = min(1.0, (iw * s) / fw) * min(1.0, (ih * s) / fh)
    return max(0.0, 1.0 - vw * vh), max(0.0, 1.0 - drawn)


def evaluate_image_compatibility(
    width: int,
    height: int,
    spec: ResponsiveMediaSpec,
    *,
    is_fallback: bool = False,
) -> dict:
    """Server-side compatibility evaluation mirroring ``image_guide.js`` (never raises blocking errors).

    Returns ``{"status": "ok" | "warn", "reasons": [str, ...], "recommended_label": str}``.
    """
    from apps.core.utils import to_fa_digits as fa

    reasons: list[str] = []
    rec_label = (
        f"عرض {fa(spec.recommended_width)} × ارتفاع {fa(spec.recommended_height)} پیکسل"
        if spec.recommended_height
        else f"عرض {fa(spec.recommended_width)} پیکسل"
    )
    if not width or not height:
        return {"status": "warn", "reasons": ["ابعاد تصویر قابل تشخیص نیست."], "recommended_label": rec_label}

    # 1. Resolution check (mirrors image_guide.js min + retina_ratio_warn thresholds)
    if width < spec.minimum_width or (spec.minimum_height and height < spec.minimum_height):
        if spec.device_type == "desktop":
            reasons.append(
                f"وضوح این تصویر برای نمایش در دسکتاپ پایین است. برای کیفیت بهتر، تصویری با ابعاد پیشنهادی انتخاب کنید ({rec_label})."
            )
        elif spec.device_type == "mobile":
            reasons.append(
                f"وضوح این تصویر برای نمایش در موبایل پایین است. برای کیفیت بهتر، از ابعاد پیشنهادی استفاده کنید ({rec_label})."
            )
        else:
            reasons.append(
                f"وضوح تصویر از حداقل پیشنهادی کمتر است؛ برای کیفیت بهتر از ابعاد پیشنهادی استفاده کنید ({rec_label})."
            )
    elif spec.recommended_width and width < spec.recommended_width * VALIDATION_POLICY["retina_ratio_warn"]:
        reasons.append(
            f"برای نمایش شفاف‌تر در نمایشگرهای باکیفیت، تصویر نزدیک به {rec_label} پیشنهاد می‌شود."
        )

    # 2. Extreme aspect ratio check (mirrors image_guide.js extreme_ratio_high / extreme_ratio_low)
    img_ratio = width / height
    ratio_warned = False
    if img_ratio > VALIDATION_POLICY["extreme_ratio_high"] or img_ratio < VALIDATION_POLICY["extreme_ratio_low"]:
        reasons.append(
            "نسبت تصویر بسیار کشیده است و ممکن است در این جایگاه خیلی کوچک یا ناقص دیده شود."
        )
        ratio_warned = True

    # 3. Aspect ratio / safe-contain / cover occupancy check (supports multi-frame parity with image_guide.js)
    dev_name = "موبایل" if spec.device_type == "mobile" else ("دسکتاپ" if spec.device_type == "desktop" else "این جایگاه")
    eval_frames = []
    if spec.frames:
        for f in spec.frames:
            if f.get("shape") == "circle" or f.get("free"):
                continue
            r_val = float(f.get("ratio") or 0)
            if r_val > 0:
                eval_frames.append((r_val, str(f.get("fit") or spec.rendering_policy or "cover"), float(f.get("zoom") or 1.0), bool(f.get("fit_explicit"))))
    elif spec.geometry_type != "content_driven" and spec.aspect_ratio > 0:
        eval_frames.append((float(spec.aspect_ratio), str(spec.rendering_policy or "cover"), 1.0, False))
    for target_ratio, frame_fit, zoom, fit_explicit in eval_frames:
        if ratio_warned:
            break
        effective_fit = "contain" if is_fallback and not fit_explicit else frame_fit
        effective_zoom = 1.0 if is_fallback else (float(zoom) if zoom and zoom > 0 else 1.0)
        rel_diff = abs(img_ratio - target_ratio) / target_ratio
        if rel_diff <= VALIDATION_POLICY["ratio_tolerance_pct"]:
            continue
        crop_share, empty_share = _crop_metrics(width, height, target_ratio, effective_fit, effective_zoom)
        if is_fallback and not fit_explicit:
            if empty_share > VALIDATION_POLICY["max_contain_empty_warn"]:
                reasons.append(
                    f"این تصویر برای نمایش در {dev_name} مناسب نیست و ممکن است بسیار کوچک دیده شود. ابعاد پیشنهادی: {rec_label}"
                )
                ratio_warned = True
        elif effective_fit == "cover":
            if crop_share > VALIDATION_POLICY["max_cover_crop_warn"]:
                reasons.append(
                    f"نسبت ابعاد این تصویر با کادر {dev_name} هماهنگ نیست و ممکن است بخشی از لبه‌ها بریده شود. ابعاد پیشنهادی: {rec_label}"
                )
                ratio_warned = True
        elif effective_fit == "contain":
            if empty_share > VALIDATION_POLICY["max_contain_empty_warn"]:
                reasons.append(
                    f"نسبت ابعاد این تصویر با کادر {dev_name} تفاوت زیادی دارد و ممکن است بسیار کوچک دیده شود (کل تصویر بدون برش نمایش داده می‌شود). ابعاد پیشنهادی: {rec_label}"
                )
                ratio_warned = True
            elif effective_zoom > 1.0 and crop_share > VALIDATION_POLICY["max_cover_crop_warn"]:
                reasons.append(
                    f"نسبت ابعاد این تصویر با کادر {dev_name} و بزرگ‌نمایی فعلی هماهنگ نیست و ممکن است بخشی از لبه‌ها بریده شود. ابعاد پیشنهادی: {rec_label}"
                )
                ratio_warned = True

    return {
        "status": "warn" if reasons else "ok",
        "reasons": reasons,
        "recommended_label": rec_label,
    }


def audit_rollback_compatibility() -> dict:
    """RM-06: Non-destructive preflight audit before rolling back to pre-unification code (4c64df69).

    Legacy code required ``desktop_image`` on HeroSlide and PromotionalBanner. Any ``mobile_only``
    record created under the unified system cannot be represented or edited safely in legacy code.
    This audit NEVER deletes, overwrites, or mutates any record or file; it reports blockers so
    rollback can halt atomically with clear remediation steps.
    """
    from apps.content.models import HeroSlide, PromotionalBanner

    blockers = []
    for model_cls, label in ((HeroSlide, "HeroSlide"), (PromotionalBanner, "PromotionalBanner")):
        qs = model_cls.objects.select_related("store", "desktop_asset", "mobile_asset").all()
        for obj in qs:
            sel = resolve_responsive_pair(obj)
            if sel.mode == "mobile_only":
                blockers.append({
                    "model": label,
                    "id": obj.pk,
                    "store_slug": getattr(obj.store, "slug", ""),
                    "section_id": obj.section_id,
                    "title": obj.title or "",
                    "mode": sel.mode,
                    "reason": "رکورد فقط دارای تصویر موبایل است و در نسخه قبلی (پیش از یکپارچه‌سازی) نمایش یا ویرایش نمی‌شود.",
                })
    return {
        "rollback_safe": len(blockers) == 0,
        "blocker_count": len(blockers),
        "blockers": blockers,
    }
