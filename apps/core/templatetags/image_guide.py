import json

from django import template
from django.utils.html import format_html, format_html_join

from apps.core.image_specs import SPECS
from apps.core.utils import to_fa_digits

register = template.Library()

#: Pillow format names the SERVER really accepts per guide format label (see apps.core.image_validation / forms)
_PIL_BY_LABEL = {"JPG": "JPEG", "PNG": "PNG", "WebP": "WEBP", "ICO": "ICO"}
#: only the product path also checks the filename extension (product_image_service.ALLOWED_EXTENSIONS)
_EXT_CHECKED = {"product_image": [".jpg", ".jpeg", ".png", ".webp"]}


def _dim(w, h) -> str:
    """«W×H پیکسل», or only the width when the height is free (a picture that keeps its own ratio)."""
    return f"{to_fa_digits(w)}×{to_fa_digits(h)} پیکسل" if h else f"عرض {to_fa_digits(w)} پیکسل"


def _dim_rtl(w, h) -> str:
    """Clear unambiguous RTL dimension label: «عرض ۱۹۲۰ × ارتفاع ۷۶۶ پیکسل»."""
    if h:
        return f"عرض {to_fa_digits(w)} × ارتفاع {to_fa_digits(h)} پیکسل"
    return f"عرض {to_fa_digits(w)} پیکسل (ارتفاع آزاد)"


def _dim_copy(w, h) -> str:
    return f"{w}×{h}" if h else f"{w}px"


def _fmt_ratio(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return to_fa_digits(text).replace(".", "٫")


def _resolve_unified_spec(spec_key: str, context):
    """Resolve ResponsiveMediaSpec via the Single Source of Truth (read-only; cached once per request)."""
    from apps.storefront_builder.responsive_media import _store_layout_meta, resolve_responsive_media_spec
    from apps.storefront_builder.upload_frames import slot_has_frames

    request = context.get("request") if hasattr(context, "get") else None
    store = getattr(request, "store", None)
    explicit = context.get("guide_sections") if hasattr(context, "get") else None
    slot_index = context.get("guide_slot_index") if hasattr(context, "get") else None
    # RM-F02: R4 section media forms pass explicit Draft guide_sections -> mode="draft";
    # store-wide Shared Dashboard forms immediately update the Published storefront -> mode="published"
    # (falling back to draft only when no published version exists yet).
    mode = context.get("guide_mode") if hasattr(context, "get") else None
    if mode not in ("draft", "published"):
        mode = "draft" if explicit is not None else "published"

    layout_meta = None
    if store is not None and slot_has_frames(spec_key):
        if request is not None:
            cache = getattr(request, "_rm_layout_meta_by_mode", None)
            if cache is None:
                cache = {}
                request._rm_layout_meta_by_mode = cache
            if mode not in cache:
                meta = _store_layout_meta(store, mode=mode)
                if mode == "published" and not meta[2]:
                    meta = _store_layout_meta(store, mode="draft")
                cache[mode] = meta
            layout_meta = cache[mode]
        else:
            layout_meta = _store_layout_meta(store, mode=mode)
            if mode == "published" and not layout_meta[2]:
                layout_meta = _store_layout_meta(store, mode="draft")
        if explicit is None and slot_has_frames(spec_key):
            explicit = layout_meta[2]

    target = explicit[0] if (context.get("guide_sections") and len(context.get("guide_sections")) == 1) else None
    return resolve_responsive_media_spec(
        spec_key,
        store=store,
        sections=explicit,
        target=target,
        mode=mode,
        slot_index=slot_index,
        layout_meta=layout_meta,
    )


@register.simple_tag(takes_context=True)
def image_guide(context, key, input_name="", confirm="", hide_common=""):
    """راهنمای یکپارچه و سادهٔ تصویر کنار فرم آپلود — متصل به منبع حقیقت مشترک (ResponsiveMediaSpec).

    به‌صورت پیش‌فرض فقط ابعاد پیشنهادی، دکمهٔ کپی ابعاد و محدودیت‌های ضروری نمایش داده می‌شوند و بخش
    «راهنمای بیشتر تصاویر» بسته است تا فرم‌ها خلوت و کاربردی بمانند."""
    spec = SPECS.get(key)
    if spec is None:
        return ""

    unified = _resolve_unified_spec(key, context)
    frames = unified.frames if unified is not None else []
    w = unified.recommended_width if unified is not None else spec.recommended[0]
    h = unified.recommended_height if unified is not None else spec.recommended[1]
    mw = unified.minimum_width if unified is not None else spec.minimum[0]
    mh = unified.minimum_height if unified is not None else spec.minimum[1]

    size_note = f"حداکثر {to_fa_digits(format(spec.max_mb, 'g'))} مگابایت" + (" (اعمال می‌شود)" if spec.max_enforced else " (توصیه)")
    primary = next((f for f in frames if not f["approx"]), frames[0] if frames else None)
    placed = next((f for f in frames if f.get("placement")), None)

    is_free = bool(placed is not None and placed.get("free"))
    is_approx = bool(unified.is_approximate) if unified is not None else False

    if is_free:
        ratio_text = "ارتفاع آزاد — هر نسبتی بدون برش نمایش داده می‌شود"
    elif primary is not None:
        ratio_text = f"{_fmt_ratio(primary['ratio'])} به ۱ (عرض به ارتفاع)" + (" — تقریبی" if primary.get("approx") else "")
        if len({f["ratio"] for f in frames}) > 1:
            ratio_text += " — قاب‌های این فروشگاه متفاوت‌اند؛ سوژه را وسط بگذارید و حاشیهٔ امن بدهید"
    else:
        ratio_text = to_fa_digits(spec.ratio)

    common_rows = [
        ("فرمت", "، ".join(spec.formats) + (" — شفافیت توصیه می‌شود" if spec.transparent else "")),
        ("حجم", size_note),
        ("ناحیهٔ امن", spec.safe_area),
    ]
    if placed is not None:
        where = placed["slot_name"] + (f" — چیدمان «{placed['layout_label']}»" if placed.get("layout_label") else "")
        rows = [
            ("جایگاه واقعی", where),
            (f"اندازهٔ نمایش (صفحهٔ {to_fa_digits(placed['ref_viewport'])}px)", placed["size_text"]),
            ("نسبتِ پیشنهادی", ratio_text),
            ("وضوحِ پیشنهادیِ فایل", f"{_dim(w, h)} (دو برابرِ اندازهٔ نمایش، برای صفحه‌های رتینا؛ بزرگ‌تر لازم نیست)"),
            ("حداقل وضوحِ قابل‌قبول", f"{_dim(mw, mh)} (اندازهٔ نمایش در تراکم عادی)"),
            ("وضعیت برش", placed["crop_note"]),
        ] + common_rows + [("متنِ جایگزین (alt)", spec.alt_hint)]
    else:
        rows = [
            ("کاربرد", spec.usage),
            ("نسبتِ پیشنهادی", ratio_text),
            ("ابعادِ پیشنهادی", f"{to_fa_digits(w)}×{to_fa_digits(h)} پیکسل"),
            ("حداقل وضوح", f"{to_fa_digits(mw)}×{to_fa_digits(mh)} پیکسل"),
        ] + common_rows + [("برش", spec.crop), ("متنِ جایگزین (alt)", spec.alt_hint)]
    if spec.extra:
        rows.append(("نکته", spec.extra))

    rw, rh = (int(x) for x in spec.ratio.split(":"))
    shown_ratio = (w / h) if (w and h and not is_free) else (primary["ratio"] if primary else rw / rh)

    from apps.storefront_builder.responsive_media import PEER_SLOT, VALIDATION_POLICY

    device_type = unified.device_type if unified is not None else (
        "mobile" if key.endswith("_mobile") else ("desktop" if key.endswith("_desktop") else "shared")
    )
    data = {
        "key": spec.key,
        "device": device_type,
        "peerSlot": PEER_SLOT.get(spec.key, ""),
        "ratio": [w, h] if (w and h and not is_free) else [rw, rh],
        "min": [mw, mh],
        "rec": [w, h],
        "recRtl": _dim_rtl(w, h),
        "approx": is_approx,
        "free": is_free,
        "maxBytes": spec.max_bytes,
        "maxEnforced": spec.max_enforced,
        "formats": list(spec.formats),
        "label": spec.label,
        "pil": [_PIL_BY_LABEL[f] for f in spec.formats if f in _PIL_BY_LABEL],
        "exts": _EXT_CHECKED.get(spec.key),
        "maxPixels": spec.max_pixels,
        "frames": frames,
        "contain": spec.key in ("brand_logo", "shop_logo", "footer_badge", "favicon", "popup_desktop", "popup_mobile"),
        "fallbackPolicy": unified.fallback_policy if unified is not None else "none",
        "validationPolicy": VALIDATION_POLICY,
    }
    if key == "product_image":
        from apps.catalog.services.product_image_service import MAX_DIMENSION

        data["displayMaxEdge"] = MAX_DIMENSION

    title = f"تصویر {placed['label']}" if placed is not None else spec.label
    body = format_html_join("", "<dt>{}</dt><dd>{}</dd>", rows)
    frame_list = ""
    if frames:
        frame_list = format_html(
            '<div class="imgguide-frames-note"><strong>در قالب فعلی شما این تصویر در این قاب‌ها دیده می‌شود:</strong><ul>{}</ul></div>',
            format_html_join("", "<li>{}</li>", [
                ((f"{f['label']} — {f['size_text']}" if f.get("placement") else f"{f['label']} — {_fmt_ratio(f['ratio'])}:۱"
                  + (" (تقریبی)" if f["approx"] else ""))
                 + (" — " + "، ".join(f["used_by"]) if f["used_by"] else ""),)
                for f in frames
            ]),
        )

    rec_display = _dim_rtl(w, h) + (" (تقریبی)" if is_approx and not is_free else "")
    copy_value = _dim_copy(w, h)
    limits_html = ""
    if not hide_common:
        limits_html = format_html(
            '<div class="imgguide-limits">فرمت‌های مجاز: {} • حداکثر {} مگابایت</div>',
            "، ".join(spec.formats),
            to_fa_digits(format(spec.max_mb, "g")),
        )

    return format_html(
        '<section class="imgguide" data-image-guide="{}" data-input-name="{}" data-device="{}" data-spec="{}"{} aria-label="راهنمای تصویر: {}">'
        '<div class="imgguide-head">'
        '<div class="imgguide-rec-row">'
        '<span class="imgguide-rec-label">ابعاد پیشنهادی: <strong class="imgguide-dim-text">{}</strong></span>'
        '<button type="button" class="imgguide-copy" data-copy-dim="{}" title="کپی ابعاد پیشنهادی" aria-label="کپی ابعاد پیشنهادی">کپی ابعاد</button>'
        '</div>'
        '{}'
        '</div>'
        '<div class="imgguide-spec">'
        '<button type="button" class="imgguide-toggle" aria-expanded="false">راهنمای بیشتر تصاویر</button>'
        '<div class="imgguide-spec-body" hidden>'
        '<h4 class="imgguide-title">راهنمای تصویر: {}</h4>'
        '<div class="imgguide-body"><div class="imgguide-wire" style="aspect-ratio:{}" aria-hidden="true">'
        '<span class="imgguide-safe"></span><span class="imgguide-ratio">{}</span></div>'
        '<dl>{}</dl></div>{}</div></div>'
        '<div class="imgguide-live" role="status" aria-live="polite"></div>{}</section>',
        spec.key,
        input_name,
        device_type,
        json.dumps(data, ensure_ascii=False),
        format_html(' data-confirm-event="{}"', confirm) if confirm else "",
        title,
        rec_display,
        copy_value,
        limits_html,
        title,
        f"{shown_ratio:.4f}",
        "آزاد" if is_free else _fmt_ratio(shown_ratio) + ":۱",
        body,
        frame_list,
        format_html(
            '<div class="imgguide-transfer" hidden>'
            '<p role="status" aria-atomic="true"></p>'
            '<progress aria-label="پیشرفت ارسال تصاویر" hidden></progress></div>'
        ) if confirm else "",
    )
