"""Approved RastiSi icon lookup and rendering for Django and browser consumers."""

import json
import re
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.utils.html import escape
from django.utils.safestring import mark_safe

ASSET_DIR = "rastisi/icons/v3"
_REGISTRY = json.loads(Path(__file__).with_name("premium_icon_registry.json").read_text(encoding="utf-8"))
CANONICAL_IDS = frozenset(_REGISTRY["canonical"])
_PRESENTATION_SELECTORS = "\ufe0e\ufe0f"
_EMOJI = {token.rstrip(_PRESENTATION_SELECTORS): canonical for token, canonical in _REGISTRY["emoji"].items()}
FALLBACK = "RS-0102"
_SVG_ID = re.compile(r'(?<=id=")[\w-]+|(?<=url\(#)[\w-]+')
_WISHLIST_STATES = {"outline": "RS-0445-outline", "filled": "RS-0445-filled"}


def resolve_icon(value, *, namespace="", state=""):
    """Resolve a whole icon field, including original IDs and scoped legacy keys."""
    if not isinstance(value, str):
        return None
    if value in CANONICAL_IDS:
        return value
    if value == "RS-0445":
        return _WISHLIST_STATES.get(state or "outline")
    return (
        _REGISTRY["aliases"].get(value)
        or _EMOJI.get(value.rstrip(_PRESENTATION_SELECTORS))
        or _REGISTRY["legacy"].get(namespace, {}).get(value)
    )


def icon_url(value, *, namespace="", state="", fallback=FALLBACK):
    canonical = resolve_icon(value, namespace=namespace, state=state) or resolve_icon(fallback)
    return static(f"{ASSET_DIR}/{canonical}.svg") if canonical else ""


@lru_cache(maxsize=len(CANONICAL_IDS))
def _source(canonical):
    # Only a registered ID can reach this path. The repository-owned assets
    # are checked by the SVG allowlist regression test.
    path = finders.find(f"{ASSET_DIR}/{canonical}.svg")
    return Path(path).read_text(encoding="utf-8").strip()


def render_icon(value, *, namespace="", state="", css_class="", fallback=FALLBACK):
    canonical = resolve_icon(value, namespace=namespace, state=state) or resolve_icon(fallback)
    if canonical is None:
        return ""
    source = _source(canonical)
    if _SVG_ID.search(source):
        prefix = f"rs-{uuid4().hex}-"
        source = _SVG_ID.sub(lambda match: prefix + match[0], source)
    attrs = f'aria-hidden="true" focusable="false" class="{escape(css_class)}" data-premium-icon="{canonical}" width="1em" height="1em"'
    return mark_safe(source.replace("<svg ", f"<svg {attrs} ", 1))
