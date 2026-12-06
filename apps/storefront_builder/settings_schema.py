"""U— R4 Task 3: the declarative Settings Schema core.

A closed, JSON-safe field-type contract for section settings. This is a
Strangler boundary alongside the legacy ``SectionDefinition.validate_settings``
handwritten validators, not a replacement for them: ``clean_schema_patch``
only cleans the subset of keys a schema explicitly declares, and callers are
expected to run the result through the existing legacy validator afterwards
(see the architecture spec, Part V). No field type here allows arbitrary
merchant-controlled HTML/CSS/JS/template execution — ``rich_text`` is a
semantic field type whose actual sanitization remains the existing
sanitizer's job, not this module's.
"""

from __future__ import annotations

import dataclasses
import json

from . import appearance_registry, resource_source

ALLOWED_FIELD_TYPES = frozenset({
    "text",
    "textarea",
    "rich_text",
    "integer",
    "boolean",
    "choice",
    "color",
    "media",
    "variant",
    "resource_source",
    "appearance_override",
    "repeater",
    #: Phase 5 Task 4B — the shared per-section "background" block
    #: (mode/color/pattern/palette-role/media-asset) that already exists on
    #: every the `background` capability section via the
    #: ``_with_background`` legacy-validator wrapper. Declaring it as a schema
    #: field only makes the R4 Inspector render + accept it; the AUTHORITY
    #: for its shape stays ``section_registry.validate_background_settings``
    #: (run afterward by ``clean_section_schema_patch``), and tenant safety
    #: for ``media_asset_id`` stays the existing render-time
    #: ``content.services.resolve_background_media_url`` (fail-closed,
    #: Store-scoped) — never a second media authority or persistence model.
    "background",
    #: Pre-Task-10 corrective closure — an FK picker into the existing
    #: Store-scoped Menu/MenuItem navigation infrastructure (the same model
    #: the legacy settings form's own Menu dropdown already uses — see
    #: ``views.py``'s ``all_menus`` context helper). Exactly the same
    #: "declare the field, let the view project a dynamic Store-scoped
    #: choice list into the Inspector context" pattern ``resource_source``
    #: already established below — never a second Menu authority/model.
    "menu_picker",
    #: Design-block engine — the sparse per-section ``design`` object
    #: (semantic colours, border, radius, shadow, spacing, layout, image, actions).
    #: Which sub-properties exist for a section is declared once in
    #: ``design_block.DESIGN_APPLICABLE``; the AUTHORITY for shape/range stays
    #: ``design_block.validate_design_settings`` (run by the section's validator).
    "design",
})

#: R4 Task 6 (Group D) — a ``repeater`` item's own sub-fields must be
#: simple scalars only: no nested ``repeater`` (no repeater-of-repeater),
#: and none of the other compound/not-yet-Inspector-rendered types either.
REPEATER_ITEM_FIELD_TYPES = frozenset({"text", "integer", "boolean", "choice", "media"})

ALLOWED_GROUPS = frozenset({
    "basic",
    "advanced",
})

_DIGIT_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)


def normalize_digits(value: object) -> str:
    """Persian/Arabic-Indic → ASCII digit normalization, used by every
    server-side integer cleaning path. Server correctness must never depend
    on the browser having normalized digits first."""
    return str(value).translate(_DIGIT_TRANSLATION)


class SettingsSchemaError(ValueError):
    """Raised for schema-construction and patch-cleaning contract failures.

    Subclasses ``ValueError`` so existing ``assertRaises(ValueError, ...)``
    call sites (legacy validators, tests) remain compatible.

    ``merchant_message`` (R4-08) — an OPTIONAL, already-Persian, safe-to-show sentence naming the control and the rule it
    broke. The technical ``str(exc)`` stays English/internal and is never shown to a merchant; callers that can show a
    refusal (the R4 mutation boundary) use ``merchant_message`` when present and a generic sentence otherwise.
    """

    merchant_message: str = ""

    def __init__(self, *args, merchant_message: str = "") -> None:
        super().__init__(*args)
        self.merchant_message = merchant_message


@dataclasses.dataclass(frozen=True)
class SettingsField:
    key: str
    label: str
    field_type: str
    group: str
    default: object = None
    required: bool = False
    choices: tuple[tuple[str, str], ...] = ()
    min_value: int | None = None
    max_value: int | None = None
    max_length: int | None = None
    widget_hint: str | None = None
    #: ``repeater`` only — the shape of each item in the list. ``min_value``/
    #: ``max_value`` on the repeater field itself bound the item COUNT (not
    #: any per-item value), reusing the existing integer-bounds attributes
    #: rather than adding new ones.
    repeater_item_fields: tuple["SettingsField", ...] = ()
    #: Context-sensitive Inspector visibility: ``((controlling_key, (allowed value, ...)), ...)``, AND across
    #: entries. The control is offered only while every controlling field currently holds one of the allowed
    #: values (booleans compare as ``"true"``/``"false"``). Display metadata ONLY — the stored value of a hidden
    #: field is never touched or validated differently; the renderer ignores dormant values on its own.
    visible_when: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def __post_init__(self) -> None:
        if not self.key:
            raise SettingsSchemaError("Settings field key must not be empty")
        if self.field_type not in ALLOWED_FIELD_TYPES:
            raise SettingsSchemaError(
                f"Unsupported settings field_type {self.field_type!r} for key {self.key!r}"
            )
        if self.group not in ALLOWED_GROUPS:
            raise SettingsSchemaError(
                f"Unsupported settings group {self.group!r} for key {self.key!r}"
            )

        if self.field_type == "repeater":
            if not self.repeater_item_fields:
                raise SettingsSchemaError(
                    f"repeater field {self.key!r} must declare at least one repeater_item_fields entry"
                )
            item_keys: set[str] = set()
            for item_field in self.repeater_item_fields:
                if not isinstance(item_field, SettingsField):
                    raise SettingsSchemaError(
                        f"repeater_item_fields for {self.key!r} must contain SettingsField instances"
                    )
                if item_field.field_type not in REPEATER_ITEM_FIELD_TYPES:
                    raise SettingsSchemaError(
                        f"repeater item field_type {item_field.field_type!r} for {self.key!r}.{item_field.key!r} "
                        f"is not allowed inside a repeater"
                    )
                if item_field.key in item_keys:
                    raise SettingsSchemaError(f"Duplicate repeater item field key {item_field.key!r} in {self.key!r}")
                item_keys.add(item_field.key)
        elif self.repeater_item_fields:
            raise SettingsSchemaError(
                f"repeater_item_fields is only valid for field_type='repeater' (got {self.field_type!r} for {self.key!r})"
            )

        normalized_choices = []
        for pair in self.choices or ():
            pair = tuple(pair)
            if len(pair) != 2:
                raise SettingsSchemaError(
                    f"Malformed choice pair for {self.key!r}: {pair!r} (must be a 2-item pair)"
                )
            value, label = pair
            if not isinstance(value, str) or not isinstance(label, str):
                raise SettingsSchemaError(
                    f"Choice value/label for {self.key!r} must be strings (got {pair!r})"
                )
            normalized_choices.append(pair)
        object.__setattr__(self, "choices", tuple(normalized_choices))

        if (
            self.min_value is not None
            and self.max_value is not None
            and self.min_value > self.max_value
        ):
            raise SettingsSchemaError(
                f"min_value {self.min_value} must be <= max_value {self.max_value} for {self.key!r}"
            )

        if self.max_length is not None and self.max_length < 0:
            raise SettingsSchemaError(f"max_length must not be negative for {self.key!r}")

        try:
            json.dumps(self.default)
        except TypeError as exc:
            raise SettingsSchemaError(
                f"default for {self.key!r} is not JSON-safe: {self.default!r}"
            ) from exc


@dataclasses.dataclass(frozen=True)
class SettingsSchema:
    fields: tuple[SettingsField, ...]
    preserve_unmanaged: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", tuple(self.fields or ()))
        seen_keys: set[str] = set()
        for field in self.fields:
            if not isinstance(field, SettingsField):
                raise SettingsSchemaError(
                    f"SettingsSchema.fields must contain SettingsField instances (got {field!r})"
                )
            if field.key in seen_keys:
                raise SettingsSchemaError(f"Duplicate settings field key {field.key!r}")
            seen_keys.add(field.key)

    def get_field(self, key: str) -> SettingsField | None:
        for field in self.fields:
            if field.key == key:
                return field
        return None


_BOOLEAN_STRING_VALUES = {
    "true": True,
    "false": False,
    "1": True,
    "0": False,
    "on": True,
    "off": False,
}


def _clean_boolean_value(field: SettingsField, raw_value: object) -> bool:
    """Explicit boolean parsing — never Python truthiness. ``bool("false")``
    is ``True`` in Python, which is exactly the kind of surprise this must
    not reproduce for merchant-facing settings."""
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str):
        normalized = raw_value.strip().lower()
        if normalized in _BOOLEAN_STRING_VALUES:
            return _BOOLEAN_STRING_VALUES[normalized]
    elif isinstance(raw_value, int):
        if raw_value == 1:
            return True
        if raw_value == 0:
            return False
    raise SettingsSchemaError(
        f"Invalid boolean value for {field.key!r}: {raw_value!r}"
    )


def _clean_repeater_value(field: SettingsField, raw_value: object) -> list:
    """Shape/type cleaning only, exactly like every other field type here —
    the section's own legacy validator (run afterward by
    ``clean_section_schema_patch``) stays the sole authority for business
    rules (item count caps, "title required else drop", etc.); this only
    guarantees each item is a dict whose declared sub-fields are the right
    JSON-safe shape, dropping anything else silently rather than raising,
    exactly as the legacy validator's own per-item loops already do."""
    if not isinstance(raw_value, list):
        raise SettingsSchemaError(f"{field.key!r} must be a list (got {type(raw_value).__name__})")
    if field.min_value is not None and len(raw_value) < field.min_value:
        raise SettingsSchemaError(f"{field.key!r} must have at least {field.min_value} item(s)")
    if field.max_value is not None and len(raw_value) > field.max_value:
        raise SettingsSchemaError(f"{field.key!r} must have at most {field.max_value} item(s)")

    cleaned_items = []
    for raw_item in raw_value:
        if not isinstance(raw_item, dict):
            raise SettingsSchemaError(f"{field.key!r} items must be objects (got {type(raw_item).__name__})")
        cleaned_item = {}
        for item_field in field.repeater_item_fields:
            item_raw = raw_item.get(item_field.key, item_field.default)
            cleaned_item[item_field.key] = _clean_field_value(item_field, item_raw)
        cleaned_items.append(cleaned_item)
    return cleaned_items


def _persian_digits(number: int) -> str:
    return str(number).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _range_sentence(field: SettingsField) -> str:
    low, high = field.min_value, field.max_value
    label = f"«{field.label}»"
    if low is not None and high is not None:
        return f"{label} باید عددی بین {_persian_digits(low)} و {_persian_digits(high)} باشد."
    if low is not None:
        return f"{label} باید عددی برابر یا بیشتر از {_persian_digits(low)} باشد."
    if high is not None:
        return f"{label} باید عددی برابر یا کمتر از {_persian_digits(high)} باشد."
    return f"{label} باید یک عدد صحیح باشد."


def _clean_field_value(field: SettingsField, raw_value: object) -> object:
    if field.field_type == "integer":
        # R4-08 — an EMPTY number control means "back to the automatic/default value" (never an error): an optional number
        # (item limit, offset, ...) could otherwise never be cleared once it had been set.
        if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
            if not field.required:
                return field.default
            raise SettingsSchemaError(
                f"{field.key!r} is required", merchant_message=f"«{field.label}» نمی‌تواند خالی باشد.",
            )
        try:
            cleaned = int(normalize_digits(raw_value))
        except (TypeError, ValueError) as exc:
            raise SettingsSchemaError(
                f"Invalid integer value for {field.key!r}: {raw_value!r}", merchant_message=_range_sentence(field),
            ) from exc
        if field.min_value is not None and cleaned < field.min_value:
            raise SettingsSchemaError(
                f"{field.key!r} must be >= {field.min_value} (got {cleaned})", merchant_message=_range_sentence(field),
            )
        if field.max_value is not None and cleaned > field.max_value:
            raise SettingsSchemaError(
                f"{field.key!r} must be <= {field.max_value} (got {cleaned})", merchant_message=_range_sentence(field),
            )
        return cleaned

    if field.field_type == "boolean":
        return _clean_boolean_value(field, raw_value)

    if field.field_type == "choice":
        allowed_values = {value for value, _label in field.choices}
        try:
            is_allowed = raw_value in allowed_values
        except TypeError:   # an unhashable value (list / object) can never be one of the closed choices — refuse it, never crash
            is_allowed = False
        if not is_allowed:
            raise SettingsSchemaError(
                f"{field.key!r} must be one of {sorted(allowed_values)!r} (got {raw_value!r})",
                merchant_message=f"مقدار انتخاب‌شده برای «{field.label}» معتبر نیست.",
            )
        return raw_value

    if field.field_type in ("text", "textarea", "rich_text"):
        cleaned = raw_value if isinstance(raw_value, str) else str(raw_value)
        if field.max_length is not None and len(cleaned) > field.max_length:
            raise SettingsSchemaError(
                f"{field.key!r} exceeds max_length {field.max_length} (got {len(cleaned)})",
                merchant_message=(
                    f"«{field.label}» حداکثر {_persian_digits(field.max_length)} نویسه می‌تواند باشد."
                ),
            )
        return cleaned

    if field.field_type == "appearance_override":
        return validate_appearance_overrides(raw_value)

    if field.field_type == "repeater":
        return _clean_repeater_value(field, raw_value)

    if field.field_type == "menu_picker":
        # Same "no value selected" contract as the legacy form's own
        # `request.POST.get("menu_id") or None` — an empty/blank selection
        # (or an explicit "" from the <select>'s placeholder option) is a
        # valid, deliberate "no menu chosen" state, not an error. Store
        # ownership is NOT re-checked here (this module has no request/store
        # context) — exactly like the legacy form: the dropdown is already
        # Store-scoped at render time (never offering a foreign Menu id to
        # pick from), and render_service re-resolves/ignores a foreign or
        # stale id at render time regardless of how it got saved. R4 matches
        # this existing behavior exactly, not a new/stricter contract.
        if raw_value in (None, "", "null"):
            return None
        try:
            cleaned = int(normalize_digits(raw_value))
        except (TypeError, ValueError) as exc:
            raise SettingsSchemaError(
                f"Invalid menu_picker value for {field.key!r}: {raw_value!r}"
            ) from exc
        return cleaned if cleaned > 0 else None

    if field.field_type == "color":
        # Semantic colour: "" (automatic) | "token:<role>" | "#RRGGBB".
        from .semantic_colors import SemanticColorError, clean_semantic_color

        try:
            return clean_semantic_color(raw_value)
        except SemanticColorError as exc:
            raise SettingsSchemaError(str(exc)) from exc

    if field.field_type == "design":
        # Shape guard only; ``design_block.validate_design_settings`` (called by the
        # section's own validator via ``_with_design``) is the sole authority.
        if not isinstance(raw_value, dict):
            raise SettingsSchemaError(
                f"{field.key!r} must be an object (got {type(raw_value).__name__})"
            )
        return raw_value

    if field.field_type == "background":
        # Phase 5 Task 4B — shape guard ONLY (must be a JSON object), exactly
        # like this module's contract for every compound type: THIS module
        # has no request/store context and no notion of the section's own
        # background rules, so it never validates mode/color/pattern/asset
        # ownership here. The section's ``validate_background_settings``
        # (invoked by the ``_with_background`` wrapper on its
        # ``validate_settings``, run afterward by
        # ``clean_section_schema_patch``) stays the sole authority; a
        # tampered ``media_asset_id`` is fail-closed at render time by
        # ``content.services.resolve_background_media_url``.
        if not isinstance(raw_value, dict):
            raise SettingsSchemaError(
                f"{field.key!r} must be an object (got {type(raw_value).__name__})"
            )
        return raw_value

    if field.field_type == "resource_source":
        # R4 Task 9 — the generic typed shape only (kind/mode/auto_rule/
        # auto_parameters/manual_ids); THIS module has no notion of which
        # section owns the field, so it cannot check kind-compatibility or
        # translate to legacy persisted keys — that section-specific step
        # is section_registry.py's `_with_resource_source` wrapper, which
        # runs on this cleaned, JSON-safe serialized form.
        try:
            typed = resource_source.deserialize_resource_source(raw_value)
        except resource_source.ResourceSourceError as exc:
            raise SettingsSchemaError(str(exc)) from exc
        return resource_source.serialize_resource_source(typed)

    # media / variant: opaque, schema-declared but not type-coerced
    # yet — passed through unchanged for the legacy validator to
    # authoritatively check.
    return raw_value


#: R4 Task 7 — the only top-level appearance_overrides block Phase 1 supports.
_APPEARANCE_TYPOGRAPHY_KEYS = frozenset({"enabled", "font", "type_scale"})


def validate_appearance_overrides(raw: object) -> dict:
    """Typed server-side contract for the sparse ``appearance_overrides``
    section-settings block (Task 7 first slice: ``typography`` only).

    No free-form CSS/JSON is ever accepted — ``font``/``type_scale`` are
    checked against the existing curated ``appearance_registry`` allowlists,
    never a second/duplicated allowlist. Never mutates ``raw``.

    ``None``/``{}`` -> ``{}``. When ``typography.enabled`` is ``False``,
    the cleaned result is sparse (``{"typography": {"enabled": False}}``) —
    any stale ``font``/``type_scale`` in the input is dropped, never
    resolved/applied.
    """
    if raw is None or raw == {}:
        return {}
    if not isinstance(raw, dict):
        raise SettingsSchemaError("appearance_overrides must be an object")

    unknown_top_keys = set(raw) - {"typography"}
    if unknown_top_keys:
        raise SettingsSchemaError(
            f"Unknown appearance_overrides key(s): {sorted(unknown_top_keys)!r}"
        )

    if "typography" not in raw:
        return {}

    typography_raw = raw["typography"]
    if not isinstance(typography_raw, dict):
        raise SettingsSchemaError("appearance_overrides.typography must be an object")

    unknown_typography_keys = set(typography_raw) - _APPEARANCE_TYPOGRAPHY_KEYS
    if unknown_typography_keys:
        raise SettingsSchemaError(
            f"Unknown typography key(s): {sorted(unknown_typography_keys)!r}"
        )

    if "enabled" not in typography_raw:
        raise SettingsSchemaError("appearance_overrides.typography.enabled is required")
    enabled = typography_raw["enabled"]
    if not isinstance(enabled, bool):
        raise SettingsSchemaError("appearance_overrides.typography.enabled must be a boolean")

    if not enabled:
        return {"typography": {"enabled": False}}

    cleaned_typography = {"enabled": True}
    if "font" in typography_raw:
        font = typography_raw["font"]
        if font not in appearance_registry.FONT_CHOICES:
            raise SettingsSchemaError(
                f"appearance_overrides.typography.font must be one of "
                f"{list(appearance_registry.FONT_CHOICES)!r} (got {font!r})"
            )
        cleaned_typography["font"] = font
    if "type_scale" in typography_raw:
        type_scale = typography_raw["type_scale"]
        if type_scale not in appearance_registry.TYPE_SCALE_CHOICES:
            raise SettingsSchemaError(
                f"appearance_overrides.typography.type_scale must be one of "
                f"{list(appearance_registry.TYPE_SCALE_CHOICES)!r} (got {type_scale!r})"
            )
        cleaned_typography["type_scale"] = type_scale

    return {"typography": cleaned_typography}


def clean_schema_patch(schema: SettingsSchema, raw_patch: dict, current_settings: dict) -> dict:
    """Clean only the schema-declared keys present in ``raw_patch`` and
    merge them into (a copy of) ``current_settings``. Never mutates either
    input. Unknown keys in ``raw_patch`` are always rejected — regardless
    of ``preserve_unmanaged``, which only governs whether *existing*
    undeclared keys already in ``current_settings`` survive the merge."""
    declared_keys = {field.key for field in schema.fields}
    unknown_keys = set(raw_patch) - declared_keys
    if unknown_keys:
        raise SettingsSchemaError(
            f"Unknown settings key(s): {sorted(unknown_keys)!r}"
        )

    cleaned_patch = {}
    for field in schema.fields:
        if field.key in raw_patch:
            cleaned_patch[field.key] = _clean_field_value(field, raw_patch[field.key])

    if schema.preserve_unmanaged:
        merged = dict(current_settings)
        merged.update(cleaned_patch)
        return merged

    declared_current = {
        key: current_settings[key] for key in declared_keys if key in current_settings
    }
    declared_current.update(cleaned_patch)
    return declared_current


def _serialize_field(field: SettingsField) -> dict:
    return {
        "key": field.key,
        "label": field.label,
        "field_type": field.field_type,
        "group": field.group,
        "default": field.default,
        "required": field.required,
        "choices": [list(pair) for pair in field.choices],
        "min_value": field.min_value,
        "max_value": field.max_value,
        "max_length": field.max_length,
        "widget_hint": field.widget_hint,
        "repeater_item_fields": [_serialize_field(item_field) for item_field in field.repeater_item_fields],
        "visible_when": {key: list(values) for key, values in field.visible_when},
    }


def serialize_schema(schema: SettingsSchema) -> dict:
    """Deterministic, JSON-safe metadata for the Inspector layer. Declared
    field order is preserved; no Python callables or runtime objects are
    included."""
    return {
        "preserve_unmanaged": schema.preserve_unmanaged,
        "fields": [_serialize_field(field) for field in schema.fields],
    }


def section_media_locations(fields, patch):
    """Yield the validated schema fields that carry a portable Media Library reference."""
    for field in fields:
        value = patch.get(field.key)
        if field.field_type == "media" and value is not None:
            yield patch, field.key
        elif field.field_type == "background" and isinstance(value, dict) and value.get("mode") == "image":
            if value.get("media_asset_id") is not None:
                yield value, "media_asset_id"
        elif field.field_type == "repeater" and isinstance(value, list):
            for row in value:
                yield from section_media_locations(field.repeater_item_fields, row)


def clean_section_schema_patch(definition, raw_patch: dict, current_settings: dict) -> dict:
    """R4-only Strangler bridge: schema-clean the patch first, merge it into
    ``current_settings``, then run the result through the section's own
    existing ``validate_settings`` — which stays the sole authority (see
    the architecture spec, Part V). Never called from R3, which keeps
    posting straight to ``definition.validate_settings`` unchanged."""
    if definition.settings_schema is None:
        raise SettingsSchemaError("Section is not schema-enabled")

    normalize = getattr(definition, "normalize_patch", None)
    if normalize is not None:
        raw_patch = normalize(raw_patch, current_settings)
    merged = clean_schema_patch(definition.settings_schema, raw_patch, current_settings)
    # Legacy-settings compatibility (one generic rule): design properties the section stored while its capabilities
    # still granted them are DORMANT after a capability change — carried through every write untouched, never a reason
    # to reject an unrelated edit. Newly submitted unsupported properties are still rejected by the section validator.
    # V5-RESIZE: the canvas-only size keys (set by the drag handles, not offered in the Inspector) travel the same way, so an Inspector
    # edit can never silently drop a manual size.
    from . import design_block

    dormant = design_block.dormant_design_keys(
        (current_settings or {}).get("design"), design_block.properties_for_capabilities(definition.capabilities),
    )
    if dormant and "design" in merged:
        merged = {**merged, "design": design_block.split_resubmitted_dormant(merged["design"], dormant)}
    validated = definition.validate_settings(merged)
    if dormant:
        validated = {**validated, "design": design_block.restore_dormant(validated.get("design"), dormant)}
    # Phase 1 (Task 6) — stamp the internal explicit-local-variant marker only
    # when this patch genuinely targets the section's registered variant key.
    # Applied AFTER validation (the marker is intentionally outside the
    # client-writable ``appearance_overrides`` contract), so a client can never
    # set it directly and a non-variant patch never sets it. Any caller that
    # routes section-settings edits through this bridge (the R4 mutation
    # service today) inherits the behavior without owning the rule.
    return mark_explicit_variant_override(
        settings=validated,
        variant_setting_key=getattr(definition, "variant_setting_key", None),
        patch=raw_patch,
    )


#: Phase 1 (Task 6) — the internal explicit-local-variant marker key. It lives
#: inside the existing ``appearance_overrides`` block but is deliberately NOT a
#: member of the client-writable ``appearance_overrides`` contract
#: (``validate_appearance_overrides`` still rejects it as an unknown key). The
#: trusted server-side settings paths stamp it AFTER validation, so a client
#: can never manufacture explicit-local intent by supplying it directly.
VARIANT_EXPLICIT_OVERRIDE_KEY = "variant_explicit"


def mark_explicit_variant_override(
    *,
    settings: dict,
    variant_setting_key: str | None,
    patch: dict,
) -> dict:
    """Return ``settings`` with the internal explicit-local-variant marker set
    IFF ``patch`` genuinely targets the section's registered
    ``variant_setting_key``.

    Phase 1 (Task 6): a title/source/typography/content-only patch (one that
    does not include the variant key) is returned unchanged, so a historical
    section keeps its current inherited/global behavior until the merchant
    actually changes its local variant. Never mutates the inputs. Must be
    called on ALREADY-VALIDATED settings (it does not re-run schema validation,
    and the marker is intentionally outside the client-writable contract).
    """
    if not variant_setting_key or variant_setting_key not in patch:
        return settings

    from copy import deepcopy

    updated = deepcopy(settings)
    overrides = dict(updated.get("appearance_overrides") or {})
    overrides[VARIANT_EXPLICIT_OVERRIDE_KEY] = True
    updated["appearance_overrides"] = overrides
    return updated


#: Phase 4 (Task 6, Group F) — the internal explicit-local-card-style marker,
#: exactly the same mechanism/contract as ``VARIANT_EXPLICIT_OVERRIDE_KEY``
#: above (lives inside ``appearance_overrides``, rejected by
#: ``validate_appearance_overrides`` as an unknown key, stamped only by the
#: trusted server-side path AFTER validation on a genuine change). A
#: separate key from ``variant_explicit`` because the two axes are
#: independent: a section may have an explicit local variant, an explicit
#: local card style, both, or neither.
CARD_STYLE_EXPLICIT_OVERRIDE_KEY = "card_style_explicit"


def mark_explicit_card_style_override(*, settings: dict) -> dict:
    """Return ``settings`` with the internal explicit-local-card-style marker
    set. The caller must have already confirmed the change is genuine (the
    cleaned ``card.card_style`` differs from the previously stored value —
    the legacy card-settings form always submits ``card_style`` on every
    POST, so presence alone is not intent, exactly the same rule
    ``mark_explicit_variant_override``'s caller applies for the variant key).
    Never mutates ``settings``."""
    from copy import deepcopy

    updated = deepcopy(settings)
    overrides = dict(updated.get("appearance_overrides") or {})
    overrides[CARD_STYLE_EXPLICIT_OVERRIDE_KEY] = True
    updated["appearance_overrides"] = overrides
    return updated


def _comparable(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


def compute_field_visibility(fields, values: dict) -> dict:
    """``{field key: visible}`` for the CURRENT ``values``. A hidden controlling field is dormant (contributes ``None``),
    so a stale value of a control that is not on screen can never steer another control's visibility; a rule may name a
    field declared later in the schema (resolved on demand). Mirrors the live evaluation in ``r4_editor.js``."""
    by_key = {field.key: field for field in fields}
    visibility: dict = {}
    effective: dict = {}

    def resolve(key, trail=()):
        if key in visibility:
            return
        field = by_key.get(key)
        if field is None or key in trail:  # unknown key / cyclic rule: treated as having no value
            effective[key] = None
            return
        for controlling, _allowed in field.visible_when:
            resolve(controlling, trail + (key,))
        visible = all(_comparable(effective.get(c)) in allowed for c, allowed in field.visible_when)
        visibility[key] = visible
        effective[key] = (values[key] if key in values else field.default) if visible else None

    for field in fields:
        resolve(field.key)
    return {field.key: visibility[field.key] for field in fields}


def visible_when_json(field: SettingsField) -> str:
    """The rule as the JSON the Inspector JS re-evaluates live (empty string when the field is unconditional)."""
    import json

    if not field.visible_when:
        return ""
    return json.dumps({key: list(values) for key, values in field.visible_when}, ensure_ascii=False, separators=(",", ":"))
