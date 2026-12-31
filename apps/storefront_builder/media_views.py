"""ویوهای مدیریتِ رسانه‌یِ مخصوصِ یک section — اسلایدهایِ اسلایدرِ اصلی
(``HeroSlide``) و بنرها (``PromotionalBanner``)، هر دو از داخلِ سازنده
بصری، مقیّد به یک نمونه‌یِ مشخص از section (نه فهرستِ سراسریِ فروشگاه).

این ماژول عمداً از ``views.py`` جدا نگه داشته شده — منطقِ CRUD رسانه با
منطقِ CRUD خودِ section کاملاً متفاوت است (آپلودِ فایل، دو مدلِ مختلف)،
اما هر دو مدل (``HeroSlide``/``PromotionalBanner``) از نظرِ شکلِ فرم آنقدر
شبیه‌هم‌اند که یک پیاده‌سازیِ عمومیِ واحد (پارامتری‌شده با ``kind``) به‌جایِ
دو کپیِ تقریباً یکسان انتخاب شده — دقیقاً همان اصلِ «بدون معماریِ یک‌بارمصرفِ
جداگانه برایِ هر section جدید» که مستندسازیِ ``section_registry.py`` تأکید
می‌کند.

قوانینِ حیاتی که این ماژول باید حفظ کند:
- هر عملیات با ``_get_scoped_section`` شروع می‌شود (همان تابعِ ``views.py``) —
  یعنی مقیّد به Store + نسخه‌یِ Draft، دقیقاً همان محافظتِ دوگانه‌یِ مستأجر
  که بقیه‌یِ endpointهایِ section دارند.
- آپلود/حذفِ فایل دقیقاً همان الگویِ امنِ ``apps.dashboard.views.hero_form``
  (پاک‌سازیِ فایلِ قدیمی فقط پس از commit موفق) را تکرار می‌کند — نه
  ساده‌سازیِ آن.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

from django.contrib import messages
from django.db import DatabaseError, IntegrityError, transaction
from django.core import signing
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.content.models import DestinationType, HeroSlide, PromotionalBanner, StoryRailItem
from apps.dashboard.decorators import permission_required, staff_required
from apps.stores.authorization import STOREFRONT_LAYOUT_MANAGE

from .section_media_contract import placement_semantic_payload
from .services import layout_service, live_hero_service, media_defaults_service
from .views import _get_scoped_section, _resolve_store

#: پیکربندیِ عمومیِ هر دو نوعِ رسانه — کلیدِ URL (``kind``) → مدل + برچسبِ
#: فارسی + نامِ فیلدِ متنِ دومِ اختصاصی (``subtitle`` برایِ اسلاید،
#: ``description`` برایِ بنر) + مسیرِ section_key هایی که این رسانه را
#: مصرف می‌کنند (فقط برایِ اعتبارسنجیِ ورودیِ URL، نه چیزِ دیگر).
#: Phase 4 (Task 6) — ``file_fields`` (ordered) is what makes
#: ``storefront_section_media_form`` genuinely model-agnostic: each kind
#: declares its own real image field(s) here (a desktop/mobile pair for
#: ``HeroSlide``/``PromotionalBanner``, one single field for
#: ``StoryRailItem``) instead of the form hardcoding
#: ``desktop_image``/``mobile_image``. ``asset_fields`` (file field → asset
#: FK) is now the single mapping shared by create/edit AND delete — every
#: kind's file field has a matching entry, so
#: ``_sync_asset_references``/``storefront_section_media_delete`` need no
#: per-kind branching either.
_MEDIA_KINDS = {
    "hero-slides": {
        "model": HeroSlide,
        "label": "اسلاید",
        "label_plural": "اسلایدها",
        "text_field": "subtitle",
        "text_label": "زیرعنوان",
        "section_keys": {"hero_banner", "image_slider"},
        # Phase 0.5 — تصمیمِ مالک ۵: نگاشتِ فیلدِ فایلِ قدیمی → فیلدِ FKِ
        # asset متناظر، برایِ اینکه ``storefront_section_media_form`` بتواند
        # ردیفِ MediaAsset را ایجاد/به‌روزرسانی کند — بدونِ کپیِ بایتِ فایل،
        # فقط با اشاره‌گر به همان فایلِ تازه‌آپلودشده.
        "asset_fields": {"desktop_image": "desktop_asset", "mobile_image": "mobile_asset"},
        "require_any_file": True,
        "file_fields": (
            {"name": "desktop_image", "label": "تصویر دسکتاپ", "device": "desktop", "required": False, "thumb": "desktop_image_url", "guide_key": "hero_desktop",
             "remove_field": "remove_desktop", "remove_label": "حذف تصویر دسکتاپ فعلی"},
            {"name": "mobile_image", "label": "تصویر موبایل", "device": "mobile", "required": False, "thumb": "mobile_image_url", "guide_key": "hero_mobile",
             "remove_field": "remove_mobile", "remove_label": "حذف تصویر موبایل فعلی"},
        ),
        # Phase 4 (Task 6) + Responsive Media Unification — primary_image_url resolves
        # desktop -> mobile fallback so Mobile-Only rows show their thumbnail too.
        "thumb_field": "primary_image_url",
    },
    "banners": {
        "model": PromotionalBanner,
        "label": "بنر",
        "label_plural": "بنرها",
        "text_field": "description",
        "text_label": "توضیحات",
        "section_keys": {"single_banner", "multi_banner", "linked_image"},
        "asset_fields": {"desktop_image": "desktop_asset", "mobile_image": "mobile_asset"},
        "require_any_file": True,
        "file_fields": (
            {"name": "desktop_image", "label": "تصویر دسکتاپ", "device": "desktop", "required": False, "thumb": "desktop_image_url", "guide_key": "banner_desktop",
             "remove_field": "remove_desktop", "remove_label": "حذف تصویر دسکتاپ فعلی"},
            {"name": "mobile_image", "label": "تصویر موبایل", "device": "mobile", "required": False, "thumb": "mobile_image_url", "guide_key": "banner_mobile",
             "remove_field": "remove_mobile", "remove_label": "حذف تصویر موبایل فعلی"},
        ),
        "thumb_field": "primary_image_url",
    },
    "story-items": {
        "model": StoryRailItem,
        "label": "آیتم استوری",
        "label_plural": "آیتم‌های استوری",
        "text_field": "title",
        "text_label": "عنوان",
        "section_keys": {"story_rail"},
        # Phase 4 (Task 6) — ``StoryRailItem`` has exactly one image field
        # (``image``), unlike the desktop/mobile pair above; the shared form
        # now reads that shape from ``file_fields`` instead of assuming the
        # pair exists.
        "asset_fields": {"image": "image_asset"},
        "file_fields": (
            {"name": "image", "label": "تصویر", "required": True, "thumb": "image_url", "guide_key": "story_item"},
        ),
        # ``StoryRailItem`` has no ``desktop_image_url``; its own resolved
        # thumbnail property is ``image_url`` (``apps.content.models.StoryRailItem``).
        "thumb_field": "image_url",
    },
}


#: Media-publish-dirty final hardening — ``_MEDIA_KINDS``' own URL-facing
#: ``kind`` keys are hyphenated (this module's own vocabulary, predating
#: this repair); ``section_media_contract``/``layout_service`` key
#: everything by the underscored Django ``related_name`` on
#: ``StorefrontSection`` instead (``hero_slides``/``banners``/
#: ``story_items``). This is the one explicit translation between the two
#: vocabularies — never inferred, never duplicated ad hoc at each call site.
_RELATED_NAME_FOR_KIND = {
    "hero-slides": "hero_slides",
    "banners": "banners",
    "story-items": "story_items",
}

VERSIONED_NON_HERO_MEDIA_KINDS = tuple(k for k in _MEDIA_KINDS if k != "hero-slides")



def media_kind_for_section_key(section_key: str) -> str | None:
    """R4 Task 7 (Batch 3) — the reverse lookup R4's Inspector needs: given
    a section_key, which (if any) ``_MEDIA_KINDS`` entry owns its media.
    Public (unlike ``_media_config``, which additionally needs a real
    Section instance to validate against) because the R4 editor only has
    the section_key at Inspector-render time, before it knows whether this
    is a schema-enabled section, a media-only one, or neither."""
    for kind, config in _MEDIA_KINDS.items():
        if section_key in config["section_keys"]:
            return kind
    return None


def media_label_for_kind(kind: str) -> str:
    """R4 Task 7 (final-review fix, MINOR-6) — the same public-accessor
    reasoning as ``media_kind_for_section_key`` above: R4's Inspector needs
    this kind's plural Persian label without reaching into ``_MEDIA_KINDS``
    directly from another module."""
    return _MEDIA_KINDS[kind]["label_plural"]


#: V5 — per-SECTION-TYPE overlay on a media kind's config (never a second media system: the same model / CRUD / MediaAsset authority). The
#: «عکس لینک‌دار» section uses the ``banners`` rows as its ONE picture: only the Alt text (the row's ``title``) + picture + link are asked,
#: there is no copy / button, at most one row exists, and the store-wide default banners are never shown or adopted.
_SECTION_MEDIA_PROFILES = {
    "linked_image": {
        "image_only": True, "max_items": 1, "no_defaults": True,
        "label": "تصویر", "label_plural": "تصویر", "title_label": "متن جایگزین تصویر (Alt)",
    },
}


def _profiled(config: dict, section_key: str | None) -> dict:
    profile = _SECTION_MEDIA_PROFILES.get(section_key or "")
    return {**config, **profile} if profile else config


def media_config_for_kind(kind: str, section_key: str | None = None) -> dict:
    """Phase 5 Task 4 (remediation R1a) — the same public-accessor reasoning as
    the two accessors above: the R4 Inspector needs this kind's config (model +
    labels + thumb field) to render the canonical media list body inline,
    without importing the private ``_MEDIA_KINDS`` mapping. The caller has
    already resolved ``kind`` from the section's own key via
    ``media_kind_for_section_key`` (so section↔kind ownership is guaranteed);
    unlike ``_media_config`` this needs no section instance. The media list/
    CRUD endpoints still re-scope every request through ``_get_scoped_section``
    — this accessor never bypasses that authority. ``section_key`` (optional)
    applies the section type's media profile (``_SECTION_MEDIA_PROFILES``)."""
    return _profiled(_MEDIA_KINDS[kind], section_key)


def _media_config(kind: str, section) -> dict:
    config = _MEDIA_KINDS.get(kind)
    if config is None:
        raise Http404
    if section.section_key not in config["section_keys"]:
        raise Http404
    return _profiled(config, section.section_key)


#: Phase 5 Task 4 (final review fix) — the EXPLICIT R4-inline context marker.
#: R4-inline context must NOT be inferred from ``HX-Request`` alone: the LEGACY
#: full-page media screen also drives toggle/delete/move/reorder over htmx and
#: reswaps through ``_media_list_body`` — those responses must stay legacy
#: context (never gain the R4-only ``hx-target="closest [data-r4-media-manager]"``
#: on the Edit link, which has no ancestor to match on the legacy page). The R4
#: embed sends this header on every htmx request it originates (inherited via
#: the manager container's ``hx-headers``, and passed explicitly on the
#: drag-reorder ``htmx.ajax`` call); the legacy page never sends it. Same
#: canonical endpoints own everything — this is only a context flag.
_R4_INLINE_HEADER = "HX-R4-Inline"


def _is_r4_inline(request) -> bool:
    """True only when the request explicitly declares R4-inline context via the
    ``HX-R4-Inline`` header — never merely because it is an HX request."""
    return request.headers.get(_R4_INLINE_HEADER) == "1"


#: Media-publish-dirty repair — the ONE event name every successful,
#: persistent, publication-visible media write fires so the R4 Studio shell
#: (``r4_studio.js``) can refresh its "منتشرنشده"/Publish-enabled state the
#: same way it already does after an ``R4.sendMutation``/Design-Lab-apply
#: write (``r4:savestate``/``r4:lab-applied`` — see that file's
#: ``scheduleStatusRefresh``). Media CRUD is a genuinely separate endpoint
#: family from the R4 mutation queue (own canonical ownership boundary — see
#: this module's docstring), so it needs its own signal; this is that
#: signal, and the ONLY one — every write endpoint below funnels its
#: successful-response through ``_media_changed_response`` instead of each
#: hand-rolling its own header.
_R4_MEDIA_CHANGED_EVENT = "r4:media-changed"
#: RS-HERO-002 — fired instead of ``r4:media-changed`` when a live hero slide
#: edit applies directly to a Published hero slider so the Studio refreshes its
#: preview and server status WITHOUT falsely flipping ``draftChanged`` dirty.
_R4_LIVE_MEDIA_CHANGED_EVENT = "r4:live-media-changed"

#: R4 heavy-editor modal — fired (HX-Trigger-After-Swap) after a successful
#: modal save so r4_studio.js closes the media-editor dialog without a
#: discard prompt. Separate from ``r4:media-changed`` on purpose: that one
#: means "the publication-visible draft changed" and is suppressed for a
#: no-op edit, whereas the dialog must close after EVERY successful save.
_R4_MEDIA_MODAL_SAVED_EVENT = "r4:media-modal-saved"

#: RS-HERO-002 — Merchant-facing Persian confirmation strings (Section 13).
_LIVE_HERO_SAVE_ACTIVE_MSG = "اسلاید ذخیره شد و تغییرات در فروشگاه اعمال شد."
_LIVE_HERO_SAVE_INACTIVE_MSG = "اسلاید ذخیره شد. برای نمایش در فروشگاه آن را فعال کنید."
_LIVE_HERO_SAVE_DRAFT_ONLY_MSG = "محتوای اسلایدر ذخیره شد. برای نمایش این بخش جدید، ابتدا طراحی فروشگاه را منتشر کنید."


def _is_live_hero_kind(kind: str) -> bool:
    return kind == "hero-slides"


def _resolve_media_section(request, pk: int, kind: str):
    if _is_live_hero_kind(kind):
        return live_hero_service.resolve_hero_media_section(_resolve_store(request), pk)
    return _get_scoped_section(request, pk)


def _media_items_for_section(store, section, kind: str, config: dict):
    if _is_live_hero_kind(kind):
        return live_hero_service.list_managed_hero_slides(store, section)
    return config["model"].objects.filter(section=section).order_by("display_order", "id")


def _live_hero_context(store, section, kind: str) -> dict:
    if not _is_live_hero_kind(kind):
        return {}
    content_set = live_hero_service.get_content_set(store, section)
    archived = (content_set.legacy_draft_slides if content_set else []) or []
    is_empty_sentinel = live_hero_service.is_intentional_empty_archive(archived)
    real_count = 0 if is_empty_sentinel else sum(
        1 for item in archived if isinstance(item, dict) and not item.get("_intentional_empty_draft")
    )
    return {
        "is_live_hero": True,
        "is_live_hero_published": live_hero_service.is_section_published(section),
        "legacy_draft_slides": archived,
        "legacy_draft_is_empty_sentinel": is_empty_sentinel,
        "legacy_draft_real_count": real_count,
    }


def _media_changed_response(response, *, live_published: bool = False):
    """Mark ``response`` as following a real, persisted media change.

    For versioned media (``banners``, ``story-items``) and draft-only hero
    sliders, emits ``r4:media-changed``. For live hero slides belonging to an
    already-published slider, emits ``r4:live-media-changed`` so the R4 Studio
    refreshes its preview without marking the design Draft dirty."""
    response.headers["HX-Trigger"] = (
        _R4_LIVE_MEDIA_CHANGED_EVENT if live_published else _R4_MEDIA_CHANGED_EVENT
    )
    return response



class _StaleSectionConflict(Exception):
    """Raised under lock when a non-Hero section is no longer on the active Draft version."""

    def __init__(self, section=None, layout=None):
        super().__init__("stale_section_version")
        self.section = section
        self.layout = layout


def _resolve_fresh_recovery_url(store, section, kind: str) -> str:
    """Q3-06 / Q4-05: Compute a guaranteed same-store recovery URL for 409 Conflict UI banners,
    even if a concurrent restore_version deleted the stale draft section's StorefrontPage."""
    from .models import StorefrontLayout, StorefrontPage, StorefrontSection

    if store is None or section is None or not kind:
        return reverse("dashboard:storefront-builder-media-hub")
    page_type = None
    resource_key = None
    try:
        sec_page = section.page
    except (StorefrontPage.DoesNotExist, AttributeError):
        sec_page = None
    if sec_page is not None:
        page_type = sec_page.page_type
        resource_key = sec_page.resource_key

    layout = StorefrontLayout.objects.filter(store=store).first()
    if layout is not None:
        for vid in (layout.draft_version_id, layout.published_version_id):
            if not vid:
                continue
            filters = {
                "page__version_id": vid,
                "page__version__layout__store": store,
                "stable_id": section.stable_id,
            }
            if page_type is not None:
                filters["page__page_type"] = page_type
                filters["page__resource_key"] = resource_key
            cur = StorefrontSection.objects.filter(**filters).first()
            if cur is not None:
                return reverse(
                    "dashboard:storefront-builder-section-media-list",
                    kwargs={"pk": cur.pk, "kind": kind},
                )
    return reverse("dashboard:storefront-builder-media-hub")


def _stale_conflict_response(request, *, fresh_url="", current=None):
    payload = {
        "ok": False,
        "code": "stale_section_version",
        "message": "نسخهٔ فروشگاه پس از انتشار یا ویرایش هم‌زمان تغییر کرده است؛ لطفاً صفحه را تازه کنید و دوباره تلاش کنید.",
        "redirect_url": fresh_url,
        "current_section_id": current.pk if current is not None else None,
        "stable_id": str(current.stable_id) if current is not None else "",
    }
    if (
        request.headers.get("HX-Request") == "true"
        or _is_r4_inline(request)
        or "application/json" in (request.headers.get("Accept") or "")
    ):
        resp = JsonResponse(payload, status=409)
        if fresh_url:
            resp.headers["X-Fresh-Section-Url"] = fresh_url
        return resp
    return HttpResponse(payload["message"], status=409, content_type="text/plain; charset=utf-8")


_SESSION_VERSION_PINS_KEY = "sfb_versioned_media_pins"
_SESSION_VERSION_PINS_MAX = 50
_MEDIA_VERSION_TOKEN_SALT = "sfb-non-hero-media-version-v1"


def build_non_hero_version_token(store, section, kind: str) -> str:
    """Q3-01: Build a tamper-evident request-bound version precondition token encoding
    exact store, Draft version, section PK, stable_id, page_type, resource_key, and kind."""
    if store is None or section is None or _is_live_hero_kind(kind or ""):
        return ""
    payload = {
        "st": store.pk,
        "v": section.page.version_id,
        "pk": section.pk,
        "sid": str(section.stable_id),
        "pt": section.page.page_type or "",
        "rk": section.page.resource_key or "",
        "k": kind or "",
    }
    return signing.dumps(payload, salt=_MEDIA_VERSION_TOKEN_SALT)


def _record_non_hero_draft_version_in_session(request, store, section, kind):
    """Q2-04 / Q3-01: Auxiliary session pin for legacy publish-live compatibility.
    Canonical UUID CRUD mutations NEVER rely on session alone (they require an
    explicit request-bound token or expected_draft_version_id)."""
    from .models import StorefrontLayoutVersion

    if request is None or _is_live_hero_kind(kind or "") or not hasattr(request, "session"):
        return
    if getattr(section.page.version, "status", None) != StorefrontLayoutVersion.Status.DRAFT:
        return
    pins = dict(request.session.get(_SESSION_VERSION_PINS_KEY) or {})
    key = f"{store.pk}:{section.stable_id}:{kind}"
    pins[key] = {"version_id": section.page.version_id, "section_pk": section.pk}
    if len(pins) > _SESSION_VERSION_PINS_MAX:
        for old_k in list(pins.keys())[:-_SESSION_VERSION_PINS_MAX]:
            pins.pop(old_k, None)
    request.session[_SESSION_VERSION_PINS_KEY] = pins
    request.session.modified = True


def _verify_non_hero_version_precondition(
    request, store, locked_section, layout, *, kind=None, stable_id=None, require_signed_token=False
):
    """Q3-01 / Q4-01: Enforce request-bound Draft version precondition under _lock_layout(store).

    Contract (fail-closed, zero session fallback):
    - If ``require_signed_token=True`` (mandatory on ``publish-live`` for both ``banners`` and
      ``story-items``), a valid tamper-evident ``media_version_token`` signed with
      ``_MEDIA_VERSION_TOKEN_SALT`` and matching all 7 bound identity fields (store, draft version,
      section PK, stable_id, page_type, resource_key, kind) is REQUIRED; missing, stale, tampered,
      or numeric-only preconditions fail closed with 409 Conflict.
    - If ``media_version_token`` is supplied (POST or ``X-Media-Version-Token`` header),
      verify signature and all 7 bound identity fields.
    - If ``expected_draft_version_id`` or ``expected_section_pk`` is supplied (POST or header),
      verify exact match against the locked active Draft (retained as secondary compatibility
      precondition for non-publish canonical CRUD callers when ``require_signed_token=False``).
    - Legacy integer PK routes (``stable_id is None``) natively prove version identity via
      the locked ``StorefrontSection.pk`` (already verified against ``layout.draft_version_id``).
    - Canonical UUID routes (``stable_id is not None``) NEVER fall back to session state;
      every request MUST carry an explicit request-bound precondition.
    """
    if request is None:
        return
    raw_token = (
        request.POST.get("media_version_token")
        or request.headers.get("X-Media-Version-Token")
        or ""
    ).strip()
    raw_ver = (
        request.POST.get("expected_draft_version_id")
        or request.headers.get("X-Expected-Draft-Version-Id")
        or ""
    ).strip()
    raw_sec_pk = (
        request.POST.get("expected_section_pk")
        or request.headers.get("X-Expected-Section-Pk")
        or ""
    ).strip()

    if require_signed_token and not raw_token:
        raise _StaleSectionConflict(locked_section, layout)

    if raw_token:
        try:
            data = signing.loads(raw_token, salt=_MEDIA_VERSION_TOKEN_SALT)
        except signing.BadSignature:
            raise _StaleSectionConflict(locked_section, layout)
        if not isinstance(data, dict):
            raise _StaleSectionConflict(locked_section, layout)
        if (
            data.get("st") != store.pk
            or data.get("v") != layout.draft_version_id
            or data.get("pk") != locked_section.pk
            or data.get("sid") != str(locked_section.stable_id)
            or data.get("pt") != (locked_section.page.page_type or "")
            or data.get("rk") != (locked_section.page.resource_key or "")
            or (kind and data.get("k") != kind)
        ):
            raise _StaleSectionConflict(locked_section, layout)

    if raw_ver:
        try:
            expected_ver = int(raw_ver)
        except (TypeError, ValueError):
            raise _StaleSectionConflict(locked_section, layout)
        if expected_ver != layout.draft_version_id:
            raise _StaleSectionConflict(locked_section, layout)

    if raw_sec_pk:
        try:
            expected_pk = int(raw_sec_pk)
        except (TypeError, ValueError):
            raise _StaleSectionConflict(locked_section, layout)
        if expected_pk != locked_section.pk:
            raise _StaleSectionConflict(locked_section, layout)

    has_explicit_precondition = bool(raw_token or raw_ver or raw_sec_pk)
    if stable_id is not None and not has_explicit_precondition:
        raise _StaleSectionConflict(locked_section, layout)


def _lock_and_revalidate_non_hero_draft_section(store, section, *, request=None, kind=None, stable_id=None):
    """U01 / Q2-04: Acquire StorefrontLayout row lock, re-verify that ``section`` still belongs to
    ``store`` and to the active ``draft_version`` (never Published, never Archived, never cross-tenant),
    and enforce version precondition."""
    from .models import StorefrontSection

    layout = layout_service._lock_layout(store)
    locked = (
        StorefrontSection.objects.select_related("page__version__layout")
        .select_for_update()
        .filter(pk=section.pk, page__version__layout__store=store)
        .first()
    )
    if locked is None or not layout.draft_version_id or locked.page.version_id != layout.draft_version_id:
        raise _StaleSectionConflict(locked or section, layout)
    _verify_non_hero_version_precondition(
        request, store, locked, layout, kind=kind, stable_id=stable_id
    )
    return locked, layout


def _collect_committed_new_files(obj, file_fields, old_names, written_new_files):
    """Q2-03: Capture every FileField whose storage.save() already committed to disk
    (even when a subsequent FileField or DB/asset operation raises inside obj.save())."""
    if obj is None:
        return
    for f in file_fields:
        fn = f["name"]
        ff = getattr(obj, fn, None)
        if ff and getattr(ff, "name", None) and getattr(ff, "_committed", False):
            if ff.name != (old_names or {}).get(fn) and ff.name not in written_new_files:
                written_new_files.append(ff.name)


def _cleanup_failed_upload_files(written_names, *, old_names, storage):
    """U03: Best-effort removal of ONLY newly written files from a rolled-back save,
    never deleting pre-existing files or any path referenced by MediaAsset or placements."""
    if not written_names or storage is None:
        return
    from apps.content.models import MediaAsset

    protected = {n for n in (old_names or {}).values() if n}
    for name in set(written_names):
        if not name or name in protected:
            continue
        try:
            if MediaAsset.objects.filter(image=name).exists():
                continue
            if HeroSlide.objects.filter(desktop_image=name).exists() or HeroSlide.objects.filter(mobile_image=name).exists():
                continue
            if PromotionalBanner.objects.filter(desktop_image=name).exists() or PromotionalBanner.objects.filter(mobile_image=name).exists():
                continue
            if StoryRailItem.objects.filter(image=name).exists():
                continue
            if storage.exists(name):
                storage.delete(name)
        except Exception:
            pass


def _find_superseded_non_hero_item(store, section, model, item_pk):
    """U02: Verify if ``item_pk`` belongs to a non-ARCHIVED counterpart of ``section``
    (same store, page_type, resource_key, stable_id) on another active version (e.g. Published)."""
    from .models import StorefrontLayoutVersion

    return (
        model.objects.filter(
            pk=item_pk,
            store=store,
            section__page__version__layout__store=store,
            section__page__page_type=section.page.page_type,
            section__page__resource_key=section.page.resource_key,
            section__stable_id=section.stable_id,
        )
        .exclude(section__page__version__status=StorefrontLayoutVersion.Status.ARCHIVED)
        .exists()
    )


def _resolve_section_or_stale_response(request, *, pk=None, stable_id=None, kind=None, url_name=None, item_pk=None):
    """Unified section resolver for HERO (canonical live content) and non-Hero (versioned draft) media views (R01).

    Contract:
    - Cross-tenant, deleted, or ARCHIVED section IDs ALWAYS raise Http404 (never leak existence or redirect archived mutations).
    - Canonical ``stable_id`` (UUID) resolves via current layout pointers (Draft first, then Published for live hero),
      optionally scoped by ``page_type`` / ``resource_key`` query params, and fails closed (404) if ambiguous.
    - Legacy integer ``pk`` first delegates to HERO's ``_resolve_media_section`` (which natively accepts current
      Draft or Published for live hero, and current Draft for non-Hero).
    - If a non-ARCHIVED ``pk`` of the SAME store was superseded by a Publish (e.g., old Draft became Published while
      a new Draft exists for banners/stories):
      * On safe GET/HEAD -> 302 redirect to the fresh current section URL. If ``item_pk`` does not exist on the new
        section (because cloned items received new PKs), redirect safely to the section media list with an info notice
        instead of redirecting to a 404 item URL (never guessing by title, order, or image).
      * On mutating POST -> 409 Conflict with safe ``redirect_url`` metadata (never blind redirect).
    """
    from .models import StorefrontLayout, StorefrontLayoutVersion, StorefrontSection

    store = _resolve_store(request)
    is_live_hero = _is_live_hero_kind(kind or "")

    if stable_id is not None:
        layout = StorefrontLayout.objects.filter(store=store).first()
        if layout is None:
            raise Http404
        page_type = (request.GET.get("page_type") or request.POST.get("page_type") or "").strip()
        resource_key = (request.GET.get("resource_key") or request.POST.get("resource_key") or "").strip()

        def _query_version(vid):
            qs = StorefrontSection.objects.select_related("page__version__layout").filter(
                stable_id=stable_id,
                page__version_id=vid,
                page__version__layout__store=store,
            )
            if page_type:
                qs = qs.filter(page__page_type=page_type)
            if resource_key:
                qs = qs.filter(page__resource_key=resource_key)
            return list(qs[:2])

        if layout.draft_version_id:
            draft_matches = _query_version(layout.draft_version_id)
            if len(draft_matches) == 1:
                return draft_matches[0], None
            if len(draft_matches) > 1:
                # Ambiguous across multiple pages/resources without disambiguator -> fail closed
                raise Http404

        if layout.published_version_id and layout.published_version_id != layout.draft_version_id:
            pub_matches = _query_version(layout.published_version_id)
            if len(pub_matches) > 1:
                raise Http404
            if len(pub_matches) == 1:
                pub_sec = pub_matches[0]
                if is_live_hero:
                    return pub_sec, None
                # Validate kind compatibility before deciding read-only vs 409 (never leak incompatible kind)
                if kind:
                    _media_config(kind, pub_sec)
                # Q3-02: Non-Hero Published section (either Published-only or deleted from active Draft)
                # MUST match legacy PK behavior identically:
                # - GET/HEAD list -> 200 read-only (zero Draft creation)
                # - GET/HEAD non-list (add/edit) -> 302 redirect to read-only list
                # - POST mutation -> 409 Conflict with valid recovery URL (never 404)
                list_url = reverse(
                    "dashboard:storefront-builder-section-media-list-stable",
                    kwargs={"stable_id": pub_sec.stable_id, "kind": kind},
                )
                if request.method in ("GET", "HEAD"):
                    if url_name == "dashboard:storefront-builder-section-media-list":
                        return pub_sec, None
                    return None, redirect(list_url)
                stale_resp = _stale_conflict_response(request, fresh_url=list_url, current=pub_sec)
                stale_resp._stale_section = pub_sec
                stale_resp._stale_fresh_url = list_url
                return None, stale_resp
        raise Http404

    # 1. Try canonical resolution (handles active Draft + Published for live hero, active Draft for non-hero)
    try:
        return _resolve_media_section(request, pk, kind), None
    except Http404:
        pass

    # 2. Check if pk is a superseded PUBLISHED (never ARCHIVED, never cross-tenant) section of the SAME store
    legacy = (
        StorefrontSection.objects.select_related("page__version__layout")
        .filter(pk=pk, page__version__layout__store=store)
        .first()
    )
    if legacy is None:
        raise Http404
    if legacy.page.version.status == StorefrontLayoutVersion.Status.ARCHIVED:
        # R01 / RS-HERO invariant: NEVER redirect or mutate ARCHIVED sections
        raise Http404

    layout = legacy.page.version.layout
    if not layout.draft_version_id:
        if not is_live_hero and legacy.page.version_id == layout.published_version_id:
            if request.method in ("GET", "HEAD"):
                if url_name == "dashboard:storefront-builder-section-media-list":
                    return legacy, None
                list_url = reverse("dashboard:storefront-builder-section-media-list", kwargs={"pk": legacy.pk, "kind": kind})
                return None, redirect(list_url)
            list_url = reverse("dashboard:storefront-builder-section-media-list", kwargs={"pk": legacy.pk, "kind": kind})
            stale_resp = _stale_conflict_response(request, fresh_url=list_url, current=legacy)
            stale_resp._stale_section = legacy
            stale_resp._stale_fresh_url = list_url
            return None, stale_resp
        raise Http404
    current = (
        StorefrontSection.objects.select_related("page__version__layout")
        .filter(
            page__version_id=layout.draft_version_id,
            page__page_type=legacy.page.page_type,
            page__resource_key=legacy.page.resource_key,
            stable_id=legacy.stable_id,
        )
        .first()
    )
    if current is None:
        if not is_live_hero and legacy.page.version_id == layout.published_version_id:
            if kind:
                _media_config(kind, legacy)
            list_url = reverse("dashboard:storefront-builder-section-media-list", kwargs={"pk": legacy.pk, "kind": kind})
            if request.method in ("GET", "HEAD"):
                if url_name == "dashboard:storefront-builder-section-media-list":
                    return legacy, None
                return None, redirect(list_url)
            stale_resp = _stale_conflict_response(request, fresh_url=list_url, current=legacy)
            stale_resp._stale_section = legacy
            stale_resp._stale_fresh_url = list_url
            return None, stale_resp
        raise Http404

    # Build a guaranteed-valid fresh URL (never redirecting to a dead cloned item_pk!)
    list_url = reverse("dashboard:storefront-builder-section-media-list", kwargs={"pk": current.pk, "kind": kind})
    fresh_url = list_url
    item_missing_on_current = False
    if url_name and kind:
        if item_pk is not None:
            cfg = _MEDIA_KINDS.get(kind)
            item_exists = False
            if cfg is not None:
                if is_live_hero:
                    cset = live_hero_service.get_content_set(store, current)
                    item_exists = bool(
                        cset and cfg["model"].objects.filter(pk=item_pk, store=store, content_set=cset).exists()
                    )
                else:
                    item_exists = cfg["model"].objects.filter(pk=item_pk, section=current).exists()
            if item_exists:
                try:
                    fresh_url = reverse(url_name, kwargs={"pk": current.pk, "kind": kind, "item_pk": item_pk})
                except Exception:
                    fresh_url = list_url
            else:
                item_missing_on_current = True
                fresh_url = list_url
        else:
            try:
                fresh_url = reverse(url_name, kwargs={"pk": current.pk, "kind": kind})
            except Exception:
                fresh_url = list_url

    qs = request.META.get("QUERY_STRING") or ""
    if qs and "?" not in fresh_url:
        fresh_url = f"{fresh_url}?{qs}"

    if request.method in ("GET", "HEAD"):
        if item_missing_on_current:
            messages.info(
                request,
                "نسخهٔ فروشگاه منتشر شده و شناسهٔ آیتم‌ها به‌روزرسانی شده است؛ لطفاً آیتم مورد نظر را از فهرست انتخاب کنید.",
            )
        return None, redirect(fresh_url)

    payload = {
        "ok": False,
        "code": "stale_section_version",
        "message": "نسخهٔ فروشگاه پس از انتشار تغییر کرده است؛ لطفاً صفحه را تازه کنید و دوباره تلاش کنید.",
        "redirect_url": fresh_url,
        "current_section_id": current.pk,
        "stable_id": str(current.stable_id),
    }
    if request.headers.get("HX-Request") == "true" or _is_r4_inline(request) or "application/json" in (request.headers.get("Accept") or ""):
        resp = JsonResponse(payload, status=409)
        resp.headers["X-Fresh-Section-Url"] = fresh_url
        resp._stale_section = legacy
        resp._stale_fresh_url = fresh_url
        return None, resp
    resp = HttpResponse(payload["message"], status=409, content_type="text/plain; charset=utf-8")
    resp.headers["X-Fresh-Section-Url"] = fresh_url
    resp._stale_section = legacy
    resp._stale_fresh_url = fresh_url
    return None, resp

def _media_list_body(request, section, kind, config, notice=None):
    """پارشیالِ فهرستِ آیتم‌ها — یک بار نوشته شده، هم توسطِ صفحه‌ی کامل و هم
    توسطِ هر endpointِ htmx (toggle/delete/reorder/move) برایِ reswap
    استفاده می‌شود؛ دقیقاً همان الگویِ ``storefront_section_list_partial``
    برایِ خودِ section.

    Phase 5 Task 4 (final review fix): ``inline_media`` is driven by the
    EXPLICIT R4-inline marker (``_is_r4_inline``), NOT by HX-Request — because
    the legacy full-page media screen reswaps through here over htmx too and
    must remain legacy context. This flag only toggles whether the list body's
    per-row "edit" link loads inline (into the R4 manager) or navigates the
    full page; the rows/CRUD endpoints themselves are identical either way."""
    store = _resolve_store(request)
    items = _media_items_for_section(store, section, kind, config)
    return render(request, "dashboard/storefront_builder/partials/section_media_list_body.html", {
        "section": section, "items": items, "kind": kind, "config": config,
        "inline_media": _is_r4_inline(request), "adopt_notice": notice,
        "media_version_token": build_non_hero_version_token(store, section, kind),
        **_live_hero_context(store, section, kind),
    })


@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_list(request, pk=None, kind=None, stable_id=None):
    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name='dashboard:storefront-builder-section-media-list')
    if stale is not None:
        return stale
    config = _media_config(kind, section)
    store = _resolve_store(request)
    items = _media_items_for_section(store, section, kind, config)
    # Phase 5 Task 4 (remediation R1a + final review fix) — R4-native media
    # editing. Only an EXPLICIT R4-inline request (``_is_r4_inline``) returns
    # the body-only media manager (add control + list) that the R4 Inspector
    # embeds/refreshes INLINE; a legacy full-page GET (with or without htmx)
    # still returns the unchanged full legacy page. R4-inline context is never
    # inferred from HX-Request alone. Same canonical view, no second media CRUD
    # path.
    template_name = (
        "dashboard/storefront_builder/partials/section_media_manager_body.html"
        if _is_r4_inline(request)
        else "dashboard/storefront_builder/section_media_list.html"
    )
    from .models import StorefrontLayoutVersion
    is_published_readonly = (
        not _is_live_hero_kind(kind)
        and section.page.version.status == StorefrontLayoutVersion.Status.PUBLISHED
    )
    missing_in_draft = bool(
        is_published_readonly and getattr(section.page.version.layout, "draft_version_id", None)
    )
    if not is_published_readonly:
        _record_non_hero_draft_version_in_session(request, store, section, kind)
    return render(request, template_name, {
        "section": section, "items": items, "kind": kind, "config": config,
        "is_published_readonly": is_published_readonly,
        "missing_in_draft": missing_in_draft,
        "media_version_token": "" if is_published_readonly else build_non_hero_version_token(store, section, kind),
        **_live_hero_context(store, section, kind),
    })


#: R4 heavy-editor modal — which presentation tab owns a validation error's
#: field. Tabs are navigation only; this just lets the re-rendered dialog open
#: on (and flag) the tab that holds the first invalid field. Non-field
#: (``__all__``) errors from the models' ``clean()`` are destination-coherence
#: errors, so they belong to the destination tab.
#: Browsers never restore a selected <input type="file"> after the server
#: re-renders the form, so a failed save loses the chosen image. This is the
#: one-line summary (shown at the top of the dialog, whatever tab is active);
#: the per-field note lives in media_form/_files.html.
_RESELECT_FILE_SUMMARY = "فایل تصویرِ انتخاب‌شده ذخیره نشد؛ پس از رفع خطا، آن را در تب «تصاویر» دوباره انتخاب کنید."


def _media_form_tab_for_field(field_name: str) -> str:
    if field_name in ("is_active", "display_order"):
        return "status"
    if field_name.startswith("destination") or field_name in ("open_in_new_tab", "__all__"):
        return "destination"
    if field_name.endswith(("_image", "_asset")) or field_name in ("image", "remove_mobile", "remove_desktop"):
        return "media"
    return "content"


def _media_form_errors(exc):
    """→ (messages, tabs_with_errors, first_error_tab) for a save failure."""
    if hasattr(exc, "message_dict"):
        messages_out, tabs = [], []
        for field_name, field_messages in exc.message_dict.items():
            messages_out.extend(str(m) for m in field_messages)
            tab = _media_form_tab_for_field(field_name)
            if tab not in tabs:
                tabs.append(tab)
        first = tabs[0] if tabs else "content"
        return messages_out, tabs, first
    return [str(exc)], ["content"], "content"


#: destination_type → the ONE POST field (and model attr) that type owns. The
#: form keeps every sibling control in the DOM (``x-show`` hides, never
#: disables), so a browser submits stale values for the non-selected types;
#: only the selected type's own value may be read.
_DESTINATION_FIELD_BY_TYPE = {
    "category": ("destination_category", "destination_category_id"),
    "product": ("destination_product", "destination_product_id"),
    "brand": ("destination_brand", "destination_brand_id"),
    "collection": ("destination_collection", "destination_collection_id"),
}
_DESTINATION_ID_ATTRS = tuple(attr for _, attr in _DESTINATION_FIELD_BY_TYPE.values())


_DESTINATION_TYPE_VALUES = frozenset(DestinationType.values)
_INVALID_DESTINATION_MESSAGE = "مقدار انتخاب‌شده معتبر نیست"
#: Largest id a bigint FK column can hold — anything above can never match a row
#: (and would overflow the DB driver), so it is treated as invalid input.
_MAX_DESTINATION_ID = 2**63 - 1


def _apply_destination_fields(obj, request):
    """Apply the posted destination to ``obj`` (type + only that type's own value).

    Untrusted input never reaches the model or the re-rendered form unvalidated:
    an unknown ``destination_type`` or a non-numeric / out-of-range id raises a
    ``ValidationError`` keyed by the POST field (so the dialog flags the
    destination tab) instead of a 500 — and ``obj`` is left in a SAFE state
    (type ``none`` / id ``None``), so the error re-render can never echo a
    tampered value into the page.
    """
    errors = {}
    dtype = request.POST.get("destination_type", "none")
    if dtype not in _DESTINATION_TYPE_VALUES:
        errors["destination_type"] = _INVALID_DESTINATION_MESSAGE
        dtype = "none"
    obj.destination_type = dtype
    obj.open_in_new_tab = request.POST.get("open_in_new_tab") == "on"
    # Clear every destination value first, then set only the one the selected
    # type owns (none/search/cart own nothing).
    for attr in _DESTINATION_ID_ATTRS:
        setattr(obj, attr, None)
    obj.destination_external_url = ""
    if dtype == "external":
        obj.destination_external_url = request.POST.get("destination_external_url", "").strip()
    elif dtype in _DESTINATION_FIELD_BY_TYPE:
        post_field, attr = _DESTINATION_FIELD_BY_TYPE[dtype]
        raw = (request.POST.get(post_field) or "").strip()
        if raw:
            try:
                value = int(raw)
            except ValueError:
                value = None
            if value is None or not 0 < value <= _MAX_DESTINATION_ID:
                errors[post_field] = _INVALID_DESTINATION_MESSAGE
            else:
                setattr(obj, attr, value)
    if errors:
        raise ValidationError(errors)


def _flash_success(request, text):
    """Queue a success flash — but never for an inline R4 request.

    The R4 Studio shell renders no Django messages, so a flash queued by an
    inline request would surface later as a stale toast on an unrelated
    dashboard page. Legacy full-page / non-R4 requests keep the flash.
    """
    if not _is_r4_inline(request):
        messages.success(request, text)


def _sync_asset_references(obj, config, store, *, changed_fields: set[str], original_names=None) -> None:
    """Phase 0.5 — تصمیمِ مالک ۵: پس از ذخیره‌ی موفقِ ``obj`` (که فیلدِ
    فایلِ قدیمی‌اش از قبل ذخیره شده)، برایِ هر جفتِ (فیلدِ فایلِ قدیمی →
    فیلدِ FKِ asset) که واقعاً تغییر کرده، یک ``MediaAsset`` جدید ایجاد
    می‌کند که به همان فایلِ تازه‌ذخیره‌شده اشاره می‌کند — **بدونِ کپیِ
    بایتِ فایل** (فقط ``image=obj.<file_field>.name``، همان مسیرِ ذخیره‌شده).

    اگر فیلدِ فایل حذف شده باشد (مثلاً ``remove_mobile``)، FKِ asset متناظر
    فقط به ``None`` تنظیم می‌شود — هرگز خودِ ردیفِ ``MediaAsset`` را حذف
    نمی‌کند (ممکن است Placementِ دیگری، مثلاً نسخه‌ی Published، هنوز به
    همان asset ارجاع بدهد؛ نگاه کنید به ``MediaAsset.is_referenced``).

    MED-001: قبلِ ساختنِ FKِ asset تازه، اگر فیلدِ فایلِ قدیمیِ همینِ
    ``obj`` (پیش از تغییر) خودش قبلاً به یک ``MediaAsset`` وصل بود، آن
    asset را برمی‌گرداند — فراخوانِ (تنها همینجا، در ``storefront_section_
    media_form``) مسئولِ فراخوانیِ ``delete_media_asset_if_unreferenced``
    رویِ آن است تا اگر دیگر جایی به آن ارجاع ندهد، هم ردیفِ متادیتا و هم
    (فقط اگر مسیرِ فیزیکی هنوز از طریقِ هیچ alias/ImageFieldِ قدیمیِ
    دیگری ادعا نشود) بایتِ فیزیکی‌اش حذف شود."""
    asset_fields = config.get("asset_fields")
    if not asset_fields:
        return {}
    from apps.content.models import MediaAsset

    old_assets = {}
    update_fields = []
    for file_field, asset_field in asset_fields.items():
        if file_field not in changed_fields:
            continue
        old_asset_id = getattr(obj, f"{asset_field}_id", None)
        old_assets[asset_field] = MediaAsset.objects.filter(pk=old_asset_id).first() if old_asset_id else None
        file_obj = getattr(obj, file_field)
        if file_obj:
            from apps.core.media_paths import upload_display_name

            asset = MediaAsset.objects.create(
                store=store, image=file_obj.name,
                original_filename=upload_display_name((original_names or {}).get(file_field, "")),
            )
            setattr(obj, f"{asset_field}_id", asset.pk)
        else:
            setattr(obj, f"{asset_field}_id", None)
        update_fields.append(asset_field)
    if update_fields:
        obj.save(update_fields=update_fields)
    return old_assets


def _render_stale_form_conflict_response(request, store, section, kind, config, *, item=None, fresh_url=None):
    """Q3-06 / Q4-02: Render HTTP 409 HTML form preserving submitted user fields
    (title, subtitle/description, button settings, destination, status), Persian conflict banner
    (data-media-version-conflict="1"), safe same-store recovery link (data-media-conflict-fresh-link="1"),
    and honest file-reselection notice when files were attached — with zero DB/storage writes
    and zero silent rebinding to a newer Draft."""
    resolved_fresh_url = fresh_url or _resolve_fresh_recovery_url(store, section, kind)
    if "application/json" in (request.headers.get("Accept") or ""):
        return _stale_conflict_response(request, fresh_url=resolved_fresh_url, current=section)

    model = config["model"]
    file_fields = config["file_fields"]
    is_live_hero = _is_live_hero_kind(kind)
    obj = item if item is not None else model(store=store, section=None if is_live_hero else section)
    obj.title = request.POST.get("title", "").strip()
    setattr(obj, config["text_field"], request.POST.get(config["text_field"], "").strip())
    obj.button_label = request.POST.get("button_label", "").strip()
    obj.show_button = request.POST.get("show_button") == "on"
    obj.is_active = request.POST.get("is_active") == "on"
    try:
        _apply_destination_fields(obj, request)
    except ValidationError:
        pass
    if item is None:
        obj.pk = None
        obj._state.adding = True
        obj._state.db = None

    reselect_fields = [f["name"] for f in file_fields if f["name"] in request.FILES]
    conflict_msg = (
        "نسخهٔ فروشگاه پس از انتشار یا ویرایش هم‌زمان تغییر کرده است؛ تغییرات شما ذخیره نشد تا نسخهٔ جدید بازنویسی نشود. "
        "داده‌های فرم حفظ شده‌اند؛ برای ادامه، نسخهٔ تازه را باز کنید."
    )
    form_errors = [conflict_msg]
    if reselect_fields:
        form_errors.append(_RESELECT_FILE_SUMMARY)

    from apps.catalog.models import Brand, Category, MerchantCollection
    from .models import StorefrontLayout, StorefrontPage, StorefrontSection

    # If a concurrent restore_version deleted the stale draft section's StorefrontPage,
    # substitute a live same-store counterpart purely for safe read-only template rendering
    # (media_version_token stays "" — zero silent rebinding).
    render_section = section
    try:
        _ = section.page
    except (StorefrontPage.DoesNotExist, AttributeError):
        _layout = StorefrontLayout.objects.filter(store=store).first()
        if _layout is not None:
            for _vid in (_layout.draft_version_id, _layout.published_version_id):
                if not _vid:
                    continue
                _live = (
                    StorefrontSection.objects.select_related("page__version__layout")
                    .filter(
                        page__version_id=_vid,
                        page__version__layout__store=store,
                        stable_id=section.stable_id,
                    )
                    .first()
                )
                if _live is not None:
                    render_section = _live
                    break

    is_hx = request.headers.get("HX-Request") == "true"
    is_r4_inline = _is_r4_inline(request)
    template_name = (
        "dashboard/storefront_builder/partials/section_media_form_body.html"
        if is_hx
        else "dashboard/storefront_builder/partials/section_media_form.html"
    )
    resp_409 = render(request, template_name, {
        "section": render_section,
        "item": obj,
        "kind": kind,
        "config": config,
        "media_version_token": "",
        "is_version_conflict": True,
        "categories": Category.objects.filter(store=store, is_active=True).order_by("order", "name"),
        "brands": Brand.objects.filter(store=store, is_active=True).order_by("name"),
        "collections": MerchantCollection.objects.filter(store=store, is_active=True).order_by("name"),
        "inline_media": is_r4_inline,
        "form_errors": form_errors,
        "error_tabs": ["content", "media"] if reselect_fields else ["content"],
        "error_tab": "content",
        "reselect_fields": reselect_fields,
        "version_conflict_notice": conflict_msg,
        "version_conflict_fresh_url": resolved_fresh_url,
        **_live_hero_context(store, render_section, kind),
    }, status=409)
    resp_409.headers["X-Fresh-Section-Url"] = resolved_fresh_url
    return resp_409


@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_form(request, pk=None, kind=None, item_pk=None, stable_id=None):
    url_name = 'dashboard:storefront-builder-section-media-edit' if item_pk else 'dashboard:storefront-builder-section-media-add'
    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name=url_name, item_pk=item_pk)
    if stale is not None:
        if request.method == "POST" and getattr(stale, "_stale_section", None) is not None and "application/json" not in (request.headers.get("Accept") or ""):
            stale_sec = stale._stale_section
            stale_cfg = _media_config(kind, stale_sec)
            return _render_stale_form_conflict_response(
                request,
                _resolve_store(request),
                stale_sec,
                kind,
                stale_cfg,
                fresh_url=getattr(stale, "_stale_fresh_url", None),
            )
        return stale
    config = _media_config(kind, section)
    model = config["model"]
    store = _resolve_store(request)
    is_live_hero = _is_live_hero_kind(kind)
    if item_pk:
        if is_live_hero:
            item = get_object_or_404(live_hero_service.list_managed_hero_slides(store, section), pk=item_pk)
        else:
            item = model.objects.filter(pk=item_pk, section=section).first()
            if item is None:
                if _find_superseded_non_hero_item(store, section, model, item_pk):
                    list_url = reverse("dashboard:storefront-builder-section-media-list", kwargs={"pk": section.pk, "kind": kind})
                    if request.method in ("GET", "HEAD"):
                        messages.info(
                            request,
                            "نسخهٔ فروشگاه منتشر شده و شناسهٔ آیتم‌ها به‌روزرسانی شده است؛ لطفاً آیتم مورد نظر را از فهرست انتخاب کنید.",
                        )
                        return redirect(list_url)
                    return _render_stale_form_conflict_response(
                        request, store, section, kind, config, fresh_url=list_url
                    )
                raise Http404
    else:
        item = None
    max_items = config.get("max_items")
    if item is None and max_items and _media_items_for_section(store, section, kind, config).count() >= max_items:
        # V5 «عکس لینک‌دار»: exactly one picture per section (the UI hides «افزودن»; this refuses a tampered / stale request, nothing is written)
        return HttpResponse("این بخش فقط یک تصویر دارد؛ تصویر فعلی را ویرایش یا حذف کنید.", status=409, content_type="text/plain; charset=utf-8")

    file_fields = config["file_fields"]
    form_errors, error_tabs, error_tab, reselect_fields = [], [], "content", []

    if request.method in ("GET", "HEAD") and not is_live_hero:
        _record_non_hero_draft_version_in_session(request, store, section, kind)

    if request.method == "POST":
        if not is_live_hero and request.POST.get("media_conflict_blocked") == "1":
            return _render_stale_form_conflict_response(
                request, store, section, kind, config, item=item
            )
        obj = item or model(store=store, section=None if is_live_hero else section)
        asset_field_for = config.get("asset_fields") or {}
        old_names = {
            f["name"]: (getattr(obj, f["name"]).name if obj.pk and getattr(obj, f["name"]) else None)
            for f in file_fields
        }
        old_asset_ids = {
            f["name"]: (getattr(obj, f"{asset_field_for[f['name']]}_id", None) if obj.pk and f["name"] in asset_field_for else None)
            for f in file_fields
        }
        written_new_files = []
        storage = getattr(model, file_fields[0]["name"]).field.storage
        committed = False
        db_committed = False
        try:
            is_live_published = False
            from apps.content.services import (
                cleanup_reusable_media_file,
                delete_media_asset_if_unreferenced,
            )

            # P05 / P19 / P20 / U01: Lock layout, re-validate active section & item_limit UNDER LOCK
            # BEFORE reading old_names/before_semantic or applying fields, and save ONLY intended fields.
            with transaction.atomic():
                if is_live_hero:
                    layout_service._lock_layout(store)
                    section = live_hero_service.revalidate_section_under_lock(store, section)
                    content_set, pk_map = live_hero_service.get_or_create_content_set_locked(
                        store, section, return_pk_map=True
                    )
                    if item is not None:
                        locked_pk = pk_map.get(item.pk, item.pk)
                        obj = HeroSlide.objects.select_for_update().filter(
                            pk=locked_pk, store=store, content_set=content_set
                        ).first()
                        if obj is None:
                            raise Http404
                    else:
                        if max_items and HeroSlide.objects.filter(store=store, content_set=content_set).count() >= max_items:
                            return HttpResponse(
                                "این بخش به حداکثر تعداد مجاز تصویر رسیده است؛ تصویر فعلی را ویرایش یا حذف کنید.",
                                status=409,
                                content_type="text/plain; charset=utf-8",
                            )
                        obj = model(store=store, section=None, content_set=content_set)
                        last = HeroSlide.objects.filter(content_set=content_set).order_by("-display_order").first()
                        obj.display_order = (last.display_order + 1) if last else 0
                    is_live_published = live_hero_service.is_section_published(section)
                else:
                    section, _locked_layout = _lock_and_revalidate_non_hero_draft_section(store, section, request=request, kind=kind, stable_id=stable_id)
                    if item is not None:
                        obj = model.objects.select_for_update().filter(pk=item.pk, section=section).first()
                        if obj is None:
                            raise Http404
                    else:
                        if max_items and model.objects.filter(section=section).count() >= max_items:
                            return HttpResponse(
                                "این بخش فقط یک تصویر دارد؛ تصویر فعلی را ویرایش یا حذف کنید.",
                                status=409,
                                content_type="text/plain; charset=utf-8",
                            )
                        obj = model(store=store, section=section)
                        last = model.objects.filter(section=section).order_by("-display_order").first()
                        obj.display_order = (last.display_order + 1) if last else 0

                old_names = {
                    f["name"]: (getattr(obj, f["name"]).name if obj.pk and getattr(obj, f["name"]) else None)
                    for f in file_fields
                }
                before_semantic = (
                    placement_semantic_payload(obj, _RELATED_NAME_FOR_KIND[kind]) if item is not None else None
                )

                obj.title = request.POST.get("title", "").strip()
                setattr(obj, config["text_field"], request.POST.get(config["text_field"], "").strip())
                obj.button_label = request.POST.get("button_label", "").strip()
                obj.show_button = request.POST.get("show_button") == "on"
                obj.is_active = request.POST.get("is_active") == "on"
                try:
                    _apply_destination_fields(obj, request)
                    destination_error = None
                except ValidationError as exc:
                    destination_error = exc

                asset_field_for = config.get("asset_fields") or {}
                old_asset_ids = {
                    f["name"]: (getattr(obj, f"{asset_field_for[f['name']]}_id", None) if obj.pk and f["name"] in asset_field_for else None)
                    for f in file_fields
                }
                touched_file_fields = []
                for f in file_fields:
                    name = f["name"]
                    if name in request.FILES:
                        setattr(obj, name, request.FILES[name])
                        touched_file_fields.append(name)
                    remove_field = f.get("remove_field")
                    if remove_field and request.POST.get(remove_field) == "on" and name not in request.FILES:
                        setattr(obj, name, "")
                        touched_file_fields.append(name)
                        if name in asset_field_for:
                            setattr(obj, f"{asset_field_for[name]}_id", None)
                            touched_file_fields.append(asset_field_for[name])

                if destination_error is not None:
                    raise destination_error

                obj.full_clean()
                if item is not None:
                    edit_fields = [
                        "title",
                        config["text_field"],
                        "button_label",
                        "show_button",
                        "is_active",
                        "destination_type",
                        "destination_category",
                        "destination_brand",
                        "destination_collection",
                        "destination_product",
                        "destination_external_url",
                        "open_in_new_tab",
                        "updated_at",
                    ] + touched_file_fields
                    # Keep only fields actually present on this model (e.g. StoryRailItem/Banner)
                    model_field_names = {fld.name for fld in model._meta.fields}
                    edit_fields = [fn for fn in edit_fields if fn in model_field_names]
                    obj.save(update_fields=edit_fields)
                else:
                    obj.save()
                storage = getattr(model, file_fields[0]["name"]).field.storage
                _collect_committed_new_files(obj, file_fields, old_names, written_new_files)
                # Q3-03: Verify every newly uploaded file actually persisted in storage before commit
                for uploaded_fn in touched_file_fields:
                    if uploaded_fn in request.FILES:
                        saved_field = getattr(obj, uploaded_fn, None)
                        saved_name = getattr(saved_field, "name", None) if saved_field else None
                        if not saved_name or not storage.exists(saved_name):
                            raise OSError(f"Storage failed to persist uploaded file for {uploaded_fn}")

                changed = set()
                legacy_files_to_cleanup = []
                asset_field_for = config.get("asset_fields") or {}
                for f in file_fields:
                    name = f["name"]
                    new_name = getattr(obj, name).name if getattr(obj, name) else None
                    if old_names[name] != new_name:
                        changed.add(name)
                        continue
                    remove_field = f.get("remove_field")
                    asset_field = asset_field_for.get(name)
                    if (
                        remove_field and asset_field and name not in request.FILES
                        and request.POST.get(remove_field) == "on"
                        and old_asset_ids.get(name)
                    ):
                        changed.add(name)
                old_assets = _sync_asset_references(
                    obj, config, store, changed_fields=changed,
                    original_names={name: upload.name for name, upload in request.FILES.items()},
                ) if changed else {}

                # Retention-First (MED-001): schedule post-commit retention hooks only after commit.
                old_asset_list = []
                for f in file_fields:
                    name = f["name"]
                    if name not in changed or not old_names[name]:
                        continue
                    asset_field = asset_field_for.get(name)
                    old_asset = old_assets.get(asset_field) if asset_field else None
                    if old_asset is not None:
                        old_asset_list.append(old_asset)
                    else:
                        legacy_files_to_cleanup.append(old_names[name])

                # Q3-03: Register FIFO db_committed sentinel BEFORE any post-commit cleanup hook
                # so if a later on_commit callback raises during atomic.__exit__(), we KNOW the DB
                # commit already succeeded and NEVER delete newly committed files or fake rollback.
                def _mark_db_committed():
                    nonlocal db_committed
                    db_committed = True

                def _post_commit_cleanup(assets=old_asset_list, legacy=legacy_files_to_cleanup, st=storage):
                    for a in assets:
                        try:
                            delete_media_asset_if_unreferenced(a)
                        except Exception:
                            logger.exception("Post-commit MediaAsset retention cleanup failed")
                    for legacy_name in legacy:
                        try:
                            cleanup_reusable_media_file(legacy_name, st)
                        except Exception:
                            logger.exception("Post-commit legacy media file cleanup failed")

                transaction.on_commit(_mark_db_committed)
                transaction.on_commit(_post_commit_cleanup)
            committed = True
            db_committed = True
        except _StaleSectionConflict:
            if not (committed or db_committed):
                _collect_committed_new_files(obj, file_fields, old_names, written_new_files)
                _cleanup_failed_upload_files(written_new_files, old_names=old_names, storage=storage)
            return _render_stale_form_conflict_response(
                request, store, section, kind, config, item=item
            )
        except (ValidationError, IntegrityError, OSError, DatabaseError) as exc:
            if committed or db_committed:
                raise
            _collect_committed_new_files(obj, file_fields, old_names, written_new_files)
            _cleanup_failed_upload_files(written_new_files, old_names=old_names, storage=storage)
            if isinstance(exc, (OSError, DatabaseError)) and not isinstance(exc, IntegrityError):
                error_message = "ذخیرهٔ فایل تصویر یا ثبت اطلاعات با خطای سیستمی مواجه شد؛ اطلاعات قبلی بدون تغییر حفظ شدند. لطفاً دوباره تلاش کنید."
                form_errors, error_tabs, error_tab = [error_message], ["media"], "media"
            else:
                form_errors, error_tabs, error_tab = _media_form_errors(exc)
                error_message = " — ".join(form_errors) if form_errors else "ذخیره انجام نشد؛ لطفاً خطاهای فرم را بررسی کنید."
            if not _is_r4_inline(request):
                messages.error(request, error_message)
            reselect_fields = [f["name"] for f in file_fields if f["name"] in request.FILES]
            for f in file_fields:
                setattr(obj, f["name"], old_names.get(f["name"]) or "")
                if f["name"] in asset_field_for:
                    setattr(obj, f"{asset_field_for[f['name']]}_id", old_asset_ids.get(f["name"]))
            if item is None:
                # Q2-02: Reset phantom PK left on in-memory instance after rolled-back INSERT
                obj.pk = None
                obj._state.adding = True
                obj._state.db = None
            if reselect_fields:
                form_errors = form_errors + [_RESELECT_FILE_SUMMARY]
            item = obj

        if committed:
            if is_live_hero:
                if is_live_published:
                    save_msg = _LIVE_HERO_SAVE_ACTIVE_MSG if obj.is_active else _LIVE_HERO_SAVE_INACTIVE_MSG
                else:
                    save_msg = _LIVE_HERO_SAVE_DRAFT_ONLY_MSG
                _flash_success(request, save_msg)
            else:
                _flash_success(request, f"«{config['label']}» ذخیره شد")
            # Media-publish-dirty final hardening — ``r4:media-changed`` must
            # mean a publication-semantic change actually happened, not
            # merely that ``.save()`` ran. ADD (``before_semantic is None``)
            # is unconditionally real; an EDIT that re-saves the exact same
            # render-visible values (only e.g. touching ``updated_at``, which
            # is never part of this payload) must NOT flip the Draft to
            # "منتشرنشده". Same shared helper ``compute_fingerprint`` uses —
            # "the same Placement, unchanged" is defined exactly once.
            after_semantic = placement_semantic_payload(obj, _RELATED_NAME_FOR_KIND[kind])
            semantic_changed = before_semantic is None or before_semantic != after_semantic
            # Phase 5 Task 4 (final review fix) — when the save came from the R4
            # inline manager (explicit marker), return the refreshed manager
            # body so the merchant stays inside R4; a redirect would be
            # re-followed by htmx WITHOUT the R4-inline header and would render
            # the legacy full page. The legacy full-page flow still redirects
            # exactly as before. Same canonical list body either way.
            if _is_r4_inline(request):
                items = _media_items_for_section(store, section, kind, config)
                response = render(
                    request,
                    "dashboard/storefront_builder/partials/section_media_manager_body.html",
                    {
                        "section": section, "items": items, "kind": kind, "config": config,
                        **_live_hero_context(store, section, kind),
                    },
                )
                # R4 heavy-editor modal — the form lives in the Studio's
                # media-editor dialog (its own htmx target), so the refreshed
                # list is retargeted into the Inspector's manager and the
                # dialog is told (after the swap) that the save finished. A
                # validation failure never reaches here: it re-renders the
                # form into the dialog's own target with no retarget.
                response.headers["HX-Retarget"] = "[data-r4-media-manager]"
                response.headers["HX-Reswap"] = "innerHTML"
                response.headers["HX-Trigger-After-Swap"] = _R4_MEDIA_MODAL_SAVED_EVENT
                return _media_changed_response(response, live_published=is_live_published) if semantic_changed else response
            response = redirect("dashboard:storefront-builder-section-media-list-stable", stable_id=section.stable_id, kind=kind)
            return _media_changed_response(response, live_published=is_live_published) if semantic_changed else response

    from apps.catalog.models import Brand, Category, MerchantCollection

    categories = Category.objects.filter(store=store, is_active=True).order_by("order", "name")
    brands = Brand.objects.filter(store=store, is_active=True).order_by("name")
    collections = MerchantCollection.objects.filter(store=store, is_active=True).order_by("name")
    # Phase 5 Task 4 (remediation R1a + final review fix) — body-only form
    # under HX-Request so the add/edit form loads INLINE in the R4 Inspector;
    # unchanged full page otherwise. The htmx submit/cancel wiring back into the
    # inline manager is gated by the EXPLICIT R4-inline marker, never HX-Request
    # alone (a legacy full page never sends the marker, so it submits normally).
    # Same canonical view/persistence, no second form.
    is_hx = request.headers.get("HX-Request") == "true"
    is_r4_inline = _is_r4_inline(request)
    template_name = (
        "dashboard/storefront_builder/partials/section_media_form_body.html"
        if is_hx
        else "dashboard/storefront_builder/partials/section_media_form.html"
    )
    return render(request, template_name, {
        "section": section, "item": item, "kind": kind, "config": config,
        "media_version_token": build_non_hero_version_token(store, section, kind),
        "categories": categories, "brands": brands, "collections": collections,
        "inline_media": is_r4_inline,
        "form_errors": form_errors, "error_tabs": error_tabs, "error_tab": error_tab,
        "reselect_fields": reselect_fields,
        # R4-14 — the upload guide resolves its frames from THIS section (its own design/fit/focal settings)
        "guide_sections": [section],
        "guide_slot_index": _resolve_banner_slot_index(section, kind, item),
    })


def _adopt_notice(result) -> str:
    """Merchant-facing outcome of an adoption attempt (created / skipped / nothing)."""
    if result.created:
        text = f"{result.created} تصویر پیش‌فرض قابل‌ویرایش شد."
        if result.skipped:
            text += f" {result.skipped} مورد بدون فایل تصویر کپی نشد."
        return text
    if result.skipped:
        return f"هیچ موردی کپی نشد: {result.skipped} تصویر پیش‌فرض فایل تصویری ندارد."
    return "موردی برای تبدیل نبود: تصویر پیش‌فرضی وجود ندارد یا این بخش از قبل مورد فعالِ اختصاصی دارد."


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_adopt_defaults(request, pk=None, kind=None, stable_id=None):
    """Make the store-wide DEFAULT media a section is currently showing editable.

    An explicit, merchant-triggered, non-destructive copy (see
    ``services.media_defaults_service``): the originals are never touched.
    For ``hero-slides``, adopts into the canonical live ``HeroSlideContentSet``;
    for versioned media (``banners``, ``story-items``), copies into the Draft section.
    A no-op (no copies, no changed signal) when the fallback is not in
    effect — which also makes a double submit harmless.
    """
    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name='dashboard:storefront-builder-section-media-adopt-defaults')
    if stale is not None:
        return stale
    config = _media_config(kind, section)
    if config.get("no_defaults"):
        raise Http404   # a section type that owns exactly its own picture never adopts the store-wide default rows
    store = _resolve_store(request)
    is_live_published = False
    if _is_live_hero_kind(kind):
        result = live_hero_service.adopt_store_defaults_to_live_hero(
            store, section, asset_fields=config.get("asset_fields") or {},
        )
        is_live_published = live_hero_service.is_section_published(section)
    else:
        try:
            with transaction.atomic():
                section, _ = _lock_and_revalidate_non_hero_draft_section(store, section, request=request, kind=kind, stable_id=stable_id)
                result = media_defaults_service.adopt_store_defaults(
                    section, model=config["model"], related_name=_RELATED_NAME_FOR_KIND[kind],
                    asset_fields=config.get("asset_fields") or {},
                )
        except _StaleSectionConflict:
            return _stale_conflict_response(request, current=section)
    notice = _adopt_notice(result)
    if _is_r4_inline(request) or request.headers.get("HX-Request") == "true":
        # The notice is rendered inside the refreshed list (created / skipped /
        # nothing to adopt) — never a flash the R4 shell would not display.
        response = _media_list_body(request, section, kind, config, notice=notice)
    else:
        (messages.success if result.created else messages.warning)(request, notice)
        response = redirect("dashboard:storefront-builder-section-media-list-stable", stable_id=section.stable_id, kind=kind)
    return _media_changed_response(response, live_published=is_live_published) if result.created else response


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_delete(request, pk=None, kind=None, item_pk=None, stable_id=None):
    """حذفِ یک Placement.

    Phase 0.5 — تصمیمِ مالک ۸ (حذفِ امن) + MED-001 (Retention-First،
    تصمیمِ معمار): این Placement حذف می‌شود، اما ``MediaAsset``هایی که
    ارجاع می‌دهد **هرگز** حذف نمی‌شوند — نه ردیفِ متادیتا، نه فایلِ
    فیزیکی — چه هنوز از جایِ دیگری ارجاع شوند چه نشوند. ``delete_media_
    asset_if_unreferenced`` صدا زده می‌شود که اکنون صرفاً یک no-opِ
    نگه‌دارنده است.

    برایِ ردیف‌هایِ قدیمی‌تر (بدونِ asset FK — از قبل از Phase 0.5) هم
    دقیقاً همینِ سیاست: نامِ فایلِ قدیمی به ``cleanup_reusable_media_file``
    سپرده می‌شود که آن هم اکنون صرفاً یک no-opِ نگه‌دارنده است — هرگز
    ``storage.delete`` مستقیم."""
    from apps.content.services import cleanup_reusable_media_file, delete_media_asset_if_unreferenced

    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name='dashboard:storefront-builder-section-media-delete', item_pk=item_pk)
    if stale is not None:
        return stale
    config = _media_config(kind, section)
    store = _resolve_store(request)
    is_live_hero = _is_live_hero_kind(kind)
    is_live_published = False
    asset_field_map = config["asset_fields"]
    legacy_cleanup_names = []
    assets_to_check = []
    storage = None

    try:
        with transaction.atomic():
            if is_live_hero:
                layout_service._lock_layout(store)
                section = live_hero_service.revalidate_section_under_lock(store, section)
                content_set, pk_map = live_hero_service.get_or_create_content_set_locked(
                    store, section, return_pk_map=True
                )
                item = get_object_or_404(HeroSlide.objects.select_for_update(), pk=pk_map.get(item_pk, item_pk), store=store, content_set=content_set)
                is_live_published = live_hero_service.is_section_published(section)
            else:
                section, _ = _lock_and_revalidate_non_hero_draft_section(store, section, request=request, kind=kind, stable_id=stable_id)
                item = get_object_or_404(config["model"].objects.select_for_update(), pk=item_pk, section=section)

            for file_field, asset_field in asset_field_map.items():
                asset = getattr(item, asset_field, None)
                if asset is not None:
                    assets_to_check.append(asset)
                else:
                    file_obj = getattr(item, file_field, None)
                    if file_obj:
                        legacy_cleanup_names.append(file_obj.name)
            storage_field = getattr(item, config["file_fields"][0]["name"], None)
            storage = storage_field.storage if storage_field is not None else None

            item.delete()
    except _StaleSectionConflict:
        return _stale_conflict_response(request, current=section)

    for asset in assets_to_check:
        delete_media_asset_if_unreferenced(asset)

    if storage is not None:
        for legacy_name in legacy_cleanup_names:
            cleanup_reusable_media_file(legacy_name, storage)

    _flash_success(request, f"«{config['label']}» حذف شد")
    return _media_changed_response(
        _media_list_body(request, section, kind, config),
        live_published=is_live_published,
    )


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_toggle(request, pk=None, kind=None, item_pk=None, stable_id=None):
    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name='dashboard:storefront-builder-section-media-toggle', item_pk=item_pk)
    if stale is not None:
        return stale
    config = _media_config(kind, section)
    store = _resolve_store(request)
    is_live_hero = _is_live_hero_kind(kind)
    is_live_published = False
    try:
        with transaction.atomic():
            if is_live_hero:
                layout_service._lock_layout(store)
                section = live_hero_service.revalidate_section_under_lock(store, section)
                content_set, pk_map = live_hero_service.get_or_create_content_set_locked(
                    store, section, return_pk_map=True
                )
                item = get_object_or_404(HeroSlide.objects.select_for_update(), pk=pk_map.get(item_pk, item_pk), store=store, content_set=content_set)
                is_live_published = live_hero_service.is_section_published(section)
            else:
                section, _ = _lock_and_revalidate_non_hero_draft_section(store, section, request=request, kind=kind, stable_id=stable_id)
                item = get_object_or_404(config["model"].objects.select_for_update(), pk=item_pk, section=section)
            item.is_active = not item.is_active
            item.save(update_fields=["is_active", "updated_at"])
    except _StaleSectionConflict:
        return _stale_conflict_response(request, current=section)
    return _media_changed_response(
        _media_list_body(request, section, kind, config),
        live_published=is_live_published,
    )


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_move(request, pk=None, kind=None, item_pk=None, stable_id=None):
    """جابه‌جاییِ یک آیتم به بالا/پایین — fallback برایِ موبایل/کیبورد،
    دقیقاً همان الگویِ ``storefront_section_move`` برایِ خودِ section."""
    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name='dashboard:storefront-builder-section-media-move', item_pk=item_pk)
    if stale is not None:
        return stale
    config = _media_config(kind, section)
    model = config["model"]
    related_name = _RELATED_NAME_FOR_KIND[kind]
    direction = request.POST.get("direction")
    store = _resolve_store(request)
    is_live_hero = _is_live_hero_kind(kind)
    is_live_published = False
    moved = False

    try:
        with transaction.atomic():
            if is_live_hero:
                layout_service._lock_layout(store)
                section = live_hero_service.revalidate_section_under_lock(store, section)
                content_set, pk_map = live_hero_service.get_or_create_content_set_locked(
                    store, section, return_pk_map=True
                )
                item = get_object_or_404(HeroSlide.objects.select_for_update(), pk=pk_map.get(item_pk, item_pk), store=store, content_set=content_set)
                siblings = list(HeroSlide.objects.select_for_update().filter(store=store, content_set=content_set).order_by("display_order", "id"))
                is_live_published = live_hero_service.is_section_published(section)
            else:
                section, _ = _lock_and_revalidate_non_hero_draft_section(store, section, request=request, kind=kind, stable_id=stable_id)
                item = get_object_or_404(model.objects.select_for_update(), pk=item_pk, section=section)
                siblings = list(model.objects.select_for_update().filter(section=section).order_by("display_order", "id"))

            index = next((i for i, s in enumerate(siblings) if s.pk == item.pk), None)
            if index is not None:
                swap_index = index - 1 if direction == "up" else index + 1
                if 0 <= swap_index < len(siblings):
                    before_sequence = [placement_semantic_payload(s, related_name) for s in siblings]
                    siblings[index].display_order, siblings[swap_index].display_order = (
                        siblings[swap_index].display_order, siblings[index].display_order,
                    )
                    after_sequence = [
                        placement_semantic_payload(s, related_name)
                        for s in sorted(siblings, key=lambda s: (s.display_order, s.id))
                    ]
                    if after_sequence != before_sequence:
                        model.objects.bulk_update(
                            [siblings[index], siblings[swap_index]], ["display_order"],
                        )
                        moved = True
    except _StaleSectionConflict:
        return _stale_conflict_response(request, current=section)

    response = _media_list_body(request, section, kind, config)
    return _media_changed_response(response, live_published=is_live_published) if moved else response


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_reorder(request, pk=None, kind=None, stable_id=None):
    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name='dashboard:storefront-builder-section-media-reorder')
    if stale is not None:
        return stale
    config = _media_config(kind, section)
    model = config["model"]
    item_ids = request.POST.getlist("item_ids")
    store = _resolve_store(request)
    is_live_hero = _is_live_hero_kind(kind)
    is_live_published = False

    # P07: Validate raw item_ids syntax and duplicates before acquiring locks or creating any content set.
    if not item_ids:
        return _media_list_body(request, section, kind, config)
    try:
        parsed_ids = [int(i) for i in item_ids]
    except (TypeError, ValueError):
        messages.error(request, "فهرست مرتب‌سازی نامعتبر است — ترتیب تغییر نکرد")
        return _media_list_body(request, section, kind, config)
    if len(set(parsed_ids)) != len(parsed_ids):
        messages.error(request, "فهرست مرتب‌سازی شامل شناسه‌ی تکراری است — ترتیب تغییر نکرد")
        return _media_list_body(request, section, kind, config)

    with transaction.atomic():
        if is_live_hero:
            layout_service._lock_layout(store)
            section = live_hero_service.revalidate_section_under_lock(store, section)
            # P07 & P25: NEVER create a HeroSlideContentSet on an inherited slider or on an
            # identical permutation during reorder!
            content_set = live_hero_service.get_content_set(store, section)
            if content_set is None:
                # Section has no live content set yet (e.g. inherited store-wide defaults or raw legacy rows).
                # Compare requested ordered PK sequence to current canonical order BEFORE adoption/cloning.
                managed_ordered_ids = list(
                    live_hero_service.list_managed_hero_slides(store, section).values_list("pk", flat=True)
                )
                if (
                    not managed_ordered_ids
                    or len(parsed_ids) != len(managed_ordered_ids)
                    or set(parsed_ids) != set(managed_ordered_ids)
                ):
                    return _media_list_body(request, section, kind, config)
                if parsed_ids == managed_ordered_ids:
                    return _media_list_body(request, section, kind, config)
                content_set, pk_map = live_hero_service.get_or_create_content_set_locked(
                    store, section, return_pk_map=True
                )
                parsed_ids = [pk_map.get(i, i) for i in parsed_ids]
            scope_qs = HeroSlide.objects.filter(store=store, content_set=content_set)
            is_live_published = live_hero_service.is_section_published(section)
        else:
            try:
                section, _ = _lock_and_revalidate_non_hero_draft_section(store, section, request=request, kind=kind, stable_id=stable_id)
            except _StaleSectionConflict:
                return _stale_conflict_response(request, current=section)
            scope_qs = model.objects.select_for_update().filter(section=section)

        current_ordered_ids = list(scope_qs.order_by("display_order", "id").values_list("pk", flat=True))
        # P16: Require an exact complete permutation (no missing, stale, duplicate, or foreign IDs).
        if (
            not current_ordered_ids
            or len(parsed_ids) != len(current_ordered_ids)
            or set(parsed_ids) != set(current_ordered_ids)
        ):
            return _media_list_body(request, section, kind, config)
        # P25: Identical canonical PK order is a strict no-op even when stored display_order is sparse.
        if parsed_ids == current_ordered_ids:
            return _media_list_body(request, section, kind, config)

        for index, item_id in enumerate(parsed_ids):
            scope_qs.filter(pk=item_id).update(display_order=index)

    return _media_changed_response(
        _media_list_body(request, section, kind, config),
        live_published=is_live_published,
    )

def _resolve_banner_slot_index(section, kind: str, item) -> int | None:
    """Return 0-based rendered display position of an active banner inside a multi_banner section.

    Matches the live storefront render order (``is_active=True`` ordered by ``display_order, id``).
    Inactive banners are not assigned a rendered Mosaic slot, so ``None`` is returned for them
    instead of asserting a fixed slot dimension.
    """
    if kind != "banners" or getattr(section, "section_key", "") != "multi_banner":
        return None
    from apps.content.models import PromotionalBanner

    if item is not None and getattr(item, "pk", None) and not getattr(item, "is_active", True):
        return None
    active_ids = list(
        PromotionalBanner.objects.filter(section=section, is_active=True)
        .order_by("display_order", "id")
        .values_list("id", flat=True)
    )
    if item is not None and getattr(item, "pk", None) in active_ids:
        return active_ids.index(item.pk)
    return len(active_ids)


_MEDIA_KIND_BY_SECTION_KEY = {
    "hero_banner": "hero-slides",
    "image_slider": "hero-slides",
    "single_banner": "banners",
    "multi_banner": "banners",
    "linked_image": "banners",
    "story_rail": "story-items",
}



def _collect_scoped_media_entries(store, *, section_keys=None):
    """Read-only collector for media-bearing sections of ``store`` deduplicated by
    ``(store, page_type, resource_key, stable_id)`` across current Draft and Published versions.
    Never creates a Draft, never mutates, never includes ARCHIVED/deleted sections."""
    from .models import StorefrontLayout, StorefrontSection

    keys_filter = tuple(section_keys) if section_keys is not None else tuple(_MEDIA_KIND_BY_SECTION_KEY.keys())
    layout = StorefrontLayout.objects.select_related("draft_version", "published_version").filter(store=store).first()
    draft = layout.draft_version if layout else None
    published = layout.published_version if layout else None

    pub_by_key = {}
    if published is not None:
        for ps in (
            StorefrontSection.objects.filter(
                page__version=published,
                section_key__in=keys_filter,
            )
            .select_related("page__version")
            .order_by("page__page_type", "page__resource_key", "order", "id")
        ):
            pub_by_key[(ps.page.page_type, ps.page.resource_key, ps.stable_id)] = ps

    draft_by_key = {}
    if draft is not None:
        for ds in (
            StorefrontSection.objects.filter(
                page__version=draft,
                section_key__in=keys_filter,
            )
            .select_related("page__version")
            .order_by("page__page_type", "page__resource_key", "order", "id")
        ):
            draft_by_key[(ds.page.page_type, ds.page.resource_key, ds.stable_id)] = ds

    seen_keys = []
    for k in list(pub_by_key.keys()) + list(draft_by_key.keys()):
        if k not in seen_keys:
            seen_keys.append(k)

    entries = []
    title_counts = {}
    for key in seen_keys:
        pub_sec = pub_by_key.get(key)
        draft_sec = draft_by_key.get(key)
        sec = draft_sec or pub_sec
        kind = _MEDIA_KIND_BY_SECTION_KEY[sec.section_key]
        cfg = _media_config(kind, sec)
        model = cfg["model"]
        is_live_hero = _is_live_hero_kind(kind)
        if is_live_hero:
            item_count = len(live_hero_service.list_managed_hero_slides(store, sec))
            pub_count = item_count if pub_sec is not None else 0
        else:
            item_count = model.objects.filter(section=draft_sec).count() if draft_sec is not None else 0
            pub_count = model.objects.filter(section=pub_sec).count() if pub_sec is not None else 0
        title = (sec.settings.get("title") if isinstance(sec.settings, dict) else "") or cfg["label"]
        title_counts[title] = title_counts.get(title, 0) + 1
        entries.append({
            "section": sec,
            "title": title,
            "kind": kind,
            "page_type": sec.page.page_type,
            "resource_key": sec.page.resource_key,
            "page_label": sec.page.get_page_type_display() if hasattr(sec.page, "get_page_type_display") else sec.page.page_type,
            "stable_short": str(sec.stable_id)[:8],
            "draft_count": item_count,
            "has_published": pub_sec is not None,
            "has_draft": draft_sec is not None,
            "is_draft_only": pub_sec is None,
            "is_live_hero": is_live_hero,
            "published_count": pub_count,
            "media_version_token": build_non_hero_version_token(store, draft_sec, kind) if (not is_live_hero and draft_sec is not None) else "",
        })
    for e in entries:
        e["duplicate_title"] = title_counts.get(e["title"], 0) > 1
    return entries, draft, published


@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_media_hub(request):
    """Unified, read-only Media Management Hub for all media-bearing sections across the store's active layout."""
    store = _resolve_store(request)
    entries, draft, published = _collect_scoped_media_entries(store)
    if draft is not None:
        for e in entries:
            if not e["is_live_hero"] and e["has_draft"]:
                _record_non_hero_draft_version_in_session(request, store, e["section"], e["kind"])
    return render(request, "dashboard/storefront_builder/media_hub.html", {
        "entries": entries,
        "draft": draft,
        "published": published,
        "active_page": "storefront_media_hub",
    })


@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_sliders_hub(request):
    """NAV-01: Independent, read-only scoped entry for managing the tenant's Hero/Image Sliders."""
    store = _resolve_store(request)
    entries, draft, published = _collect_scoped_media_entries(
        store, section_keys=("hero_banner", "image_slider"),
    )
    return render(request, "dashboard/storefront_builder/sliders_hub.html", {
        "entries": entries,
        "draft": draft,
        "published": published,
        "active_page": "storefront_sliders",
    })


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_legacy_draft_action(request, pk=None, kind=None, stable_id=None):
    """Explicit, permission-gated merchant action to recover or discard archived legacy draft slides."""
    if not _is_live_hero_kind(kind):
        raise Http404
    section, stale = _resolve_section_or_stale_response(request, pk=pk, stable_id=stable_id, kind=kind, url_name='dashboard:storefront-builder-section-media-legacy-draft-action')
    if stale is not None:
        return stale
    config = _media_config(kind, section)
    store = _resolve_store(request)
    action = (request.POST.get("action") or "").strip()
    confirmed = request.POST.get("confirm") in ("1", "true", "on", "yes")
    if action not in ("discard", "recover_append", "recover_replace") or not confirmed:
        err_msg = "تأیید صریح عملیات برای بازیابی یا حذف آرشیو پیش‌نویس الزامی است"
        messages.error(request, err_msg)
        return _media_list_body(request, section, kind, config, notice=err_msg)

    is_live_published = live_hero_service.is_section_published(section)
    changed = False
    notice = None
    if action == "discard":
        changed = live_hero_service.discard_legacy_draft_slides(store, section, actor=request.user)
        if changed:
            notice = "آرشیو پیش‌نویس قدیمی اسلایدر کنار گذاشته شد"
            _flash_success(request, notice)
        else:
            notice = "آرشیو پیش‌نویس قدیمی برای این بخش وجود ندارد"
            messages.info(request, notice)
    else:
        try:
            acted, count = live_hero_service.recover_legacy_draft_slides(
                store,
                section,
                replace_existing=(action == "recover_replace"),
                actor=request.user,
                return_acted=True,
            )
            if acted:
                changed = True
                notice = (
                    f"بازیابی پیش‌نویس قدیمی با موفقیت انجام شد ({count} اسلاید)"
                    if count
                    else "وضعیت آرشیو پیش‌نویس قدیمی اعمال شد"
                )
                _flash_success(request, notice)
            else:
                notice = "آرشیو پیش‌نویس قدیمی برای این بخش وجود ندارد"
                messages.info(request, notice)
        except ValidationError:
            notice = "امکان بازیابی برخی اسلایدهای آرشیوشده وجود نداشت؛ آرشیو دست‌نخورده حفظ شد"
            messages.error(request, notice)

    response = _media_list_body(request, section, kind, config, notice=notice)
    return _media_changed_response(response, live_published=is_live_published) if changed else response


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_start_edit(request, pk=None, kind=None, stable_id=None):
    """U02: Explicit POST action to start editing a published-only non-Hero section by creating
    (or reusing) the store's Draft under lock and redirecting to the editable Draft section."""
    from .models import StorefrontLayoutVersion, StorefrontSection

    store = _resolve_store(request)
    if _is_live_hero_kind(kind or ""):
        raise Http404

    with transaction.atomic():
        layout = layout_service._lock_layout(store)
        if stable_id is not None:
            page_type = (request.POST.get("page_type") or "").strip()
            resource_key = (request.POST.get("resource_key") or "").strip()
            target = None
            for vid in [v for v in (layout.draft_version_id, layout.published_version_id) if v]:
                qs = StorefrontSection.objects.select_related("page__version").filter(
                    stable_id=stable_id,
                    page__version__layout__store=store,
                    page__version_id=vid,
                )
                if page_type:
                    qs = qs.filter(page__page_type=page_type)
                if resource_key:
                    qs = qs.filter(page__resource_key=resource_key)
                matches = list(qs[:2])
                if len(matches) > 1:
                    raise Http404
                if len(matches) == 1:
                    target = matches[0]
                    break
            if target is None:
                raise Http404
        else:
            target = (
                StorefrontSection.objects.select_related("page__version")
                .filter(pk=pk, page__version__layout__store=store)
                .exclude(page__version__status=StorefrontLayoutVersion.Status.ARCHIVED)
                .first()
            )
            if target is None:
                raise Http404

        _media_config(kind, target)
        draft = layout_service.get_or_create_draft(store, user=request.user)
        draft_sec = (
            StorefrontSection.objects.filter(
                page__version=draft,
                page__page_type=target.page.page_type,
                page__resource_key=target.page.resource_key,
                stable_id=target.stable_id,
            )
            .first()
        )
        if draft_sec is None:
            # Q3-02: Section exists on Published but was removed from active Draft -> 409 Conflict
            list_url = reverse(
                "dashboard:storefront-builder-section-media-list-stable" if stable_id is not None else "dashboard:storefront-builder-section-media-list",
                kwargs=({"stable_id": target.stable_id, "kind": kind} if stable_id is not None else {"pk": target.pk, "kind": kind}),
            )
            return _stale_conflict_response(request, fresh_url=list_url, current=target)

    return redirect("dashboard:storefront-builder-section-media-list-stable", stable_id=draft_sec.stable_id, kind=kind)


@require_POST
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def storefront_section_media_publish_live(request, stable_id, kind):
    """U05 / Q2-01 / Q2-04 / Q2-06: Safe, locked, fingerprint-preserving per-section live media sync
    for NON-HERO versioned sections ONLY (``banners``, ``story-items``).
    Hero sections exclusively use canonical ``HeroSlideContentSet`` + ``live_hero_service`` (never a second engine)."""
    import uuid
    from .models import StorefrontSection

    if kind not in VERSIONED_NON_HERO_MEDIA_KINDS:
        raise Http404
    try:
        normalized_stable_id = uuid.UUID(str(stable_id))
    except (ValueError, TypeError, AttributeError):
        raise Http404

    store = _resolve_store(request)
    page_type = (request.POST.get("page_type") or request.GET.get("page_type") or "").strip()
    resource_key = (request.POST.get("resource_key") or request.GET.get("resource_key") or "").strip()

    try:
        with transaction.atomic():
            layout = layout_service._lock_layout(store)
            if not StorefrontSection.objects.filter(
                stable_id=normalized_stable_id,
                page__version__layout__store=store,
            ).exists():
                raise Http404
            if not layout.draft_version_id or not layout.published_version_id:
                return _stale_conflict_response(request)

            draft_qs = StorefrontSection.objects.select_related("page__version").select_for_update().filter(
                stable_id=normalized_stable_id,
                page__version_id=layout.draft_version_id,
                page__version__layout__store=store,
            )
            if page_type:
                draft_qs = draft_qs.filter(page__page_type=page_type)
            if resource_key:
                draft_qs = draft_qs.filter(page__resource_key=resource_key)
            draft_matches = list(draft_qs[:2])
            if len(draft_matches) > 1:
                raise Http404
            if len(draft_matches) == 0:
                pub_only_qs = StorefrontSection.objects.select_related("page__version").filter(
                    stable_id=normalized_stable_id,
                    page__version_id=layout.published_version_id,
                    page__version__layout__store=store,
                )
                if page_type:
                    pub_only_qs = pub_only_qs.filter(page__page_type=page_type)
                if resource_key:
                    pub_only_qs = pub_only_qs.filter(page__resource_key=resource_key)
                pub_only = list(pub_only_qs[:2])
                if len(pub_only) == 1:
                    _media_config(kind, pub_only[0])
                    ro_url = reverse(
                        "dashboard:storefront-builder-section-media-list-stable",
                        kwargs={"stable_id": pub_only[0].stable_id, "kind": kind},
                    )
                    return _stale_conflict_response(request, fresh_url=ro_url, current=pub_only[0])
                raise Http404
            draft_sec = draft_matches[0]
            _verify_non_hero_version_precondition(
                request,
                store,
                draft_sec,
                layout,
                kind=kind,
                stable_id=normalized_stable_id,
                require_signed_token=True,
            )
            config = _media_config(kind, draft_sec)

            pub_sec = (
                StorefrontSection.objects.select_related("page__version")
                .select_for_update()
                .filter(
                    page__version_id=layout.published_version_id,
                    page__page_type=draft_sec.page.page_type,
                    page__resource_key=draft_sec.page.resource_key,
                    stable_id=draft_sec.stable_id,
                )
                .first()
            )
            if pub_sec is None:
                return _stale_conflict_response(request, current=draft_sec)
            # U05: Verify published counterpart is compatible with the targeted media kind
            _media_config(kind, pub_sec)

            model = config["model"]
            related_name = _RELATED_NAME_FOR_KIND[kind]
            model.objects.filter(section=pub_sec).delete()
            layout_service._clone_section_scoped_media(
                draft_sec, pub_sec, include_legacy_files=True, only_related_names=(related_name,)
            )
            published = layout.published_version
            published.content_fingerprint = published.compute_fingerprint()
            published.save(update_fields=["content_fingerprint", "updated_at"])
            pub_count = model.objects.filter(section=pub_sec).count()
    except _StaleSectionConflict:
        return _stale_conflict_response(request)

    title = (draft_sec.settings.get("title") if isinstance(draft_sec.settings, dict) else "") or config["label"]
    messages.success(
        request,
        f"رسانه‌های بخش «{title}» بدون انتشار تغییرات پیش‌نویسِ سایر بخش‌ها، روی فروشگاه زنده اعمال شد.",
    )
    if "application/json" in (request.headers.get("Accept") or ""):
        return JsonResponse({"ok": True, "stable_id": str(draft_sec.stable_id), "published_count": pub_count})
    return redirect("dashboard:storefront-builder-media-hub")
