"""Preset Application Service — Phase 6: اعمالِ یک ``LayoutPresetDefinition``
(``layout_preset_registry.py``) روی یک Draft.

قوانینِ معماریِ الزامی (طبقِ Phase 6 Audit):

- همیشه یک Draftِ صریح می‌گیرد (هرگز خودش «Draftِ جاری» را resolve
  نمی‌کند) — دقیقاً همان الگویِ ``bootstrap_service.apply_family_default_sections``.
  ``published_version`` هرگز از این ماژول قابلِ‌دسترس نیست.
- تراکنشی است: تمامِ اعتبارسنجی پیش از هر نوشتنی انجام می‌شود؛ اگر هرچیزی
  نامعتبر باشد، Draft کاملاً دست‌نخورده می‌ماند (نه نیمه‌اعمال‌شده).
- فقط ``StorefrontSection``هایِ صفحاتی که خودِ Preset صراحتاً پوشش داده
  حذف/بازسازی می‌شوند — صفحه‌ای که Preset آن را ذکر نکرده دست‌نخورده
  می‌ماند (طبقِ الزامِ صریحِ کار: «A preset may omit a page deliberately»).
- رنگ هرگز توسطِ این ماژول تغییر نمی‌کند مگر مرچنت هنوز هیچ Paletteای
  انتخاب نکرده باشد (فقط آنگاه پیشنهادِ Preset اعمال می‌شود) — Palette
  همیشه مستقل/آزاد می‌ماند (تصمیمِ مالک).
- هیچ محتوایِ کسب‌وکاریِ مرچنت (رسانه، محصول/دسته/کالکشنِ انتخابی، متنِ
  اعلانِ هدر) توسطِ این ماژول نوشته/پاک نمی‌شود — فقط section composition
  و تنظیماتِ ساختاری/بصری (طبقِ تفکیکِ صریحِ کار: STRUCTURAL/VISUAL در
  برابرِ MERCHANT CONTENT)."""

from __future__ import annotations

import dataclasses

from django.db import transaction

from .. import appearance_registry, global_region_registry, layout_preset_registry, section_registry
from ..layout_preset_registry import LayoutPresetDefinition
from ..models import StorefrontContainer, StorefrontLayoutVersion, StorefrontPage, StorefrontSection
from ..storefront_appearance.rendering import (
    ResolvedStoreAppearance,
    resolve_store_appearance_manifest_state,
)
from ..storefront_appearance.validation import validate_store_appearance_manifest
from ..variant_contract import build_template_provenance, validate_template_provenance
from . import appearance_authority_service, container_service, layout_service


class InvalidPresetError(Exception):
    """یک Preset (تعریف یا اعمال) نامعتبر است — Draft نباید تغییر کند."""


class UnknownPresetError(InvalidPresetError):
    """کلیدِ Preset درخواست‌شده در ``LAYOUT_PRESET_REGISTRY`` وجود ندارد."""


class BaselineResetError(Exception):
    """Acceptance Batch 2 (post-U11) — پایه‌یِ خطاهایِ عملیاتِ بازنشانیِ
    granular (field/component/section/page/header/footer) — جدا از
    ``InvalidPresetError`` چون این‌ها خطاهایِ *اعمالِ یک Preset* نیستند،
    بلکه خطاهایِ *بازنشانیِ چیزی که از قبل روی Draft هست* هستند."""


class NotABaselineSectionError(BaselineResetError):
    """این section هرگز از یک Ready Template baseline نیامده
    (``template_slot_key`` خالی است) — یک section کاملاً دستیِ مرچنت را
    نمی‌توان «بازنشانی به قالب» کرد، چون هیچ baselineای برایش وجود ندارد."""


class BaselineSlotNotFoundError(BaselineResetError):
    """``template_slot_key``ِ این section در عکسِ baselineِ فعلاً ذخیره‌شده
    پیدا نشد — مثلاً بعد از اینکه یک Ready Template *دیگر* رویِ همین Draft
    اعمال شده و یک عکسِ کاملاً جدید جایگزینِ قبلی شده."""


class BaselineFieldNotFoundError(BaselineResetError):
    """کلیدِ فیلدِ درخواست‌شده در baselineِ ثبت‌شده (نه section، نه ظاهر)
    وجود ندارد."""


class UnknownBaselinePageError(BaselineResetError):
    """این نوع صفحه بخشی از baselineِ Ready Templateِ اعمال‌شده روی این
    Draft نیست — Presetها می‌توانند عمداً یک صفحه را پوشش ندهند."""


class NoHeaderBaselineError(BaselineResetError):
    """Ready Templateِ اعمال‌شده هیچ overrideِ هدری تعریف نکرده — چیزی
    برایِ بازنشانیِ هدر به baseline وجود ندارد."""


class NoFooterBaselineError(BaselineResetError):
    """معادلِ ``NoHeaderBaselineError`` برایِ فوتر."""


class LockedSectionsPresentError(InvalidPresetError):
    """Phase 1 correction (spec §37 — Lock): یک/چند section از صفحاتی که
    این Preset صریحاً می‌خواهد جایگزین کند قفل هستند. اعمالِ Preset
    یعنی حذفِ کاملِ sectionهایِ آن صفحه و ساختِ فهرستِ تازه — این دقیقاً
    همان «حذفِ یک section قفل‌شده» است که ``storefront_section_remove``
    از مسیرِ تک‌section از قبل رد می‌کند؛ یک «مسیرِ جایگزین» (Preset) نباید
    بتواند همان محافظت را دور بزند. ``InvalidPresetError`` را ارث‌بری
    می‌کند تا کدِ ویوِ موجود (``except InvalidPresetError``) بدونِ تغییر
    این خطا را هم درست نشان دهد.

    ``locked_sections`` (اختیاری): فهرستِ ``{"id", "page", "section_key"}`` از
    sectionهای قفل‌شده — تا لایه‌ی UI به‌جایِ پیامِ عمومی، دقیقاً همان‌ها را
    نشان دهد؛ برایِ ساختنِ خطا بدونِ آن هم سازگار است."""

    def __init__(self, message="", *, locked_sections=None):
        super().__init__(message)
        self.locked_sections = list(locked_sections or [])


class ReplaceConfirmationRequiredError(InvalidPresetError):
    """Explicit Ready Template selection REPLACES the page composition with the
    template's exact recipe. When that would discard merchant-made design work
    the caller must have shown the merchant a confirmation first; this error is
    the server-side guarantee (never a client-only check) that nothing is
    replaced until the merchant explicitly confirmed. ``summary`` is the
    read-only ``describe_exact_replacement`` dry-run so the UI can say exactly
    what will be replaced."""

    def __init__(self, message="", *, summary=None):
        super().__init__(message)
        self.summary = dict(summary or {})


def _validate_appearance_overlay(base_config: dict, overlay: dict) -> dict:
    """اعتبارسنجیِ زیرمجموعه‌ی ساختاریِ ``appearance`` یک Preset — رویِ
    یک پیکربندیِ پایه (پیش‌فرضِ خنثی یا پیکربندیِ واقعیِ یک Draft) قرار
    می‌گیرد و از همان اعتبارسنجِ رسمیِ ادیتور
    (``layout_service.validate_appearance_config``) عبور می‌کند — پس هر
    قاعده‌ای که آن ادیتور اعمال می‌کند (enum بسته، بازه‌ی عدد، ...) اینجا
    هم رعایت می‌شود، بدونِ تکرارِ منطق."""
    merged = {**base_config, **overlay}
    return layout_service.validate_appearance_config(merged)


def _validate_header_overlay(base_config: dict, overlay: dict | None) -> dict | None:
    if overlay is None:
        return None
    merged = {**base_config, **overlay}
    return layout_service.validate_header_config(merged)


def _validate_footer_overlay(base_config: dict, overlay: dict | None) -> dict | None:
    if overlay is None:
        return None
    merged = {**base_config, **overlay}
    return layout_service.validate_footer_config(merged)


def validate_layout_preset(preset: LayoutPresetDefinition) -> None:
    """اعتبارسنجیِ کاملِ یک تعریفِ Preset، مستقل از هر Draftِ واقعی —
    همان چیزی که تستِ Presetهایِ درون‌ساخت باید پیش از هر اجرا تضمین
    کند (طبقِ الزامِ صریحِ کار: «Invalid built-in Presets should fail
    tests/startup validation rather than fail at runtime for a
    merchant»). بخشِ section/page از قبل در زمانِ import توسطِ
    ``layout_preset_registry._validate_page_composition_shape`` چک شده؛
    اینجا فقط appearance/header/footer (که به ``layout_service`` نیاز
    دارند) روی یک پایه‌ی خنثی (پیش‌فرض‌هایِ پلتفرم) چک می‌شود."""
    from ..models import APPEARANCE_CONFIG_DEFAULTS, FOOTER_CONFIG_DEFAULTS, HEADER_CONFIG_DEFAULTS

    try:
        _validate_appearance_overlay(dict(APPEARANCE_CONFIG_DEFAULTS), dict(preset.appearance))
        _validate_header_overlay(dict(HEADER_CONFIG_DEFAULTS), preset.header)
        _validate_footer_overlay(dict(FOOTER_CONFIG_DEFAULTS), preset.footer)
        for page_type, entries in preset.pages.items():
            _container_settings_for_entries(
                entries, preset_key=preset.key, page_type=page_type
            )
    except (
        layout_service.AppearanceConfigValidationError,
        layout_service.HeaderConfigValidationError,
        layout_service.FooterConfigValidationError,
    ) as exc:
        raise InvalidPresetError(f"Preset «{preset.key}» نامعتبر است: {exc}") from exc

    if preset.default_palette_slug is not None:
        from .. import appearance_registry
        if appearance_registry.get_palette(preset.default_palette_slug) is None:
            raise InvalidPresetError(
                f"Preset «{preset.key}»: پالتِ پیشنهادیِ «{preset.default_palette_slug}» در دسترس نیست"
            )


def _entry_runs(entries, *, row_key=lambda e: e.row_key):
    """Group entries exactly like Container legacy-row reconstruction.

    ``row_key`` extracts the row-grouping key from one entry — defaults to
    attribute access (``PresetSectionEntry``); Acceptance Batch 2 (post-U11)
    passes ``lambda e: e["row_key"]`` to run the exact same grouping over a
    ``template_baseline_snapshot``'s plain-dict section entries, so the
    snapshot's per-run Container settings can be derived without a second,
    possibly-diverging grouping implementation."""
    entries = list(entries)
    i = 0
    while i < len(entries):
        first = entries[i]
        key = row_key(first) or ""
        if not key:
            yield [first]
            i += 1
            continue
        run = [first]
        i += 1
        while i < len(entries) and (row_key(entries[i]) or "") == key:
            run.append(entries[i])
            i += 1
        yield run


def _broadcast_container_settings_to_entries(entries, prepared_container_settings: list[dict]) -> list[dict]:
    """Acceptance Batch 2 (post-U11) — ``prepared_container_settings`` has
    one entry per contiguous ``row_key`` run (see ``_entry_runs``); this
    repeats each run's settings once per member entry, in entry order, so
    every individual section can carry its own (necessarily identical
    within a run — already enforced by ``_container_settings_for_entries``)
    Container settings inside ``template_baseline_snapshot``."""
    broadcasted = []
    for run, settings in zip(_entry_runs(entries), prepared_container_settings):
        broadcasted.extend([settings] * len(run))
    return broadcasted


def _container_settings_from_snapshot_sections(section_entries: list[dict]) -> list[dict]:
    """Inverse of the broadcast above — used when rebuilding Containers
    from an already-normalized ``template_baseline_snapshot`` (no
    re-validation needed; this data was validated once, at the original
    ``apply_preset`` call that produced the snapshot)."""
    return [
        run[0]["container_settings"]
        for run in _entry_runs(section_entries, row_key=lambda e: e["row_key"])
    ]


def _clean_preset_container_settings(raw, *, preset_key: str, page_type: str) -> dict:
    if raw is None:
        return container_service.effective_container_settings(None)

    cleaned = container_service.effective_container_settings(raw)
    # Built-in preset data must fail loudly rather than relying on runtime
    # fail-safe normalization.
    for key, value in raw.items():
        comparable = value
        if key == "gap":
            try:
                comparable = int(value)
            except (TypeError, ValueError) as exc:
                raise InvalidPresetError(
                    f"Preset «{preset_key}» / {page_type}: فاصله‌ی Container نامعتبر است"
                ) from exc
        if cleaned.get(key) != comparable:
            raise InvalidPresetError(
                f"Preset «{preset_key}» / {page_type}: تنظیم Container «{key}» نامعتبر است"
            )
    return cleaned


def _container_settings_for_entries(entries, *, preset_key: str, page_type: str) -> list[dict]:
    prepared = []
    for run in _entry_runs(entries):
        explicit = [
            _clean_preset_container_settings(
                entry.container_settings,
                preset_key=preset_key,
                page_type=page_type,
            )
            for entry in run
            if entry.container_settings is not None
        ]
        if explicit:
            first = explicit[0]
            if any(item != first for item in explicit[1:]):
                raise InvalidPresetError(
                    f"Preset «{preset_key}» / {page_type}: اعضای یک ردیف تنظیمات Container ناسازگار دارند"
                )
            prepared.append(first)
        else:
            prepared.append(container_service.effective_container_settings(None))
    return prepared


def _template_slot_key(preset: LayoutPresetDefinition, page_type: str, index: int) -> str:
    """Acceptance Batch 2 (post-U11) — a stable identity for this section's
    *position within the Template's authored page composition*, not the
    section's own ``stable_id`` (which tracks "same logical section across
    versions", unrelated) and not its current ``order`` (which a merchant
    freely changes by reordering). Deterministic and store-independent: two
    Drafts that both applied the same Template version get the exact same
    slot keys, and a merchant reordering/inserting/deleting sections never
    changes this value for the sections that survive."""
    return f"{preset.key}:v{preset.version}:{page_type}:{index}"


def _visible_preset_entries(entries):
    return [entry for entry in entries if not section_registry.get_definition(entry.section_key).hidden_from_library]


def _build_sections_for_page(page, entries, *, preset: LayoutPresetDefinition, page_type: str) -> list[StorefrontSection]:
    rows = []
    for order, entry in enumerate(entries):
        definition = section_registry.get_definition(entry.section_key)
        if entry.settings is None:
            settings = definition.default_settings()
        else:
            settings = definition.validate_settings(entry.settings)
        rows.append(StorefrontSection(
            page=page, section_key=entry.section_key, order=order, settings=settings,
            row_key=entry.row_key, row_span=entry.row_span,
            template_slot_key=_template_slot_key(preset, page_type, order),
        ))
    return rows


@dataclasses.dataclass(frozen=True)
class _PreparedPresetApplication:
    """Phase 5, Task 1 — the pure, read-only result of validating and
    building everything ``apply_preset()`` needs before its *first* write.
    Extracted out of ``apply_preset()`` itself (behavior-preserving refactor
    — the write phase below is unchanged) so the real (writing) Apply path
    and the new read-only ``resolve_preset_candidate()`` share exactly one
    validation/preparation implementation and can never drift into two
    copies of it. Nothing in this dataclass, or in ``_prepare_preset_application``
    below, ever calls ``.save()`` or otherwise touches the database for
    writing purposes — every field is a plain in-memory value, and every
    ``StorefrontSection`` row inside ``pages_to_replace`` is unsaved
    (``pk=None``)."""

    cleaned_appearance: dict
    cleaned_header: dict | None
    cleaned_footer: dict | None
    pages_to_replace: dict
    snapshot_pages: dict


def _prepare_preset_application(
    draft: StorefrontLayoutVersion, preset: LayoutPresetDefinition,
    *, check_locked: bool = True,
) -> _PreparedPresetApplication:
    """اعتبارسنجی/آماده‌سازیِ appearance/header/footer/صفحات — کاملاً
    بدونِ نوشتن (نه ``draft.save()``، نه ساخت/حذفِ هیچ ردیفِ
    Section/Container). این دقیقاً همان «۱» و «۲»یِ قبلیِ ``apply_preset``
    است؛ استخراج‌شده تا Task 1 (پیش‌نمایشِ کاندیدِ بدونِ نوشتن) بتواند
    همینجا را دوباره استفاده کند، بدونِ کپی‌کردنِ منطقِ اعتبارسنجی."""
    # --- ۱) اعتبارسنجی/آماده‌سازیِ appearance/header/footer (بدونِ نوشتن) ---
    current_appearance = draft.effective_appearance_config()
    overlay = dict(preset.appearance)
    # Acceptance Batch 1 (post-U11) — correction of the original Phase 6
    # "palette is only ever a suggestion" rule: that rule was written for
    # applying a *legacy* Preset as a one-time content suggestion. A U7/U10
    # Ready Template is a full baseline (composition + appearance + default
    # palette + global variants + provenance) — explicitly applying one is
    # a deliberate merchant action that must replace the *entire* previous
    # baseline, including palette, exactly like it already replaces section
    # composition and header/footer variant below. Leaving a stale palette
    # active after an explicit Template switch produced a real, reported
    # bug (dense_marketplace/dark_digital rendering with whatever palette
    # the store happened to have before). The palette remains a completely
    # free merchant override *after* this point — this only fires at the
    # moment of an explicit apply/reset, never on its own.
    if preset.default_palette_slug is not None:
        overlay["palette_slug"] = preset.default_palette_slug
        # Part 2B (ibolak Home rebuild) — merchant-reported bug: the U7/U10
        # fix above already replaces a stale ``palette_slug``, but
        # ``color_overrides`` is a *separate* dict that takes precedence
        # over the palette's own colors at render time (see
        # ``appearance_registry.resolve_colors``); leaving it untouched let
        # a Store's bootstrap-mirrored ShopSettings colors (see
        # ``bootstrap_service.bootstrap_appearance_config`` —
        # migration-safety carryover, never a deliberate in-editor choice)
        # silently defeat every Ready Template's intended palette forever.
        # Only clear it when it is NOT a genuine merchant customization
        # (``color_overrides_customized`` is set exclusively by the
        # dashboard's own color-editing view — see ``views.py``); a real
        # merchant color choice made *after* bootstrap is respected here
        # exactly like the palette itself is afterward, per this
        # function's own established rule.
        # Per-property origin (``appearance_registry.override_origins``): the MERCHANT's overrides are kept, bootstrap carry-over and
        # the previous template's untouched values are dropped, and the new template's own declared overrides are installed (a
        # template may declare initial colour overrides; a merchant's value for the same key wins).
        kept = appearance_registry.merchant_overrides(current_appearance, draft.template_baseline_snapshot)
        for group in appearance_registry.OVERRIDE_GROUPS:
            overlay[group] = {**(preset.appearance.get(group) or {}), **kept[group]}
        overlay["color_overrides_customized"] = bool(kept["color_overrides"])
    overlay["layout_preset_key"] = preset.key
    try:
        cleaned_appearance = _validate_appearance_overlay(current_appearance, overlay)
    except layout_service.AppearanceConfigValidationError as exc:
        raise InvalidPresetError(f"Preset «{preset.key}» نامعتبر است: {exc}") from exc

    try:
        cleaned_header = _validate_header_overlay(draft.effective_header_config(), preset.header)
    except layout_service.HeaderConfigValidationError as exc:
        raise InvalidPresetError(f"Preset «{preset.key}» نامعتبر است: {exc}") from exc

    # Mobile navigation is a global storefront region stored inside the
    # existing footer-config JSON.  Ready Templates are full visual baselines:
    # switching away from a Template that opted into a mobile nav must not let
    # that nav leak into the next Ready Template merely because the older
    # recipe predates this region and therefore has no selector key.  Reset the
    # new region to its registered safe default before applying a Ready
    # Template footer overlay; an explicitly authored selector (dark_digital
    # v2 today, any future Template tomorrow) still wins through the overlay.
    # Non-Ready structural presets keep the historical overlay semantics and
    # therefore preserve a merchant's chosen mobile navigation.
    footer_base = draft.effective_footer_config()
    if preset.is_ready_template and preset.footer is not None:
        footer_base[global_region_registry.GLOBAL_MOBILE_NAV_REGION.variant_setting_key] = (
            global_region_registry.GLOBAL_MOBILE_NAV_REGION.default_variant
        )
    try:
        cleaned_footer = _validate_footer_overlay(footer_base, preset.footer)
    except layout_service.FooterConfigValidationError as exc:
        raise InvalidPresetError(f"Preset «{preset.key}» نامعتبر است: {exc}") from exc

    # --- ۲) آماده‌سازیِ ردیف‌هایِ هر صفحه (بدونِ نوشتن — فقط ساختِ آبجکت) ---
    pages_to_replace = {}
    snapshot_pages = {}
    for page_type, raw_entries in preset.pages.items():
        # Same gate `section_structure_service.add_section`/`duplicate_section`
        # enforce for merchant-facing adds — a preset recipe must not be able
        # to create an instance of a section the library itself hides (e.g.
        # `announcement_bar`, superseded by the header notification bar; two
        # such instances double-render the same strip). Filtered once, here,
        # so section-building and Container/row grouping (both keyed off this
        # same `entries` list) stay in sync.
        entries = _visible_preset_entries(raw_entries)
        page = draft.get_page(page_type)
        # Phase 1 correction (spec §37 — Lock): این صفحه به‌طورِ کامل
        # جایگزین می‌شود (زیر را نگاه کنید) — اگر یکی از sectionهایِ فعلی‌اش
        # قفل باشد، اعمالِ Preset باید کاملاً رد شود، نه اینکه بی‌صدا آن
        # section را هم مثلِ بقیه حذف کند.
        #
        # Architecture Convergence / Phase 1 — the preservation-first Ready
        # Template switch passes ``check_locked=False``: it never destroys a
        # locked section (it preserves it in place), so a locked section must
        # not block that transition. The destructive ``apply_preset`` /
        # reset paths keep the default ``check_locked=True`` guard unchanged.
        if check_locked and page.sections.filter(is_locked=True).exists():
            raise LockedSectionsPresentError(
                f"Preset «{preset.key}» قابلِ اعمال نیست — صفحه‌ی "
                f"«{page.get_page_type_display()}» بخشِ قفل‌شده دارد؛ ابتدا قفل آن را باز کنید"
            )
        rows = _build_sections_for_page(page, entries, preset=preset, page_type=page_type)
        prepared_container_settings = _container_settings_for_entries(
            entries, preset_key=preset.key, page_type=page_type
        )
        pages_to_replace[page] = (rows, prepared_container_settings)
        container_settings_per_section = _broadcast_container_settings_to_entries(
            entries, prepared_container_settings,
        )
        # Acceptance Batch 2 (post-U11) — the immutable per-page baseline
        # record: exactly what got written to each StorefrontSection below,
        # keyed by the stable slot identity above — this (not a re-read of
        # ``preset.pages`` from the live registry) is what a later granular
        # or whole-storefront reset restores from.
        snapshot_pages[page_type] = [
            {
                "slot_key": row.template_slot_key,
                "section_key": row.section_key,
                "settings": row.settings,
                "row_key": row.row_key,
                "row_span": row.row_span,
                "container_settings": container_settings,
                # Architecture Convergence / Phase 1 — the recipe row's ratified
                # cross-template semantic identity, recorded alongside the
                # positional slot_key so a later exact semantic comparison/reset
                # never has to re-resolve it from the live registry. Legacy
                # snapshots that predate this key remain valid (read defensively
                # with ``.get("semantic_slot_key")``).
                "semantic_slot_key": entry.semantic_slot_key,
            }
            for row, entry, container_settings in zip(
                rows, entries, container_settings_per_section
            )
        ]

    return _PreparedPresetApplication(
        cleaned_appearance=cleaned_appearance,
        cleaned_header=cleaned_header,
        cleaned_footer=cleaned_footer,
        pages_to_replace=pages_to_replace,
        snapshot_pages=snapshot_pages,
    )


def _write_template_dna_and_baseline(
    draft: StorefrontLayoutVersion,
    preset: LayoutPresetDefinition,
    prepared: _PreparedPresetApplication,
    *,
    record_baseline_snapshot: bool,
) -> None:
    """Write a Ready Template's Draft-level DNA (appearance/header/footer/
    provenance/typed manifest) and, optionally, its immutable baseline snapshot
    — everything ``apply_preset`` writes EXCEPT the page composition itself.

    Extracted so the destructive ``apply_preset`` and the preservation-first
    ``switch_ready_template_preserving`` share exactly ONE DNA/baseline write
    path (the master rule: one canonical Ready Template transition authority,
    never two competing DNA writers). Callers own the ``@transaction.atomic``
    boundary and decide what happens to composition afterward.
    """
    cleaned_appearance = prepared.cleaned_appearance
    cleaned_header = prepared.cleaned_header
    cleaned_footer = prepared.cleaned_footer

    draft.appearance_config = cleaned_appearance
    # U7 — records exactly which Ready Template baseline (key + version) this
    # Draft was just built from, so a later reset can restore that recorded
    # version specifically.
    draft.template_provenance = build_template_provenance(
        template_key=preset.key, template_version=preset.version,
    )
    update_fields = ["appearance_config", "template_provenance"]
    if cleaned_header is not None:
        draft.header_config = cleaned_header
        update_fields.append("header_config")
    if cleaned_footer is not None:
        draft.footer_config = cleaned_footer
        update_fields.append("footer_config")
    draft.save(update_fields=update_fields)

    # Non-Ready structural preset: mirror its explicit header/footer variant
    # overlay into the typed manifest through the canonical authority. Ready
    # Templates are exempt — their COMPLETE declared manifest is applied
    # authoritatively below (see the original apply_preset commentary).
    if not preset.store_appearance:
        if preset.header is not None and "header_variant" in preset.header:
            appearance_authority_service.apply_header_variant(
                version=draft, header_variant=cleaned_header["header_variant"],
            )
        footer_variant = None
        mobile_nav_variant = None
        if preset.footer is not None:
            if "footer_variant" in preset.footer:
                footer_variant = cleaned_footer["footer_variant"]
            if "mobile_nav_variant" in preset.footer:
                mobile_nav_variant = cleaned_footer["mobile_nav_variant"]
        if footer_variant is not None or mobile_nav_variant is not None:
            appearance_authority_service.apply_footer_variant(
                version=draft,
                footer_variant=footer_variant,
                mobile_nav_variant=mobile_nav_variant,
            )

    # Ready Template: persist the COMPLETE declared typed Store Appearance
    # manifest through the canonical authority service (inside the caller's
    # transaction), AFTER the ordinary writes so its compatibility mirrors are
    # the authoritative final selector state.
    if preset.store_appearance:
        appearance_authority_service.apply_store_appearance_manifest(
            version=draft, manifest=preset.store_appearance
        )

    if record_baseline_snapshot:
        draft.template_baseline_snapshot = {
            "template_key": preset.key,
            "template_version": preset.version,
            "default_palette_slug": preset.default_palette_slug,
            "appearance": dict(draft.appearance_config or {}),
            "header_config": dict(draft.header_config) if cleaned_header is not None else None,
            "footer_config": dict(draft.footer_config) if cleaned_footer is not None else None,
            "pages": prepared.snapshot_pages,
        }
        draft.save(update_fields=["template_baseline_snapshot"])


@transaction.atomic
def apply_preset(
    draft: StorefrontLayoutVersion, preset: LayoutPresetDefinition, *, _record_baseline_snapshot: bool = True,
) -> None:
    """Preset را روی ``draft`` اعمال می‌کند — Draft-only (فراخوان مسئولِ
    عبورِ یک نسخه‌یِ واقعاً Draft است، دقیقاً همان قراردادِ
    ``apply_family_default_sections``؛ این تابع خودش هرگز
    ``layout.published_version`` را resolve/لمس نمی‌کند).

    ترتیبِ عملیات عمداً «همه‌چیز را اول اعتبارسنجی کن، بعد بنویس» است —
    اگر هرکدام از appearance/header/footer/هر صفحه نامعتبر باشد، هیچ
    نوشتنی (نه روی Section، نه روی خودِ نسخه) اتفاق نمی‌افتد؛ این را اکنون
    ``_prepare_preset_application`` (بالا) تضمین می‌کند. علاوه‌براین خودِ
    تابع در یک تراکنشِ دیتابیسی (``@transaction.atomic``) پیچیده شده تا
    حتی یک خطایِ غیرمنتظره‌یِ سطحِ دیتابیس هم Draft را نیمه‌اعمال‌شده
    رها نکند.

    ``_record_baseline_snapshot`` (فقط داخلی — هرگز از بیرونِ این ماژول
    صدا زده نشود): پستِ‌دمو hardening pass، Issue 4. تنها فراخوانِ
    مشروعِ ``False`` مسیرِ سازگاریِ عقب‌رویِ ``reset_storefront_to_baseline``
    است — جایی که محتوایِ Registryِ *فعلی* صرفاً برایِ یک بازنشانیِ
    best-effort روی Draftی بدونِ عکسِ baselineِ واقعی خوانده می‌شود، نه
    به‌عنوانِ اعمالِ صریحِ یک Template. چون تطابقِ شماره‌یِ نسخه هرگز اثباتِ
    قطعیِ «محتوایِ فعلیِ Registry دقیقاً همان چیزی است که آن‌زمان روی این
    Draft اعمال شد» نیست (نگاه کنید به توضیحِ خودِ آن مسیر)، نوشتنِ آن
    به‌عنوانِ یک عکسِ «دقیق» در ``template_baseline_snapshot`` یک تاریخِ
    ساختگی می‌سازد که granular reset (که به یک عکسِ واقعاً دقیق نیاز دارد)
    را برایِ چنین Draftی به‌اشتباه فعال می‌کند. با ``False``، این تابع
    هم‌چنان appearance/header/footer/صفحات را می‌نویسد (خودِ رفتارِ
    بازنشانی)، اما ``template_baseline_snapshot`` را دست‌نخورده
    (خالی/غایب) رها می‌کند."""
    prepared = _prepare_preset_application(draft, preset)
    pages_to_replace = prepared.pages_to_replace

    # --- ۳) نوشتن — فقط پس از موفقیتِ کاملِ بخشِ اعتبارسنجی ---
    # Draft-level DNA + baseline snapshot go through the ONE canonical writer
    # shared with the preservation-first switch (see
    # ``_write_template_dna_and_baseline``); this function then owns the
    # destructive per-page composition replacement below.
    _write_template_dna_and_baseline(
        draft, preset, prepared, record_baseline_snapshot=_record_baseline_snapshot,
    )

    for page, (rows, prepared_container_settings) in pages_to_replace.items():
        # Container/Cell is the new layout layer.  Deleting the page sections
        # leaves old Cells empty via SET_NULL, so replace those Containers too
        # and mirror the Preset's legacy row metadata into fresh placements.
        page.containers.all().delete()
        page.sections.all().delete()
        StorefrontSection.objects.bulk_create(rows)
        container_service.rebuild_page_from_legacy_rows(page)

        containers = list(page.containers.order_by("order", "id"))
        if len(containers) != len(prepared_container_settings):
            raise InvalidPresetError(
                f"Preset «{preset.key}»: تعداد Containerهای ساخته‌شده با داده‌ی Preset هم‌خوان نیست"
            )
        for container, container_settings in zip(containers, prepared_container_settings):
            container.settings = container_settings
        if containers:
            StorefrontContainer.objects.bulk_update(containers, ["settings"])


# ==================================================================
# Architecture Convergence / Phase 1 — PRESERVATION-FIRST READY TEMPLATE SWITCH.
#
# The ONE canonical merchant-facing Ready Template transition algorithm. Unlike
# ``apply_preset`` (destructive per-page rebuild, used for the initial apply, for
# non-Ready structural presets, and for resets) this operates IN PLACE on the
# active Draft (same pk), preserves merchant work wherever semantically valid,
# and converges every merchant-facing Ready Template change (R4 switch_template,
# R4 appearance.template.apply, dashboard apply) onto a single authority. It
# never records history/revision itself — the caller owns the canonical R4
# mutation boundary (lock / before-snapshot / ``record_change`` / single revision
# increment), so exactly one history entry and one revision increment result.
# ==================================================================


def _resolve_section_semantic_role(section: StorefrontSection) -> str | None:
    """Resolve a live section's cross-template semantic role from its positional
    ``template_slot_key`` (``<key>:v<version>:<page_type>:<index>``), reading the
    role from that EXACT registered historical recipe version.

    Returns ``None`` for a merchant-created section (empty ``template_slot_key``)
    or when the exact historical identity cannot be resolved — never a
    latest-version or heuristic fallback. ``None`` means "no cross-template
    match", i.e. fail safe / preserve, never guess.
    """
    slot = section.template_slot_key or ""
    if not slot:
        return None
    try:
        template_key, vpart, page_type, index_str = slot.split(":")
        version = vpart[1:] if vpart.startswith("v") else vpart
        index = int(index_str)
    except (ValueError, AttributeError):
        return None
    preset = layout_preset_registry.get_layout_preset_version(template_key, version)
    if preset is None:
        return None
    entries = preset.pages.get(page_type, ())
    if index < 0 or index >= len(entries):
        return None
    return getattr(entries[index], "semantic_slot_key", None)


def _section_has_scoped_media(section: StorefrontSection) -> bool:
    """True if this section owns any section-scoped merchant media (Hero slides,
    promotional banners, story-rail items). Presence of merchant media makes a
    page preservation-required (never safe to treat as pristine)."""
    from . import live_hero_service

    if live_hero_service.section_has_live_hero_content(section):
        return True
    for related_name in ("hero_slides", "banners", "story_items"):
        manager = getattr(section, related_name, None)
        if manager is not None and manager.exists():
            return True
    return False


def _page_is_pristine(page, source_baseline: dict) -> bool:
    """Conservative page-pristine classifier (Architecture Convergence / Phase 1,
    section H). A page is pristine — safe to replace with the target Template's
    canonical composition — ONLY when that can be proven from the recorded source
    baseline snapshot. Binding rule: ANY Section OR Container/Cell placement
    modification ⇒ preservation-required. UNCERTAIN = PRESERVE, never DELETE.

    Verifies, against the recorded baseline:

    * every live section still equals its recorded baseline entry exactly
      (section_key/settings/row_key/row_span/slot_key), is active, is unlocked,
      and carries no section-scoped merchant media;
    * the FULL canonical Container/Cell/block placement graph — reconstructed
      from the baseline entries with the SAME contiguous-``row_key``-run grouping
      ``rebuild_page_from_legacy_rows`` itself uses (via ``_entry_runs``), so
      there is NO second layout authority — matches the live graph in every
      particular: Container count and order, per-Container layout_key, settings
      and lock, Cell count, and for each Cell its order, span, single canonical
      block membership and the EXACT section (by stable pk) occupying it. Any
      moved/added/removed/reordered block, empty or multi-block Cell, changed
      span/order, or lock ⇒ preservation-required.
    """
    pages = (source_baseline or {}).get("pages") or {}
    entries = pages.get(page.page_type)
    if not entries:
        return False

    live_sections = list(page.sections.order_by("order", "id"))
    if len(live_sections) != len(entries):
        return False
    for section, entry in zip(live_sections, entries):
        if section.section_key != entry.get("section_key"):
            return False
        if section.settings != entry.get("settings"):
            return False
        if (section.row_key or "") != (entry.get("row_key") or ""):
            return False
        if section.row_span != entry.get("row_span"):
            return False
        if (section.template_slot_key or "") != (entry.get("slot_key") or ""):
            return False
        if not section.is_active or section.is_locked:
            return False
        if _section_has_scoped_media(section):
            return False

    # Reconstruct the expected canonical placement graph from the (now proven
    # position-matched) live sections, grouped exactly like the container rebuild
    # groups baseline entries. ``run_container_settings`` is the per-run baseline
    # Container settings recorded in the snapshot.
    live_by_position = live_sections  # position i already proven == baseline entry i
    runs: list[list] = []
    idx = 0
    while idx < len(live_by_position):
        section = live_by_position[idx]
        key = section.row_key or ""
        if not key:
            runs.append([section])
            idx += 1
            continue
        run = [section]
        idx += 1
        while idx < len(live_by_position) and (live_by_position[idx].row_key or "") == key:
            run.append(live_by_position[idx])
            idx += 1
        runs.append(run)
    run_container_settings = _container_settings_from_snapshot_sections(entries)

    live_containers = list(page.containers.order_by("order", "id"))
    if len(live_containers) != len(runs) or len(runs) != len(run_container_settings):
        return False
    for container, run, container_settings in zip(live_containers, runs, run_container_settings):
        if container.is_locked:
            return False
        expected_spans = [(s.row_span if s.row_key else 12) for s in run]
        if container.layout_key != container_service.layout_key_for_spans(expected_spans):
            return False
        if (container.settings or {}) != (container_settings or {}):
            return False
        cells = list(container.cells.order_by("order", "id"))
        if len(cells) != len(run):
            return False
        for cell_index, (cell, section, span) in enumerate(zip(cells, run, expected_spans)):
            if cell.order != cell_index:
                return False
            if cell.span != span:
                return False
            # StorefrontCell.settings is editable, persisted layout state (also
            # captured by the canonical Undo/Redo snapshot). The canonical
            # ``rebuild_page_from_legacy_rows`` builder creates every Cell with
            # the empty-dict default, so ANY non-empty Cell settings is a merchant
            # Cell modification ⇒ preservation-required.
            if (cell.settings or {}) != {}:
                return False
            # Placement-pointer consistency: if the new multi-block FK holds any
            # blocks for this Cell, a legacy single-block OneToOne pointer that
            # names a DIFFERENT section is a contradictory/ambiguous graph — fail
            # safe (preserve), never treat an ambiguous placement as pristine.
            new_fk_pks = {block.pk for block in cell.blocks.all()}
            if new_fk_pks and cell.section_id is not None and cell.section_id not in new_fk_pks:
                return False
            blocks = container_service.get_cell_blocks(cell)
            if len(blocks) != 1:
                return False
            if blocks[0].pk != section.pk:
                return False
            if blocks[0].cell_order not in (0, None):
                # A single canonical block occupies index 0 of its Cell; any
                # other cell_order signals a merchant multi-block reordering that
                # left exactly one block here — still a placement modification.
                return False
    return True


def _pristine_replace_page(page, rows, prepared_container_settings, snapshot_entries, role_to_stable_id) -> None:
    """Replace a proven-pristine page with the target Template's canonical
    composition — on the SAME active Draft (no Draft replacement). Mirrors
    ``apply_preset``'s own per-page write, with one addition: for a target slot
    whose semantic role matches a role already present on the pristine page, the
    existing section's ``stable_id`` is reused so its stable logical identity
    survives the transition (a pristine page carries no merchant media/state to
    lose, but stable identity is preserved so mapped slots remain the same
    logical section)."""
    for row, entry in zip(rows, snapshot_entries):
        role = entry.get("semantic_slot_key")
        if role and role in role_to_stable_id:
            row.stable_id = role_to_stable_id[role]
        row.pk = None

    page.containers.all().delete()
    page.sections.all().delete()
    StorefrontSection.objects.bulk_create(rows)
    container_service.rebuild_page_from_legacy_rows(page)

    containers = list(page.containers.order_by("order", "id"))
    if len(containers) != len(prepared_container_settings):
        raise InvalidPresetError(
            "تعداد Containerهای ساخته‌شده با داده‌ی Ready Template هم‌خوان نیست"
        )
    for container, container_settings in zip(containers, prepared_container_settings):
        container.settings = container_settings
    if containers:
        StorefrontContainer.objects.bulk_update(containers, ["settings"])


def _introduce_target_slot(page, entry: dict) -> None:
    """Introduce a target Template slot that a preservation-required page does
    not already represent, using the existing canonical Container/Cell placement
    primitives (a new standalone full-width placement) — never a parallel
    placement model. Fails SAFE (introduces nothing) rather than violating a real
    constraint (``max_instances``, section-not-allowed, hidden) — a switch must
    never delete or displace merchant content to make the target recipe fit."""
    section_key = entry["section_key"]
    try:
        definition = section_registry.get_definition(section_key)
    except Exception:  # noqa: BLE001 — unknown key -> fail safe / preserve
        return
    if definition.hidden_from_library:
        return
    if not section_registry.is_section_allowed_on_page(section_key, page.page_type):
        return
    if definition.max_instances is not None:
        existing_count = page.sections.filter(section_key=section_key).count()
        if existing_count >= definition.max_instances:
            # Fail safe / preserve: never delete existing merchant content to
            # satisfy the target recipe.
            return

    last_order = page.sections.order_by("-order", "-id").values_list("order", flat=True).first()
    next_order = (last_order + 1) if last_order is not None else 0
    # The approved safe fallback is a NEW standalone full-width placement. The
    # introduced section is therefore given standalone legacy-row metadata
    # (``row_key=""`` / ``row_span=12``) that is CONSISTENT with the single-cell
    # full-width Container/Cell it is placed into below — never the target
    # recipe's own ``row_key``/``row_span`` (which describe that recipe's
    # multi-section composite row and would make the legacy row metadata claim
    # this section belongs to a row while the canonical Container/Cell graph says
    # standalone). Implementing the target recipe's COMPLETE canonical row
    # placement is out of scope for a safe single-slot introduction; the two
    # representations must never disagree.
    new_section = StorefrontSection.objects.create(
        page=page,
        section_key=section_key,
        order=next_order,
        settings=entry["settings"],
        row_key="",
        row_span=12,
        template_slot_key=entry["slot_key"],
    )
    # Canonical standalone placement (the RED tests require a real Container/Cell
    # placement, resolvable via section_structure_service.find_placement_cell).
    container = container_service.create_empty_container(page, "single")
    cell = container.cells.order_by("order", "id").first()
    container_service.place_section(cell, new_section)


def _preservation_merge_page(page, snapshot_entries: list[dict]) -> None:
    """Merge the target Template onto a preservation-required page WITHOUT
    destroying merchant work. For each target slot: if an existing section shares
    the same explicit semantic role, that section is preserved and its concrete
    ``template_slot_key`` is retagged to the target's positional slot (metadata
    convergence only — never a content overwrite); otherwise the missing target
    slot is introduced safely. Existing unmatched sections (merchant-created or
    legacy/source-only) are left completely untouched — preserved with their own
    logical identity, never deleted and never retagged to the target."""
    existing_sections = list(page.sections.order_by("order", "id"))
    role_to_section: dict[str, StorefrontSection] = {}
    for section in existing_sections:
        role = _resolve_section_semantic_role(section)
        if role and role not in role_to_section:
            role_to_section[role] = section

    for entry in snapshot_entries:
        role = entry.get("semantic_slot_key")
        slot_key = entry["slot_key"]
        matched = role_to_section.get(role) if role else None
        if matched is not None:
            # Explicit semantic match -> retag the concrete positional ownership
            # only. Preserve every merchant-visible/stable-identity property.
            if (matched.template_slot_key or "") != slot_key:
                matched.template_slot_key = slot_key
                matched.save(update_fields=["template_slot_key", "updated_at"])
        else:
            _introduce_target_slot(page, entry)


@transaction.atomic
def switch_ready_template_preserving(
    draft: StorefrontLayoutVersion, preset: LayoutPresetDefinition,
) -> None:
    """Canonical preservation-first Ready Template switch, in place on ``draft``
    (SAME active Draft pk). Applies the target Template's DNA + honest target
    baseline snapshot through the shared writer, then transitions each page's
    composition: a proven-pristine page is replaced with the target's canonical
    composition; a preservation-required page keeps all merchant work, mapping
    shared semantic slots and introducing missing target slots safely.

    Draft-only and transactional (validation before any write). Never creates a
    new Draft, never records edit history itself — the caller (the canonical R4
    mutation boundary) owns lock / base-revision / one history entry / one
    revision increment. Only valid for Ready Templates.

    TRUE NO-OP: when the Draft already exactly matches this preset (same key +
    version, coherent same baseline/provenance, same canonical DNA/manifest, and
    every covered page proven fully pristine — no merchant modification), this
    returns immediately WITHOUT any write. No Section/Container/Cell row is
    deleted or recreated, so all database and stable identities are preserved;
    the caller's ``record_change`` then sees an identical before/after snapshot
    and advances neither ``edit_revision`` nor history. Any merchant change or
    uncertainty fails ``_draft_already_matches_preset`` and the full
    preservation-first transition below runs instead.
    """
    if not preset.is_ready_template:
        raise InvalidPresetError(
            f"«{preset.label_fa}» یک Ready Template نیست — تعویضِ محتوا-محفوظ فقط "
            "برایِ Ready Templateها معنادار است"
        )

    if _draft_already_matches_preset(draft, preset):
        return

    prepared = _prepare_preset_application(draft, preset, check_locked=False)

    # Classify every page and capture role->stable_id for pristine reuse BEFORE
    # any write (``_write_template_dna_and_baseline`` overwrites the source
    # baseline snapshot we classify against).
    source_baseline = draft.template_baseline_snapshot or {}
    page_transitions: list[tuple[object, list, list, list[dict], bool, dict]] = []
    for page, (rows, prepared_container_settings) in prepared.pages_to_replace.items():
        page_type = page.page_type
        snapshot_entries = prepared.snapshot_pages[page_type]
        pristine = _page_is_pristine(page, source_baseline)
        role_to_stable_id: dict[str, object] = {}
        if pristine:
            for section in page.sections.order_by("order", "id"):
                role = _resolve_section_semantic_role(section)
                if role and role not in role_to_stable_id:
                    role_to_stable_id[role] = section.stable_id
        page_transitions.append(
            (page, rows, prepared_container_settings, snapshot_entries, pristine, role_to_stable_id)
        )

    # Draft-level DNA + the honest TARGET baseline snapshot (the target's
    # canonical recipe — never the merged live state; preserved unmatched
    # merchant content is deliberately NOT recorded as a target-owned slot).
    _write_template_dna_and_baseline(draft, preset, prepared, record_baseline_snapshot=True)

    for page, rows, prepared_container_settings, snapshot_entries, pristine, role_to_stable_id in page_transitions:
        if pristine:
            _pristine_replace_page(
                page, rows, prepared_container_settings, snapshot_entries, role_to_stable_id,
            )
        else:
            _preservation_merge_page(page, snapshot_entries)


def _draft_is_untouched_baseline(draft: StorefrontLayoutVersion) -> bool:
    """True only when the Draft provably still IS its recorded Ready Template
    baseline: appearance/header/footer equal the snapshot and every covered page
    passes the full canonical-graph proof. Anything else (no baseline, merchant
    edit, uncertainty) is ``False`` — i.e. "replacing this would discard merchant
    work". Shares ``_page_is_pristine`` with the switch classifier (one proof)."""
    snapshot = draft.template_baseline_snapshot
    if not snapshot or not snapshot.get("pages"):
        return False
    if draft.appearance_config != snapshot.get("appearance"):
        return False
    if snapshot.get("header_config") is not None and draft.header_config != snapshot["header_config"]:
        return False
    if snapshot.get("footer_config") is not None and draft.footer_config != snapshot["footer_config"]:
        return False
    return all(
        _page_is_pristine(draft.get_page(page_type), snapshot) for page_type in snapshot["pages"]
    )


def describe_exact_replacement(
    draft: StorefrontLayoutVersion, preset: LayoutPresetDefinition,
) -> dict:
    """READ-ONLY dry run of ``replace_with_ready_template_exact``: nothing is
    written, no Section/Container row is touched. Returns what an explicit
    selection of ``preset`` would do to ``draft`` so the UI can show a precise
    confirmation and tests/ops can diagnose a Store before any mutation.

    ``needs_confirmation`` is True when the replacement would discard design work
    the merchant could have made (anything not provably the untouched baseline of
    the current template). ``locked_sections`` lists the locked sections on the
    pages that would be replaced — they require an explicit, separate
    authorisation (``allow_locked``)."""
    prepared = _prepare_preset_application(draft, preset, check_locked=False)
    pages = {}
    locked = []
    for page, (rows, _settings) in prepared.pages_to_replace.items():
        existing = list(page.sections.order_by("order", "id"))
        pages[page.page_type] = {
            "current_sections": len(existing),
            "target_sections": len(rows),
        }
        locked.extend(
            {"id": section.pk, "page": page.page_type, "section_key": section.section_key}
            for section in existing if section.is_locked
        )
    already = _draft_already_matches_preset(draft, preset)
    has_content = layout_service._draft_has_any_content(draft)
    return {
        "template_key": preset.key,
        "template_version": preset.version,
        "already_applied": already,
        "pages": pages,
        "locked_sections": locked,
        "needs_confirmation": bool(
            not already and has_content and not _draft_is_untouched_baseline(draft)
        ),
    }


@transaction.atomic
def replace_with_ready_template_exact(
    draft: StorefrontLayoutVersion,
    preset: LayoutPresetDefinition,
    *,
    confirmed: bool = False,
    allow_locked: bool = False,
) -> bool:
    """The Ready Template transition used by EXPLICIT merchant selection: the
    selected template's complete canonical recipe becomes the composition of
    every page it covers — exactly its sections, in its Container/Cell shape,
    with nothing carried over from the previous template and nothing skipped
    because of ``max_instances``, historical slot identity or missing business
    data (the recipe is written as authored; data only decides what a section
    DISPLAYS). Business data is never read or written here.

    Same active Draft (SAME pk), draft-only, atomic, one DNA/baseline write path
    (shared with the preserving switch). The caller owns lock / base-revision /
    history / PRE-REPLACEMENT CHECKPOINT (see ``r4_mutation_service``); this
    function enforces the two safety gates that must never be client-only:

    * ``ReplaceConfirmationRequiredError`` unless ``confirmed`` when the
      replacement would discard merchant-made design work;
    * ``LockedSectionsPresentError`` unless ``allow_locked`` when a covered page
      holds a locked section — a lock is never silently bypassed.

    Idempotent: re-applying the template the Draft provably already is returns
    ``False`` without a single write (identities, revision and history untouched).
    Returns ``True`` when the composition was replaced.

    Stable logical identity: a target slot whose cross-template semantic role
    matches a section already on the page reuses that section's ``stable_id``
    (same logical section in the new recipe) — the old row itself is replaced, so
    no obsolete slot ever survives. Section-scoped media of the replaced rows is
    preserved by the caller's pre-replacement checkpoint (``layout_service``
    clones it) and is never reassigned to a different section."""
    if not preset.is_ready_template:
        raise InvalidPresetError(
            f"«{preset.label_fa}» یک Ready Template نیست — جایگزینیِ دقیقِ قالب فقط "
            "برایِ Ready Templateها معنادار است"
        )
    if _draft_already_matches_preset(draft, preset):
        return False

    summary = describe_exact_replacement(draft, preset)
    if summary["locked_sections"] and not allow_locked:
        raise LockedSectionsPresentError(
            "قالب را نمی‌توان جایگزین کرد: بخش‌های قفل‌شده در صفحات زیر وجود دارد — "
            "قفل آن‌ها را باز کنید یا جایگزینی را صریحاً (با نسخه‌ی پشتیبانِ قابل‌بازگشت) تأیید کنید",
            locked_sections=summary["locked_sections"],
        )
    if summary["needs_confirmation"] and not confirmed:
        raise ReplaceConfirmationRequiredError(
            "این قالب چیدمانِ فعلیِ شما را با ساختارِ کاملِ خودش جایگزین می‌کند؛ "
            "نسخه‌ی قبلی برای بازگشت نگه داشته می‌شود. برای ادامه تأیید صریح لازم است",
            summary=summary,
        )

    prepared = _prepare_preset_application(draft, preset, check_locked=False)
    # Capture role -> stable_id BEFORE any write (the writes below delete rows).
    page_inputs = []
    for page, (rows, container_settings) in prepared.pages_to_replace.items():
        role_to_stable_id: dict[str, object] = {}
        for section in page.sections.order_by("order", "id"):
            role = _resolve_section_semantic_role(section)
            if role and role not in role_to_stable_id:
                role_to_stable_id[role] = section.stable_id
        page_inputs.append(
            (page, rows, container_settings, prepared.snapshot_pages[page.page_type], role_to_stable_id)
        )

    _write_template_dna_and_baseline(draft, preset, prepared, record_baseline_snapshot=True)
    for page, rows, container_settings, snapshot_entries, role_to_stable_id in page_inputs:
        _pristine_replace_page(page, rows, container_settings, snapshot_entries, role_to_stable_id)
    return True


def apply_preset_by_key(draft: StorefrontLayoutVersion, key: str) -> LayoutPresetDefinition:
    """میان‌بُرِ راحت برایِ لایه‌ی ویو — کلیدِ ناشناخته را قبل از هر تغییری
    fail-closed رد می‌کند."""
    preset = layout_preset_registry.get_layout_preset(key)
    if preset is None:
        raise UnknownPresetError(f"پیش‌تنظیمِ «{key}» یافت نشد")
    apply_preset(draft, preset)
    return preset


@dataclasses.dataclass(frozen=True)
class ResolvedPresetCandidatePage:
    """One page's worth of candidate section composition. ``sections`` are
    unsaved (``pk=None``) ``StorefrontSection`` instances, in the same order
    ``apply_preset()`` would build them in. ``container_settings`` is the
    same per-contiguous-row-run settings list ``apply_preset()`` would
    ``bulk_update`` onto the real ``StorefrontContainer`` rows after
    ``container_service.rebuild_page_from_legacy_rows`` — exposed here
    unmodified from ``_prepare_preset_application`` (Task-1 corrective,
    independent review item 11: this was computed already and silently
    discarded; exposing it is additive, not a new design)."""

    sections: list
    container_settings: list


@dataclasses.dataclass(frozen=True)
class ResolvedPresetCandidate:
    """Phase 5, Task 1 — a transient, read-only preview of exactly what
    ``apply_preset(draft, preset)`` WOULD write, without writing it. Built
    from ``_prepare_preset_application`` (the same pure validation/
    preparation ``apply_preset`` itself runs before its first write), so
    candidate preview and real Apply can never validate/prepare a Ready
    Template differently.

    Never persisted anywhere: ``pages`` maps page_type to a
    ``ResolvedPresetCandidatePage`` holding unsaved (``pk=None``)
    ``StorefrontSection`` instances — exactly the same "unsaved in-memory
    Section" shape the shared render pipeline accepts.
    This is not a new in-memory-render pattern; it is the existing one,
    reused, via the new ``render_service.build_candidate_render_items``
    wrapper.

    ``store_appearance`` (Task 1 corrective) — the typed hero/product_view/
    card/badge/mega_menu/motion/header/footer/bottom_nav/layout manifest a
    real Apply would make authoritative, resolved through the exact same
    pure ``resolve_store_appearance_manifest_state`` the persisted-version
    path (``resolve_store_appearance_render_state``) uses — one resolver, two
    callers, never two implementations. ``None`` only for a (non-Ready)
    preset that declares no ``store_appearance`` at all, mirroring
    ``apply_preset``'s own ``if preset.store_appearance:`` guard."""

    preset_key: str
    preset_version: str
    appearance_config: dict
    header_config: dict | None
    footer_config: dict | None
    pages: dict
    store_appearance: ResolvedStoreAppearance | None


def resolve_preset_candidate(
    draft: StorefrontLayoutVersion, preset: LayoutPresetDefinition,
) -> ResolvedPresetCandidate:
    """Read-only counterpart to ``apply_preset()`` — resolves what applying
    ``preset`` to ``draft`` would render, WITHOUT writing to ``draft``: no
    ``draft.save()``, no ``StorefrontSection``/``StorefrontContainer`` row
    created/deleted/updated, no ``StorefrontEditHistoryEntry``, no Store
    Appearance manifest write, no baseline snapshot, no new
    ``StorefrontLayoutVersion``. Raises the exact same ``InvalidPresetError``/
    ``LockedSectionsPresentError`` ``apply_preset`` would raise for an
    invalid combination, since both call ``_prepare_preset_application``; a
    ``preset.store_appearance`` that fails the canonical typed validator
    raises ``InvalidStoreAppearanceContract`` — the exact same exception the
    real (persisting) path raises for the same bad input, via the same
    ``validate_store_appearance_manifest`` function — before anything is
    written, since this whole function never writes."""
    # A candidate preview writes nothing, so a locked section on the CURRENT
    # Draft can never be put at risk by it — the lock guard belongs to the
    # destructive write paths only (owner contract: a read-only preview must not
    # fail merely because the Store contains locked sections).
    prepared = _prepare_preset_application(draft, preset, check_locked=False)

    resolved_store_appearance = None
    if preset.store_appearance:
        validated = validate_store_appearance_manifest(
            preset.store_appearance, require_complete=True,
        )
        resolved_store_appearance = resolve_store_appearance_manifest_state(
            validated.manifest, version_id=draft.pk,
        )

    return ResolvedPresetCandidate(
        preset_key=preset.key,
        preset_version=preset.version,
        appearance_config=prepared.cleaned_appearance,
        header_config=prepared.cleaned_header,
        footer_config=prepared.cleaned_footer,
        pages={
            page.page_type: ResolvedPresetCandidatePage(
                sections=rows, container_settings=container_settings,
            )
            for page, (rows, container_settings) in prepared.pages_to_replace.items()
        },
        store_appearance=resolved_store_appearance,
    )


def resolve_preset_candidate_by_key(
    draft: StorefrontLayoutVersion, key: str,
) -> ResolvedPresetCandidate:
    """میان‌بُرِ خوانش‌محورِ ``apply_preset_by_key`` — کلیدِ ناشناخته را
    قبل از هر آماده‌سازی‌ای fail-closed رد می‌کند؛ هرگز چیزی نمی‌نویسد."""
    preset = layout_preset_registry.get_layout_preset(key)
    if preset is None:
        raise UnknownPresetError(f"پیش‌تنظیمِ «{key}» یافت نشد")
    return resolve_preset_candidate(draft, preset)


class NoTemplateBaselineError(InvalidPresetError):
    """U7 — این Draft هرگز یک Ready Template اعمال‌شده ندارد (هیچ
    ``template_provenance``ای ثبت نشده) — بازنشانی به baseline بی‌معناست
    و هرگز نباید بی‌صدا یک Presetِ دلخواه را حدس بزند."""


class TemplateBaselineVersionChangedError(InvalidPresetError):
    """U7 — کلیدِ Ready Template ثبت‌شده هنوز در Registry هست، اما نسخه‌یِ
    فعلیِ آن (``LayoutPresetDefinition.version``) با نسخه‌یِ ثبت‌شده روی
    این Draft یکی نیست. بازنشانی هرگز بی‌صدا نسخه‌یِ *فعلی* را جایگزینِ
    نسخه‌ای که مرچنت واقعاً روی آن بود نمی‌کند — طبقِ الزامِ صریحِ کارِ U7
    («Reset must restore the selected template VERSION baseline»)."""


def reset_storefront_to_baseline(draft: StorefrontLayoutVersion) -> LayoutPresetDefinition | None:
    """U7 — کلِ فروشگاه (Draft) را به baselineِ همان Ready Template/نسخه‌ای
    که آخرین‌بار رویش اعمال شده بازمی‌گرداند (``draft.template_provenance``).

    Acceptance Batch 2 (post-U11) — Issue 2: منبعِ حقیقتِ محتوا اکنون
    ``draft.template_baseline_snapshot`` است (نه دوباره‌خوانیِ Presetِ
    *فعلی* از Registry) — دقیقاً همان الزامِ صریحِ کار: تغییرِ بعدیِ تعریفِ
    پایتونیِ یک Preset (حتی بدونِ افزایشِ نسخه) دیگر نمی‌تواند نتیجه‌ی
    بازنشانیِ یک Draftِ از‌قبل‌اعمال‌شده را عوض کند. ``layout_preset_registry``
    فقط برایِ *metadata* (مقدارِ برگشتی — نامِ Persianِ Template برایِ پیام
    به کاربر) صدا زده می‌شود، هرگز برایِ خودِ محتوا.

    مسیرِ سازگاریِ عقب‌رو (Draftهایِ ساخته‌شده پیش از این Batch — فقط
    ``template_provenance`` دارند، بدونِ ``template_baseline_snapshot``):
    دوباره‌خوانیِ Preset از Registryِ زنده با چکِ نسخه
    (``TemplateBaselineVersionChangedError`` اگر عوض شده باشد) — همان
    رفتارِ *قبل از این Batch*.

    پستِ‌دمو hardening pass (Issue 4) — تصحیحِ صریح: تطابقِ شماره‌یِ نسخه
    فقط یک سیاستِ سازگاریِ قابل‌قبول است، نه اثباتِ این‌که محتوایِ *فعلیِ*
    Registry دقیقاً همان چیزی است که آن‌زمان رویِ این Draft اعمال شد
    (تعریفِ پایتونیِ همین نسخه می‌توانست، به‌اشتباه/بدونِ افزایشِ نسخه،
    تغییر کرده باشد). به همین دلیل این مسیر دیگر عکسِ بازسازی‌شده از
    Registryِ فعلی را به‌عنوانِ یک ``template_baseline_snapshot`` «دقیق»
    persist نمی‌کند (نگاه کنید به ``apply_preset(..., _record_baseline_snapshot=False)``)
    — این Draft همچنان بدونِ عکسِ baseline می‌ماند، granular reset برایش
    (درست) غیرفعال باقی می‌ماند، و بازنشانیِ *بعدیِ* همین Draft دوباره از
    همین مسیرِ سازگاریِ safe عبور می‌کند، نه این‌که یک تاریخِ ساختگی را
    به‌عنوانِ واقعی بپذیرد.

    Scope (مستندشده، نه یک محدودیتِ پنهان): این تابع خودش هرگز چک‌پوینت/
    تاریخچه نمی‌سازد و همیشه رویِ همان شیءِ ``draft`` که گرفته درجا کار
    می‌کند — نگاه کنید به ``reset_storefront_with_checkpoint`` برایِ
    نقطه‌ی ورودِ مرچنت‌محورِ کامل (چک‌پوینتِ پیش از بازنشانی)."""
    provenance = validate_template_provenance(draft.template_provenance)
    template_key = provenance["template"]["key"]
    template_version = provenance["template"]["version"]
    if not template_key:
        raise NoTemplateBaselineError(
            "این Draft هرگز یک Ready Template اعمال‌شده ندارد — چیزی برای بازنشانی وجود ندارد"
        )

    snapshot = draft.template_baseline_snapshot
    if (
        snapshot
        and snapshot.get("template_key") == template_key
        and snapshot.get("template_version") == template_version
    ):
        apply_baseline_snapshot(draft, snapshot)
        return layout_preset_registry.get_layout_preset(template_key)

    # A snapshot that EXISTS but does not match this Draft's current provenance
    # is a genuinely different situation than "this Draft never had an accurate
    # snapshot at all" (the legacy-compatibility fallback below). Architecture
    # Convergence / Phase 1 note: the converged Ready Template switch
    # (``switch_ready_template_preserving``) now always writes a coherent
    # provenance-B + baseline-B snapshot, so it never LEAVES this mismatch. This
    # defensive branch remains for legacy/pre-convergence Drafts that recorded a
    # provenance without a matching baseline snapshot (e.g. an older
    # content-preserving switch that updated provenance but not the baseline):
    # for those, falling through to the fallback below would re-fetch the new
    # Template from the LIVE registry and do a full ``apply_preset`` — silently
    # wiping every page's composition, including merchant content — so it is
    # refused here instead. A Draft with NO snapshot at all (``snapshot`` falsy)
    # is unaffected by this check and still takes the legacy best-effort path
    # exactly as before.
    if snapshot:
        # Task-10 blocker corrective fix — a mismatched snapshot is only
        # the *safe* Template-Switch case (``TemplateBaselineVersionChangedError``,
        # above) when the Draft's current provenance key is still a REAL,
        # registered Template. If that key no longer exists in the Registry
        # at all, this was never a legitimate content-preserving switch to
        # protect — it is the same "unknown preset" situation the legacy
        # fallback below handles, and must raise ``UnknownPresetError``
        # exactly like that branch does. Checking existence here (before
        # raising) is required, not optional: this is the classification
        # ordering bug the Task-10 regression test caught (CASE C being
        # misread as CASE B).
        if layout_preset_registry.get_layout_preset(template_key) is None:
            raise UnknownPresetError(f"Ready Templateِ «{template_key}» دیگر در Registry موجود نیست")
        raise TemplateBaselineVersionChangedError(
            f"عکسِ baselineِ ذخیره‌شده‌یِ این Draft برایِ «{snapshot.get('template_key')}» است، نه «{template_key}» — "
            f"بازنشانیِ خودکارِ کلِ فروشگاه برایِ این وضعیت (مثلاً پس از تعویضِ محتوا-محفوظِ قالب) پشتیبانی نمی‌شود"
        )

    preset = layout_preset_registry.get_layout_preset(template_key)
    if preset is None:
        raise UnknownPresetError(f"Ready Templateِ «{template_key}» دیگر در Registry موجود نیست")
    if preset.version != template_version:
        raise TemplateBaselineVersionChangedError(
            f"نسخه‌ی ثبت‌شده‌ی «{template_version}» برایِ «{template_key}» با نسخه‌ی فعلیِ "
            f"«{preset.version}» یکی نیست — بازنشانیِ خودکار به نسخه‌ای متفاوت مجاز نیست"
        )
    # Issue 4 (پستِ‌دمو hardening pass): این فقط یک بازنشانیِ سازگاریِ
    # best-effort است (Draftی که هرگز عکسِ baselineِ واقعی نداشته) — تطابقِ
    # شماره‌یِ نسخه ثابت نمی‌کند محتوایِ *فعلیِ* Registry دقیقاً همان چیزی
    # است که آن‌زمان اعمال شد؛ پس هرگز نباید به‌عنوانِ یک عکسِ «دقیقِ»
    # تاریخی نوشته/persist شود — طبقِ همان الزامِ صریح: «do NOT fabricate an
    # exact historical baseline». این Draft همچنان بدونِ عکسِ baseline
    # می‌ماند و granular reset برایش (درست) غیرفعال باقی می‌ماند.
    apply_preset(draft, preset, _record_baseline_snapshot=False)
    return preset


@transaction.atomic
def _locked_sections_payload(draft: StorefrontLayoutVersion, page_types) -> list[dict]:
    """The locked sections on ``page_types`` of ``draft`` as client-safe dicts —
    what a refusal reports so the UI can name them instead of failing generically."""
    out = []
    for page_type in page_types:
        page = draft.get_page(page_type)
        out.extend(
            {"id": section.pk, "page": page_type, "section_key": section.section_key}
            for section in page.sections.filter(is_locked=True).order_by("order", "id")
        )
    return out


def apply_baseline_snapshot(draft: StorefrontLayoutVersion, snapshot: dict) -> None:
    """Acceptance Batch 2 (post-U11) — دقیقاً همان بخشِ «نوشتن» (۳)
    ``apply_preset`` بالا، اما منبعِ حقیقتش عکسِ ذخیره‌شده‌یِ ``snapshot``
    است، نه یک ``LayoutPresetDefinition`` زنده از Registry — این تابع
    هرگز به Registryِ فعلی دست نمی‌زند (نه برایِ appearance/header/footer،
    نه برایِ ترکیبِ صفحات)، پس نتیجه‌اش از تغییرِ بعدیِ تعریفِ پایتونیِ
    همان Preset کاملاً مصون است (الزامِ Issue 2).

    فقط صفحاتی که ``snapshot["pages"]`` صریحاً پوشش می‌دهد بازنویسی
    می‌شوند؛ صفحاتِ دیگر دست‌نخورده می‌مانند — همان قراردادِ ``apply_preset``
    («a preset may omit a page deliberately»)."""
    locked = _locked_sections_payload(draft, list(snapshot["pages"]))
    if locked:
        raise LockedSectionsPresentError(
            "بازنشانی ممکن نیست — بخش‌های قفل‌شده وجود دارد؛ ابتدا قفل آن‌ها را باز کنید",
            locked_sections=locked,
        )

    draft.appearance_config = snapshot["appearance"]
    draft.template_provenance = build_template_provenance(
        template_key=snapshot["template_key"], template_version=snapshot["template_version"],
    )
    draft.template_baseline_snapshot = snapshot
    update_fields = ["appearance_config", "template_provenance", "template_baseline_snapshot"]
    if snapshot.get("header_config") is not None:
        draft.header_config = snapshot["header_config"]
        update_fields.append("header_config")
    if snapshot.get("footer_config") is not None:
        draft.footer_config = snapshot["footer_config"]
        update_fields.append("footer_config")
    draft.save(update_fields=update_fields)

    for page_type, section_entries in snapshot["pages"].items():
        page = draft.get_page(page_type)
        page.containers.all().delete()
        page.sections.all().delete()
        rows = [
            StorefrontSection(
                page=page, section_key=entry["section_key"], order=order,
                settings=entry["settings"], row_key=entry["row_key"], row_span=entry["row_span"],
                template_slot_key=entry["slot_key"],
            )
            for order, entry in enumerate(section_entries)
        ]
        StorefrontSection.objects.bulk_create(rows)
        container_service.rebuild_page_from_legacy_rows(page)

        containers = list(page.containers.order_by("order", "id"))
        prepared_container_settings = _container_settings_from_snapshot_sections(section_entries)
        if len(containers) != len(prepared_container_settings):
            raise InvalidPresetError("عکسِ baseline با ساختارِ Container هم‌خوان نیست")
        for container, container_settings in zip(containers, prepared_container_settings):
            container.settings = container_settings
        if containers:
            StorefrontContainer.objects.bulk_update(containers, ["settings"])


def _draft_already_matches_preset(draft: StorefrontLayoutVersion, preset: LayoutPresetDefinition) -> bool:
    """Prove — conservatively and completely — that re-applying EXACTLY this
    preset to this Draft would be a semantic NO-OP, so callers can skip the
    transition entirely and leave the Draft (its Section/Container/Cell
    identities, revision and history) untouched.

    Returns ``True`` only when ALL hold, else ``False`` (fail safe — a real
    change misread as a no-op would silently discard merchant work):

      * provenance is exactly this preset key+version;
      * baseline snapshot is exactly this preset key+version;
      * appearance/header/footer equal the recorded baseline;
      * the authoritative typed Store-Appearance manifest equals the preset's
        declared manifest (canonical DNA);
      * EVERY baseline-covered page passes the same conservative full canonical
        graph proof the switch classifier uses (``_page_is_pristine`` — sections
        + Containers + Cells + settings + block membership/order), NOT a
        section-only comparison. Any merchant modification or ambiguity ⇒ False.
    """
    provenance = draft.template_provenance or {}
    template = provenance.get("template") or {}
    if template.get("key") != preset.key or template.get("version") != preset.version:
        return False

    snapshot = draft.template_baseline_snapshot
    if not snapshot or snapshot.get("template_key") != preset.key or snapshot.get("template_version") != preset.version:
        return False

    if draft.appearance_config != snapshot["appearance"]:
        return False
    if snapshot.get("header_config") is not None and draft.header_config != snapshot["header_config"]:
        return False
    if snapshot.get("footer_config") is not None and draft.footer_config != snapshot["footer_config"]:
        return False

    # Authoritative typed manifest must equal the preset's declared manifest.
    if preset.store_appearance:
        from ..storefront_appearance.contracts import InvalidStoreAppearanceContract
        from ..storefront_appearance.persistence import load_store_appearance_manifest
        from ..storefront_appearance.validation import manifest_to_primitive
        try:
            current_manifest = manifest_to_primitive(load_store_appearance_manifest(draft))
            declared_manifest = manifest_to_primitive(
                validate_store_appearance_manifest(preset.store_appearance).manifest
            )
        except InvalidStoreAppearanceContract:
            return False
        if current_manifest != declared_manifest:
            return False

    # Full conservative canonical-graph proof per covered page (never
    # section-only): the Draft's own baseline snapshot is exactly this preset's
    # baseline (verified above), so each page must match it completely.
    for page_type in snapshot.get("pages", {}):
        page = draft.get_page(page_type)
        if not _page_is_pristine(page, snapshot):
            return False
    return True


@transaction.atomic
def apply_preset_with_checkpoint(store, preset: LayoutPresetDefinition, *, user=None) -> StorefrontLayoutVersion:
    """Checkpoint-then-apply wrapper for a **NON-READY STRUCTURAL preset** only.

    Architecture Convergence / Phase 1 — single-authority rule: a merchant-facing
    READY TEMPLATE transition MUST go through the ONE canonical preservation-first
    authority (``switch_ready_template_preserving`` via the R4 mutation boundary),
    never a destructive clone/checkpoint + full-apply orchestration. This function
    is therefore **fail-closed for Ready Templates**: it raises
    ``InvalidPresetError`` for any ``is_ready_template`` preset. It remains the
    confirmed-destructive checkpoint/apply path for a non-Ready structural preset:
    it preserves the current Draft's meaningful content as a recoverable
    version-history checkpoint (``layout_service.checkpoint_draft_before_
    replacement``) and then applies the structural preset onto the (possibly
    fresh) active Draft. A same-preset no-op (exact key+version, no drift) makes
    no new checkpoint/Draft. The Published version is never touched and never
    auto-published. (For controlled seed/preview/reset/test SETUP that needs a
    Ready Template applied to a specific Draft, use the lower-level
    ``apply_preset`` primitive directly.)"""
    if preset.is_ready_template:
        raise InvalidPresetError(
            f"«{preset.label_fa}» یک Ready Template است — تعویضِ مرچنت‌محورِ Ready Template "
            "باید از مسیرِ کانونیِ محتوا-محفوظ (switch_ready_template_preserving) عبور کند، "
            "نه از این مسیرِ چک‌پوینت/اعمالِ ساختاری."
        )
    current_draft = layout_service.get_or_create_draft(store, user=user)
    if _draft_already_matches_preset(current_draft, preset):
        return current_draft

    draft = layout_service.checkpoint_draft_before_replacement(
        store, reason_label=f"پیش از اعمال قالب «{preset.label_fa}»", user=user,
    )
    apply_preset(draft, preset)
    return draft


# Architecture Convergence / Phase 1 — the obsolete clone/checkpoint + DNA-only
# Ready Template switch ``switch_template_preserving_content`` was REMOVED here.
# It had no production caller after convergence and was a second, competing
# Ready Template transition implementation alongside the canonical
# ``switch_ready_template_preserving`` (same active Draft, preservation-first
# merge, honest Template-B baseline). One canonical Ready Template transition
# authority now exists, not two. The generic recoverable-checkpoint primitive
# ``layout_service.checkpoint_draft_before_replacement`` and the reset/version-
# replacement workflows that legitimately use it are unchanged.


@transaction.atomic
def reset_storefront_with_checkpoint(store, *, user=None) -> StorefrontLayoutVersion:
    """Acceptance Batch 2 (post-U11) — Issue 3، «RESET STOREFRONT» با
    یکپارچگیِ تاریخچه‌یِ الزامیِ همان بخش: پیش از بازنشانیِ کاملِ فروشگاه،
    وضعیتِ فعلی را چک‌پوینت می‌کند (اگر معنادار باشد)، سپس
    ``reset_storefront_to_baseline`` را رویِ Draftِ فعالِ (احتمالاً تازه)
    اجرا می‌کند."""
    current_draft = layout_service.get_or_create_draft(store, user=user)
    # Fail fast on "nothing to reset" *before* creating a checkpoint that
    # would then immediately become pointless.
    provenance = validate_template_provenance(current_draft.template_provenance)
    if not provenance["template"]["key"]:
        raise NoTemplateBaselineError(
            "این Draft هرگز یک Ready Template اعمال‌شده ندارد — چیزی برای بازنشانی وجود ندارد"
        )
    # Refuse BEFORE the checkpoint, against the real Draft: the refusal then names the Draft's own locked
    # sections (checkpointing first would report ids of a rolled-back clone) and writes nothing at all.
    snapshot_pages = (current_draft.template_baseline_snapshot or {}).get("pages") or {}
    locked = _locked_sections_payload(current_draft, list(snapshot_pages))
    if locked:
        raise LockedSectionsPresentError(
            "بازنشانی ممکن نیست — بخش‌های قفل‌شده وجود دارد؛ ابتدا قفل آن‌ها را باز کنید",
            locked_sections=locked,
        )
    draft = layout_service.checkpoint_draft_before_replacement(
        store, reason_label="پیش از بازنشانیِ کل ظاهر فروشگاه به قالب", user=user,
    )
    reset_storefront_to_baseline(draft)
    return draft


@transaction.atomic
def reset_page_with_checkpoint(store, page_type: str, *, user=None) -> StorefrontLayoutVersion:
    """Acceptance Batch 2 (post-U11) — Issue 3، «RESET PAGE» با یکپارچگیِ
    تاریخچه‌یِ الزامیِ همان بخش — همان الگویِ ``reset_storefront_with_checkpoint``،
    محدود به یک صفحه‌یِ مشخص."""
    current_draft = layout_service.get_or_create_draft(store, user=user)
    # An unknown page type falls through to ``reset_page_to_baseline``'s own precise error below.
    if page_type in StorefrontPage.PageType.values and current_draft.get_page(page_type).sections.filter(
        is_locked=True
    ).exists():
        raise LockedSectionsPresentError(
            "بازنشانی ممکن نیست — بخش‌های قفل‌شده‌ی این صفحه وجود دارد؛ ابتدا قفل آن‌ها را باز کنید",
            locked_sections=_locked_sections_payload(current_draft, [page_type]),
        )
    draft = layout_service.checkpoint_draft_before_replacement(
        store, reason_label=f"پیش از بازنشانیِ صفحه به قالب", user=user,
    )
    reset_page_to_baseline(draft, page_type)
    return draft


def _baseline_snapshot_or_raise(draft: StorefrontLayoutVersion) -> dict:
    snapshot = draft.template_baseline_snapshot
    if not snapshot:
        raise NoTemplateBaselineError(
            "این Draft عکسِ baselineِ ذخیره‌شده‌ای ندارد — یا هرگز یک Ready Template "
            "اعمال نشده، یا این Draft پیش از این Batch ساخته شده (بازنشانیِ granular "
            "برایِ آن پشتیبانی نمی‌شود، فقط بازنشانیِ کلِ فروشگاه با مسیرِ سازگاریِ عقب‌رو)"
        )
    return snapshot


def _find_baseline_section_entry(snapshot: dict, page_type: str, slot_key: str) -> dict | None:
    for entry in snapshot.get("pages", {}).get(page_type, []):
        if entry["slot_key"] == slot_key:
            return entry
    return None


def reset_section_to_baseline(draft: StorefrontLayoutVersion, section: StorefrontSection) -> None:
    """Issue 3 — RESET SECTION. این section را دقیقاً به
    section_key/settings/row_key/row_span ثبت‌شده در baseline بازمی‌گرداند
    — با ``template_slot_key`` (نه موقعیتِ فعلیِ section در فهرست) پیدا
    می‌شود، پس بعد از بازچینی/درج/حذفِ sectionهایِ دیگر هم درست کار
    می‌کند. ``is_active``/``is_locked``/``collapsed_in_editor`` (وضعیتِ
    ادیتور، نه محتوا) دست‌نخورده می‌مانند. هیچ section دیگری تغییر
    نمی‌کند.

    محدودیتِ شناخته‌شده و مستندشده (پستِ‌دمو hardening pass، Issue 7 —
    ممیزیِ صریح پیش از تغییر): این تابع عضویتِ فعلیِ section در
    Container/Cell (این‌که در کدام Cell/کدام Container قرار دارد،
    ``order``ِ آن در صفحه) را عمداً دست‌نخورده می‌گذارد — فقط row_key/
    row_span (که خودِ Cell/Containerِ فعلی از رویِ آن‌ها بازسازی می‌شود)
    را بازمی‌گرداند. دلیل: هر Container/Cell معمولاً چندین section را
    هم‌زمان در بر می‌گیرد (اعضایِ دیگرِ همان گروه‌بندی)، و هیچ راهِ امنی
    برایِ «فقط این یک section را به Cellِ baselineِ خودش برگردان» وجود
    ندارد بدونِ خطرِ دست‌کاریِ عضویتِ sectionهایِ دیگر (از جمله
    sectionهایِ کاملاً دستیِ مرچنت که ممکن است حالا در همان Container/Cell
    نشسته باشند) — دقیقاً همان الزامِ صریحِ کار: «Do NOT blindly rebuild
    the whole page for a single-section reset» و «preserve unrelated
    merchant-created sections». اگر مرچنت این section را به‌صورتِ دستی به
    Cell/Containerِ دیگری منتقل کرده باشد، بازنشانیِ این section محتوای
    آن را به baseline برمی‌گرداند اما آن را در همان Container/Cellِ
    فعلی‌اش نگه می‌دارد — این استثنایِ شناخته‌شده و پذیرفته‌شده است، نه
    یک باگ؛ بازگردانیِ کاملِ چیدمانِ Container/Cell فقط از طریقِ
    ``reset_page_to_baseline``/``reset_storefront_to_baseline`` (که کلِ
    صفحه/فروشگاه را عمداً بازمی‌سازند) ممکن است."""
    if not section.template_slot_key:
        raise NotABaselineSectionError(
            "این بخش هرگز از یک Ready Template baseline نیامده — محتوایِ کاملاً دستیِ "
            "مرچنت است؛ چیزی برایِ بازنشانی به قالب وجود ندارد"
        )
    snapshot = _baseline_snapshot_or_raise(draft)
    entry = _find_baseline_section_entry(snapshot, section.page.page_type, section.template_slot_key)
    if entry is None:
        raise BaselineSlotNotFoundError(
            "جایگاهِ baselineِ این بخش دیگر در عکسِ ذخیره‌شده موجود نیست — احتمالاً یک "
            "Ready Templateِ دیگر از آن پس اعمال شده"
        )
    section.section_key = entry["section_key"]
    section.settings = entry["settings"]
    section.row_key = entry["row_key"]
    section.row_span = entry["row_span"]
    section.save(update_fields=["section_key", "settings", "row_key", "row_span", "updated_at"])


def reset_section_setting_to_baseline(draft: StorefrontLayoutVersion, section: StorefrontSection, key: str) -> None:
    """Issue 3 — RESET FIELD / RESET COMPONENT for a section's own
    ``settings``. Both are the same operation in this architecture: a
    "component" (e.g. ``card``, ``responsive``, ``background``) is just a
    named, possibly-nested key inside ``settings`` — restoring it wholesale
    while leaving every sibling key (other fields, other components) alone
    is exactly what a scalar field-reset does too. Never touches any other
    section."""
    if not section.template_slot_key:
        raise NotABaselineSectionError(
            "این بخش هرگز از یک Ready Template baseline نیامده — چیزی برایِ بازنشانی وجود ندارد"
        )
    snapshot = _baseline_snapshot_or_raise(draft)
    entry = _find_baseline_section_entry(snapshot, section.page.page_type, section.template_slot_key)
    if entry is None:
        raise BaselineSlotNotFoundError(
            "جایگاهِ baselineِ این بخش دیگر در عکسِ ذخیره‌شده موجود نیست"
        )
    baseline_settings = entry["settings"]
    if key not in baseline_settings:
        raise BaselineFieldNotFoundError(f"فیلدِ «{key}» در baselineِ این بخش وجود ندارد")
    new_settings = dict(section.settings or {})
    new_settings[key] = baseline_settings[key]
    section.settings = new_settings
    section.save(update_fields=["settings", "updated_at"])


def reset_appearance_setting_to_baseline(draft: StorefrontLayoutVersion, key: str) -> None:
    """Issue 3 — RESET FIELD for a top-level ``appearance_config`` key
    (e.g. ``font``, ``density``, ``palette_slug``) — restores only that
    key to its Template baseline value, re-validated through the same
    ``validate_appearance_config`` every other appearance write goes
    through; every sibling appearance field is left exactly as the
    merchant last set it."""
    snapshot = _baseline_snapshot_or_raise(draft)
    baseline_appearance = snapshot.get("appearance") or {}
    if key not in baseline_appearance:
        raise BaselineFieldNotFoundError(f"فیلدِ «{key}» در baselineِ ظاهر وجود ندارد")
    new_appearance = dict(draft.effective_appearance_config())
    new_appearance[key] = baseline_appearance[key]
    cleaned = layout_service.validate_appearance_config(new_appearance)
    draft.appearance_config = cleaned
    draft.save(update_fields=["appearance_config", "updated_at"])


@transaction.atomic
def reset_page_to_baseline(draft: StorefrontLayoutVersion, page_type: str) -> None:
    """Issue 3 — RESET PAGE. Restores only ``page_type``'s baseline
    section composition (types, settings, ordering, Container layout) —
    an intentional full replacement of that one page, exactly like
    ``apply_preset``'s own per-page replacement, scoped to a single page.
    A merchant-created section added to this same page does NOT survive a
    page reset — this is the documented, explicit-confirmation-gated
    exception to "granular reset never touches merchant content" (see the
    execution ledger's Batch 2 entry). Other pages, and global header/
    footer, are never touched."""
    snapshot = _baseline_snapshot_or_raise(draft)
    section_entries = snapshot.get("pages", {}).get(page_type)
    if section_entries is None:
        raise UnknownBaselinePageError(
            f"صفحه‌ی «{page_type}» بخشی از baselineِ Ready Templateِ اعمال‌شده روی این Draft نیست"
        )
    page = draft.get_page(page_type)
    if page.sections.filter(is_locked=True).exists():
        raise LockedSectionsPresentError(
            f"بازنشانی ممکن نیست — صفحه‌ی «{page.get_page_type_display()}» بخشِ قفل‌شده دارد؛ "
            f"ابتدا قفل آن را باز کنید",
            locked_sections=_locked_sections_payload(draft, [page_type]),
        )
    page.containers.all().delete()
    page.sections.all().delete()
    rows = [
        StorefrontSection(
            page=page, section_key=entry["section_key"], order=order,
            settings=entry["settings"], row_key=entry["row_key"], row_span=entry["row_span"],
            template_slot_key=entry["slot_key"],
        )
        for order, entry in enumerate(section_entries)
    ]
    StorefrontSection.objects.bulk_create(rows)
    container_service.rebuild_page_from_legacy_rows(page)

    containers = list(page.containers.order_by("order", "id"))
    prepared_container_settings = _container_settings_from_snapshot_sections(section_entries)
    if len(containers) != len(prepared_container_settings):
        raise InvalidPresetError("عکسِ baseline با ساختارِ Container هم‌خوان نیست")
    for container, container_settings in zip(containers, prepared_container_settings):
        container.settings = container_settings
    if containers:
        StorefrontContainer.objects.bulk_update(containers, ["settings"])


def reset_header_to_baseline(draft: StorefrontLayoutVersion) -> None:
    """Issue 3 — RESET HEADER. Never touches footer or any page."""
    snapshot = _baseline_snapshot_or_raise(draft)
    baseline_header = snapshot.get("header_config")
    if baseline_header is None:
        raise NoHeaderBaselineError("این Ready Template پیکربندیِ هدرِ مشخصی تعریف نکرده")
    draft.header_config = baseline_header
    draft.save(update_fields=["header_config", "updated_at"])


def reset_footer_to_baseline(draft: StorefrontLayoutVersion) -> None:
    """Issue 3 — RESET FOOTER. Never touches header or any page."""
    snapshot = _baseline_snapshot_or_raise(draft)
    baseline_footer = snapshot.get("footer_config")
    if baseline_footer is None:
        raise NoFooterBaselineError("این Ready Template پیکربندیِ فوترِ مشخصی تعریف نکرده")
    draft.footer_config = baseline_footer
    draft.save(update_fields=["footer_config", "updated_at"])
