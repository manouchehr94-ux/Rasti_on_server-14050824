"""Deterministic, strictly fail-closed risk classifier for RastiSi CI/CD.

Classifies a verified Git diff (base -> head) into one of six ordered profiles:
  DOCS_ONLY < TEXT_ONLY < UI_ONLY < SCOPED_FAST < STANDARD < FULL

Security invariants (conservative initial allowlist):
  * Evaluates the COMPLETE diff (--no-renames so both old and new paths are checked).
  * Analyzes BOTH old and new file contents where required.
  * Arbitrary JavaScript changes ALWAYS escalate to FULL.
  * Arbitrary Django template logic/conditional/form/structure changes ALWAYS escalate to FULL.
  * CSS UI_ONLY forbids security/approval/alert selectors, hiding/deceptive properties,
    and external/resource/escape syntax.
  * Operations Center templates default to FULL; ONLY explicitly reviewed literal text
    regions on release_history.html (pagehead h1/p.pa-sub, cardhead h2) qualify for TEXT_ONLY.
  * Python SCOPED_FAST builds a strict AST reverse-dependency graph across apps/ AND shop_core/,
    resolves relative imports, fails closed on any parse/read error or dynamic import, and
    escalates any auth/permission/CSRF/tenant/grant/owner/payment/checkout/sensitive-data code.
  * Always returns FULL on release/candidate runs, nightly schedules, force_full, or any
    policy/workflow/deploy/dependency/unknown path.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Callable, Iterable

PROFILE_ORDER = ("DOCS_ONLY", "TEXT_ONLY", "UI_ONLY", "SCOPED_FAST", "STANDARD", "FULL")
PROFILE_TO_ROUTE = {
    "DOCS_ONLY": "docs",
    "TEXT_ONLY": "text_only",
    "UI_ONLY": "ui_only",
    "SCOPED_FAST": "scoped_fast",
    "STANDARD": "standard",
    "FULL": "full",
}
ROUTE_TO_PROFILE = {v: k for k, v in PROFILE_TO_ROUTE.items()}

DOC_PATHS = frozenset({
    "AGENTS.md",
    "README.md",
    "docs/DEVELOPMENT_WORKFLOW.md",
    "docs/PROJECT_STATUS.md",
    "docs/RELEASE_WORKFLOW.md",
})

POLICY_PREFIXES = (".github/", "tools/ci/", "tools/qa/", "deploy/")
POLICY_NAMES = frozenset({"AGENTS.md", "requirements.txt", "requirements.lock", "pyproject.toml", "manage.py"})

SENSITIVE_APPS = frozenset({
    "billing",
    "subscriptions",
    "orders",
    "sms",
    "portal",
    "core",
    "ops_center",
})

SCOPED_ELIGIBLE_APPS = frozenset({
    "catalog",
    "customers",
    "stores",
    "cart",
    "dashboard",
    "content",
    "blog",
    "engagement",
    "notifications",
    "storefront_builder",
})

SENSITIVE_PATH_PATTERNS = (
    re.compile(r"(^|/)migrations(/|$)"),
    re.compile(r"(^|/)models(\.py|/)"),
    re.compile(r"(^|/)permissions\.py$"),
    re.compile(r"(^|/)middleware[^/]*\.py$"),
    re.compile(r"(^|/)settings[^/]*\.py$"),
    re.compile(r"(^|/)urls[^/]*\.py$"),
    re.compile(r"(^|/)admin\.py$"),
    re.compile(r"(^|/)signals\.py$"),
    re.compile(
        r"(^|/)[^/]*(auth|csrf|security|payment|refund|billing|subscription|checkout|order|signer|owner|otp|webauthn|tenant|isolation|import|export|grant)[^/]*\.(py|js|css|html)$",
        re.I,
    ),
)

OPS_RELEASE_HISTORY_TEMPLATE = "apps/ops_center/templates/ops_center/release_history.html"
OPS_RELEASE_HISTORY_TESTS = (
    "apps.ops_center.tests.OpsAccessControlMatrixTests",
    "apps.ops_center.tests.OpsCenterSecurityRegressionTests",
    "apps.ops_center.tests.OwnerSshApprovalIntegrationTests",
)

FORBIDDEN_TEXT_PARENT_TAGS = frozenset({
    "form", "button", "a", "input", "select", "textarea", "label",
    "script", "style", "option", "iframe", "object", "embed", "svg",
    "noscript", "template", "table", "thead", "tbody", "tr", "td",
})

FORBIDDEN_TEXT_ANCESTOR_ATTR_PREFIXES = ("data-", "hx-", "on")
FORBIDDEN_TEXT_ANCESTOR_ATTRS = frozenset({"action", "href", "role"})
FORBIDDEN_TEXT_ANCESTOR_CLASSES = frozenset({
    "pa-alert",
    "pa-alert-info",
    "pa-alert-error",
    "pa-alert-warn",
    "pa-danger",
    "pa-ops-checkbox",
    "pa-ops-target-card",
    "pa-ops-actions",
})

VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

# Conservative CSS guards: forbid resource/escape syntax, hiding/deceptive properties,
# and any selector referencing alerts, approvals, confirmations, or ops/auth controls.
UNSAFE_CSS_RE = re.compile(
    r"\\|@import|\b(?:url|image(?:-set)?|src|expression)\s*\(|javascript:",
    re.I,
)
DECEPTIVE_CSS_PROP_RE = re.compile(
    r"\b(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*!|\s*})"
    r"|pointer-events\s*:\s*none|position\s*:\s*fixed|z-index\s*:|content\s*:)",
    re.I,
)
SENSITIVE_CSS_SELECTOR_RE = re.compile(
    r"(?:pa-alert|pa-danger|pa-ops|data-ops|confirm|warning|alert|error|csrf|auth|otp|webauthn|rollback|approval|owner|modal|banner)",
    re.I,
)

# Sensitive Python primitives that always escalate to FULL
SENSITIVE_PYTHON_TOKENS_RE = re.compile(
    r"\b(?:select_for_update|csrf_exempt|csrf_protect|login_required|permission_required|"
    r"user_passes_test|has_perm|has_perms|has_module_perms|require_ops_role|is_superuser|is_staff|owner_grant|signed_grant|owner_signer|webauthn|TimestampSigner|compare_digest|"
    r"issue_code|verify_otp|check_password|set_password|authenticate|"
    r"payment|refund|billing|subscription|checkout|__import__|importlib)\b",
    re.I,
)
SENSITIVE_PYTHON_CALL_ATTRS = frozenset({
    "select_for_update",
    "raw",
    "extra",
    "execute",
    "executemany",
    "import_module",
})
DYNAMIC_CALL_NAMES = frozenset({"__import__", "exec", "eval", "compile"})

TEMPLATE_TOKEN_RE = re.compile(
    r"(?P<RAW_BLOCK><(?P<raw_tag>script|style)\b[^>]*>.*?</(?P=raw_tag)\s*>)"
    r"|(?P<DJANGO_COMMENT>\{#.*?#\})"
    r"|(?P<DJANGO_TAG>\{%.*?%\})"
    r"|(?P<DJANGO_VAR>\{\{.*?\}\})"
    r"|(?P<HTML_COMMENT><!--.*?-->)"
    r"|(?P<HTML_TAG></?[A-Za-z][A-Za-z0-9:-]*(?:\s+(?:[^<>\"']|\"[^\"]*\"|'[^']*')*)?\s*/?>)",
    re.S | re.I,
)
ATTR_RE = re.compile(
    r"([A-Za-z_:][A-Za-z0-9_.:-]*)(?:\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'=<>`]+)))?"
)
UNSAFE_TEXT_SUBSTRINGS = ("<", ">", "{{", "{%", "{#", "}}", "%}", "#}", "javascript:")


@dataclass(frozen=True)
class ClassificationResult:
    profile: str
    route: str
    reason: str
    reasons: tuple[str, ...]
    changed_paths: tuple[str, ...]
    selected_labels: tuple[str, ...] = ()
    affected_apps: tuple[str, ...] = ()
    min_tests: int = 1
    run_browser_checks: bool = False
    policy_version: str = "2.1"

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "route": self.route,
            "reason": self.reason,
            "reasons": list(self.reasons),
            "changed_paths": list(self.changed_paths),
            "selected_labels": list(self.selected_labels),
            "affected_apps": list(self.affected_apps),
            "min_tests": self.min_tests,
            "run_browser_checks": self.run_browser_checks,
            "policy_version": self.policy_version,
        }


def _rank(profile: str) -> int:
    return PROFILE_ORDER.index(profile)


def _max_profile(a: str, b: str) -> str:
    return a if _rank(a) >= _rank(b) else b


def _parse_html_tag(raw: str) -> tuple[str, bool, bool, dict[str, str]]:
    inner = raw.strip()
    is_closing = inner.startswith("</")
    is_self_closing = inner.endswith("/>")
    body = inner[2:-1] if is_closing else inner[1:-2 if is_self_closing else -1]
    body = body.strip()
    parts = body.split(None, 1)
    tag_name = parts[0].lower() if parts else ""
    attrs: dict[str, str] = {}
    if not is_closing and len(parts) > 1:
        for m in ATTR_RE.finditer(parts[1]):
            k = m.group(1).lower()
            v = m.group(2) if m.group(2) is not None else (
                m.group(3) if m.group(3) is not None else (m.group(4) or "")
            )
            attrs[k] = v
    return tag_name, is_closing, is_self_closing, attrs


def _tokenize_template(source: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    for match in TEMPLATE_TOKEN_RE.finditer(source):
        if match.start() > pos:
            tokens.append(("TEXT", source[pos:match.start()]))
        kind = match.lastgroup or "UNKNOWN"
        tokens.append((kind, match.group(0)))
        pos = match.end()
    if pos < len(source):
        tokens.append(("TEXT", source[pos:]))
    return tokens


def _is_reviewed_ops_history_text_region(stack: list[tuple[str, dict[str, str]]]) -> bool:
    """Only explicitly reviewed literal heading/subtitle regions on release_history.html qualify:
      1. <h1> inside <div class="pa-pagehead"> -> <div> -> <h1>
      2. <p class="pa-sub"> inside <div class="pa-pagehead"> -> <div> -> <p class="pa-sub">
      3. <h2> inside <div class="pa-cardhead"> -> <h2>
    """
    if not stack:
        return False
    leaf_tag, leaf_attrs = stack[-1]
    leaf_classes = set(leaf_attrs.get("class", "").split())
    ancestor_classes = [set(attrs.get("class", "").split()) for _, attrs in stack[:-1]]
    if leaf_tag == "h1" and any("pa-pagehead" in cls for cls in ancestor_classes):
        return True
    if leaf_tag == "p" and "pa-sub" in leaf_classes and any("pa-pagehead" in cls for cls in ancestor_classes):
        return True
    if leaf_tag == "h2" and len(stack) >= 2 and "pa-cardhead" in set(stack[-2][1].get("class", "").split()):
        return True
    return False


def verify_template_text_only(old_source: str, new_source: str, *, path: str) -> tuple[bool, str]:
    """Deterministically prove that only harmless literal text nodes changed in a Django template."""
    if old_source == new_source:
        return False, "no template content change detected"
    old_tokens = _tokenize_template(old_source)
    new_tokens = _tokenize_template(new_source)

    old_skeleton = [t if t[0] != "TEXT" else ("TEXT", "") for t in old_tokens]
    new_skeleton = [t if t[0] != "TEXT" else ("TEXT", "") for t in new_tokens]
    if old_skeleton != new_skeleton:
        return False, "template structure, Django tag/expression, attribute, or script/style changed"

    is_ops_history = path == OPS_RELEASE_HISTORY_TEMPLATE
    stack: list[tuple[str, dict[str, str]]] = []
    changed_text_count = 0

    for (kind, old_val), (_, new_val) in zip(old_tokens, new_tokens, strict=True):
        if kind == "HTML_TAG":
            tag_name, is_closing, is_self_closing, attrs = _parse_html_tag(old_val)
            if is_closing:
                for idx in range(len(stack) - 1, -1, -1):
                    if stack[idx][0] == tag_name:
                        del stack[idx:]
                        break
            elif not is_self_closing and tag_name not in VOID_HTML_TAGS:
                stack.append((tag_name, attrs))
        elif kind == "TEXT" and old_val != new_val:
            changed_text_count += 1
            for bad in UNSAFE_TEXT_SUBSTRINGS:
                if bad in new_val:
                    return False, f"changed text contains unsafe syntax {bad!r}"
            for anc_tag, anc_attrs in stack:
                if anc_tag in FORBIDDEN_TEXT_PARENT_TAGS:
                    return False, f"changed text is inside forbidden element <{anc_tag}>"
                for attr_name in anc_attrs:
                    if attr_name in FORBIDDEN_TEXT_ANCESTOR_ATTRS or attr_name.startswith(FORBIDDEN_TEXT_ANCESTOR_ATTR_PREFIXES):
                        return False, f"changed text is inside element with sensitive attribute {attr_name}"
                classes = set(anc_attrs.get("class", "").split())
                hit = classes & FORBIDDEN_TEXT_ANCESTOR_CLASSES
                if hit:
                    return False, f"changed text is inside security/approval class {sorted(hit)[0]!r}"
            if is_ops_history and not _is_reviewed_ops_history_text_region(stack):
                return False, "changed text on release_history.html is outside explicitly reviewed heading/subtitle regions"

    if changed_text_count == 0:
        return False, "no changed literal text nodes verified"
    return True, f"verified {changed_text_count} harmless literal text node(s) with identical template skeleton"


ALLOWED_UI_ONLY_CSS_PROPS = frozenset({
    "color",
    "background-color",
    "background",
    "border",
    "border-color",
    "border-width",
    "border-style",
    "border-radius",
    "border-top",
    "border-right",
    "border-bottom",
    "border-left",
    "border-top-color",
    "border-right-color",
    "border-bottom-color",
    "border-left-color",
    "outline-color",
    "accent-color",
    "padding",
    "padding-top",
    "padding-right",
    "padding-bottom",
    "padding-left",
    "margin",
    "margin-top",
    "margin-right",
    "margin-bottom",
    "margin-left",
    "gap",
    "row-gap",
    "column-gap",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "line-height",
    "letter-spacing",
    "text-align",
    "text-decoration",
    "text-transform",
})

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_CSS_DYNAMIC_FUNC_RE = re.compile(r"\b(var|calc|env|attr|min|max|clamp|color-mix|linear-gradient|radial-gradient|conic-gradient)\s*\(", re.I)
_CSS_NEGATIVE_NUM_RE = re.compile(r"(?:^|[\s,(])-\d*(?:\.\d+)?")
_CSS_LENGTH_TOKEN_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(px|rem|em|pt|%)?$", re.I)
_CSS_SAFE_FONT_KEYWORDS = frozenset({"small", "medium", "large", "x-large", "xx-large"})
_CSS_LINE_HEIGHT_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(px|rem|em|%)?$", re.I)
_CSS_SAFE_CLASS_SELECTOR_RE = re.compile(
    r"^\.[A-Za-z_][A-Za-z0-9_-]*(?:\s+\.[A-Za-z_][A-Za-z0-9_-]*)*$"
)
_CSS_SAFE_COLOR_PROPS = frozenset({
    "color", "background-color", "background", "border-color",
    "border-top-color", "border-right-color", "border-bottom-color", "border-left-color",
    "outline-color", "accent-color",
})
_CSS_BORDER_SHORTHAND_PROPS = frozenset({
    "border", "border-top", "border-right", "border-bottom", "border-left",
})
_CSS_BORDER_STYLES = frozenset({
    "none", "solid", "dashed", "dotted", "double", "groove", "ridge", "inset", "outset",
})
_CSS_SPACING_PROPS = frozenset({
    "padding", "padding-top", "padding-right", "padding-bottom", "padding-left",
    "margin", "margin-top", "margin-right", "margin-bottom", "margin-left",
    "gap", "row-gap", "column-gap",
})
_CSS_NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "blue": (0, 0, 255),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "silver": (192, 192, 192),
    "maroon": (128, 0, 0),
    "olive": (128, 128, 0),
    "navy": (0, 0, 128),
    "teal": (0, 128, 128),
    "purple": (128, 0, 128),
    "orange": (255, 165, 0),
    "yellow": (255, 255, 0),
    "cyan": (0, 255, 255),
    "magenta": (255, 0, 255),
    "darkgray": (169, 169, 169),
    "darkgrey": (169, 169, 169),
    "lightgray": (211, 211, 211),
    "lightgrey": (211, 211, 211),
    "whitesmoke": (245, 245, 245),
    "snow": (255, 250, 250),
    "ivory": (255, 255, 240),
    "dimgray": (105, 105, 105),
    "dimgrey": (105, 105, 105),
    "slategray": (112, 128, 144),
    "slategrey": (112, 128, 144),
    "darkslategray": (47, 79, 79),
    "darkslategrey": (47, 79, 79),
    "midnightblue": (25, 25, 112),
    "crimson": (220, 20, 60),
    "forestgreen": (34, 139, 34),
    "royalblue": (65, 105, 225),
    "steelblue": (70, 130, 180),
}
_CSS_HEX_COLOR_RE = re.compile(r"^#([0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})$", re.I)
_CSS_RGB_FUNC_RE = re.compile(
    r"^rgba?\(\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)(?:\s*[,/]\s*([0-9.]+%?))?\s*\)$",
    re.I,
)
_CSS_HSL_FUNC_RE = re.compile(
    r"^hsla?\(\s*([0-9.]+)(?:deg)?\s*[,\s]\s*([0-9.]+)%\s*[,\s]\s*([0-9.]+)%(?:\s*[,/]\s*([0-9.]+%?))?\s*\)$",
    re.I,
)


def _parse_alpha_value(alpha_token: str) -> float | None:
    tok = alpha_token.strip()
    try:
        if tok.endswith("%"):
            val = float(tok[:-1]) / 100.0
        else:
            val = float(tok)
    except ValueError:
        return None
    if not (0.0 <= val <= 1.0):
        return None
    return val


def _parse_rgb_channel(tok: str) -> int | None:
    t = tok.strip()
    try:
        if t.endswith("%"):
            pct = float(t[:-1])
            if not (0.0 <= pct <= 100.0):
                return None
            return int(round(pct * 2.55))
        val = float(t)
        if not (0.0 <= val <= 255.0):
            return None
        return int(round(val))
    except ValueError:
        return None


def _hsl_to_rgb(h_deg: float, s_pct: float, l_pct: float) -> tuple[int, int, int]:
    h = (h_deg % 360.0) / 360.0
    s = max(0.0, min(1.0, s_pct / 100.0))
    l = max(0.0, min(1.0, l_pct / 100.0))
    if s == 0.0:
        v = int(round(l * 255))
        return (v, v, v)
    q = l * (1 + s) if l < 0.5 else l + s - l * s
    p = 2 * l - q

    def _hue2rgb(t: float) -> float:
        if t < 0:
            t += 1
        if t > 1:
            t -= 1
        if t < 1 / 6:
            return p + (q - p) * 6 * t
        if t < 1 / 2:
            return q
        if t < 2 / 3:
            return p + (q - p) * (2 / 3 - t) * 6
        return p

    return (
        int(round(_hue2rgb(h + 1 / 3) * 255)),
        int(round(_hue2rgb(h) * 255)),
        int(round(_hue2rgb(h - 1 / 3) * 255)),
    )


def _parse_css_color(token: str) -> tuple[int, int, int, float] | None:
    """Strictly parse a static CSS color token into (r, g, b, alpha).

    Returns None for transparent, currentColor, inherit/unset/revert, gradients,
    CSS variables, or any color whose exact rendered value cannot be statically verified.
    """
    low = token.strip().lower()
    if not low:
        return None
    if low in _CSS_NAMED_COLORS:
        r, g, b = _CSS_NAMED_COLORS[low]
        return (r, g, b, 1.0)
    hm = _CSS_HEX_COLOR_RE.match(low)
    if hm:
        hx = hm.group(1)
        if len(hx) == 3:
            return (int(hx[0] * 2, 16), int(hx[1] * 2, 16), int(hx[2] * 2, 16), 1.0)
        if len(hx) == 4:
            return (
                int(hx[0] * 2, 16),
                int(hx[1] * 2, 16),
                int(hx[2] * 2, 16),
                int(hx[3] * 2, 16) / 255.0,
            )
        if len(hx) == 6:
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), 1.0)
        if len(hx) == 8:
            return (
                int(hx[0:2], 16),
                int(hx[2:4], 16),
                int(hx[4:6], 16),
                int(hx[6:8], 16) / 255.0,
            )
    rm = _CSS_RGB_FUNC_RE.match(low)
    if rm:
        r = _parse_rgb_channel(rm.group(1))
        g = _parse_rgb_channel(rm.group(2))
        b = _parse_rgb_channel(rm.group(3))
        if r is None or g is None or b is None:
            return None
        a = 1.0 if rm.group(4) is None else _parse_alpha_value(rm.group(4))
        if a is None:
            return None
        return (r, g, b, a)
    sm = _CSS_HSL_FUNC_RE.match(low)
    if sm:
        try:
            h, s, l = float(sm.group(1)), float(sm.group(2)), float(sm.group(3))
        except ValueError:
            return None
        if not (0.0 <= s <= 100.0 and 0.0 <= l <= 100.0):
            return None
        a = 1.0 if sm.group(4) is None else _parse_alpha_value(sm.group(4))
        if a is None:
            return None
        r, g, b = _hsl_to_rgb(h, s, l)
        return (r, g, b, a)
    return None


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(rgb1)
    l2 = _relative_luminance(rgb2)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def _length_to_px(token: str, *, allow_percent: bool = False, max_percent: float = 100.0) -> tuple[bool, float]:
    """Convert a bounded static CSS length token to approximate px (1rem/em = 16px, 1pt = 4/3px).

    Rejects negative values, viewport/container units (vw, vh, etc.), auto, and unknown units.
    """
    m = _CSS_LENGTH_TOKEN_RE.match(token.strip().lower())
    if not m:
        return False, 0.0
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if num == 0.0 and unit == "":
        return True, 0.0
    if unit == "px":
        return True, num
    if unit in {"rem", "em"}:
        return True, num * 16.0
    if unit == "pt":
        return True, num * (4.0 / 3.0)
    if unit == "%" and allow_percent:
        if 0.0 <= num <= max_percent:
            return True, num
        return False, 0.0
    return False, 0.0


def _validate_css_declaration(prop: str, value: str) -> tuple[bool, str, tuple[int, int, int] | None]:
    """Validate a single CSS declaration against the conservative UI_ONLY allowlist.

    Returns (ok, reason, parsed_rgb_or_None).
    """
    p_name = prop.strip().lower()
    val = value.strip()
    val_low = val.lower()
    if not p_name or not val:
        return False, f"empty CSS property or value ({prop!r}: {value!r})", None
    if p_name not in ALLOWED_UI_ONLY_CSS_PROPS:
        return False, f"CSS property {p_name!r} is not in the conservative UI_ONLY cosmetic allowlist", None
    if "!important" in val_low:
        return False, f"CSS property {p_name!r} uses !important (escalated to FULL)", None
    if _CSS_DYNAMIC_FUNC_RE.search(val):
        return False, f"CSS property {p_name!r} uses dynamic/variable/gradient function (escalated to FULL)", None

    if p_name in _CSS_SAFE_COLOR_PROPS:
        parsed = _parse_css_color(val)
        if parsed is None:
            return False, f"CSS {p_name!r} value {val!r} is not a statically verifiable solid color (escalated to FULL)", None
        r, g, b, a = parsed
        if a < 0.95:
            return False, f"CSS {p_name!r} uses translucent alpha={a:.2f} (escalated to FULL)", None
        return True, "ok", (r, g, b)

    if p_name in _CSS_BORDER_SHORTHAND_PROPS:
        if val_low == "none":
            return True, "ok", None
        tokens = val.split()
        if not (1 <= len(tokens) <= 3):
            return False, f"CSS {p_name!r} shorthand {val!r} cannot be statically verified", None
        saw_width = False
        saw_style = False
        saw_color = False
        for tok in tokens:
            t_low = tok.lower()
            if not saw_style and t_low in _CSS_BORDER_STYLES:
                saw_style = True
                continue
            if not saw_width:
                ok_len, px = _length_to_px(tok)
                if ok_len:
                    if px > 8.0:
                        return False, f"CSS {p_name!r} width {tok!r} exceeds conservative 8px limit (escalated to FULL)", None
                    saw_width = True
                    continue
            if not saw_color:
                parsed = _parse_css_color(tok)
                if parsed is not None:
                    if parsed[3] < 0.95:
                        return False, f"CSS {p_name!r} uses translucent border color {tok!r}", None
                    saw_color = True
                    continue
            return False, f"CSS {p_name!r} contains unverifiable token {tok!r}", None
        return True, "ok", None

    if p_name == "border-width":
        tokens = val.split()
        if not (1 <= len(tokens) <= 4):
            return False, f"CSS border-width {val!r} has invalid token count", None
        for tok in tokens:
            ok_len, px = _length_to_px(tok)
            if not ok_len or px > 8.0:
                return False, f"CSS border-width {tok!r} exceeds conservative 8px limit or uses unsafe unit", None
        return True, "ok", None

    if p_name == "border-style":
        tokens = val_low.split()
        if not (1 <= len(tokens) <= 4) or any(t not in _CSS_BORDER_STYLES for t in tokens):
            return False, f"CSS border-style {val!r} is not statically verifiable", None
        return True, "ok", None

    if p_name == "border-radius":
        tokens = val.split()
        if not (1 <= len(tokens) <= 4):
            return False, f"CSS border-radius {val!r} has invalid token count", None
        for tok in tokens:
            if tok.strip().endswith("%"):
                ok_pct, _ = _length_to_px(tok, allow_percent=True, max_percent=50.0)
                if not ok_pct:
                    return False, f"CSS border-radius {tok!r} exceeds 50% or is invalid", None
            else:
                ok_len, px = _length_to_px(tok)
                if not ok_len or px > 32.0:
                    return False, f"CSS border-radius {tok!r} exceeds conservative 32px limit or uses unsafe unit", None
        return True, "ok", None

    if p_name in _CSS_SPACING_PROPS:
        if _CSS_NEGATIVE_NUM_RE.search(val):
            return False, f"CSS property {p_name!r} uses negative length {val!r}", None
        tokens = val.split()
        max_toks = 4 if p_name in {"margin", "padding"} else (2 if p_name == "gap" else 1)
        if not (1 <= len(tokens) <= max_toks):
            return False, f"CSS {p_name!r} value {val!r} has unexpected token count", None
        for tok in tokens:
            ok_len, px = _length_to_px(tok)
            if not ok_len:
                return False, f"CSS {p_name!r} token {tok!r} uses unsafe or unverifiable unit (escalated to FULL)", None
            if px > 64.0:
                return False, f"CSS {p_name!r} token {tok!r} exceeds conservative 64px bound (off-screen displacement risk)", None
        return True, "ok", None

    if p_name == "letter-spacing":
        if val_low == "normal":
            return True, "ok", None
        if _CSS_NEGATIVE_NUM_RE.search(val):
            return False, f"CSS letter-spacing uses negative length {val!r}", None
        ok_len, px = _length_to_px(val)
        if not ok_len or px > 4.0:
            return False, f"CSS letter-spacing {val!r} exceeds conservative 4px bound or uses unsafe unit", None
        return True, "ok", None

    if p_name == "font-size":
        if val_low not in _CSS_SAFE_FONT_KEYWORDS:
            fm = _CSS_LENGTH_TOKEN_RE.match(val_low)
            if not fm or not fm.group(2):
                return False, f"CSS font-size {val!r} is not a statically verified readable size", None
            num, unit = float(fm.group(1)), fm.group(2)
            bounds = {
                "px": (10.0, 48.0),
                "rem": (0.625, 3.0),
                "em": (0.625, 3.0),
                "pt": (7.5, 36.0),
                "%": (62.5, 300.0),
            }
            if unit not in bounds:
                return False, f"CSS font-size {val!r} uses unsafe unit {unit!r}", None
            lo, hi = bounds[unit]
            if not (lo <= num <= hi):
                return False, f"CSS font-size {val!r} is outside conservative readable range ({lo}{unit}..{hi}{unit})", None
        return True, "ok", None

    if p_name == "line-height":
        if val_low != "normal":
            lm = _CSS_LINE_HEIGHT_RE.match(val_low)
            if not lm:
                return False, f"CSS line-height {val!r} is not statically verifiable", None
            num, unit = float(lm.group(1)), lm.group(2) or ""
            bounds = {
                "": (0.8, 3.0),
                "px": (10.0, 72.0),
                "rem": (0.8, 4.5),
                "em": (0.8, 4.5),
                "%": (80.0, 300.0),
            }
            lo, hi = bounds[unit]
            if not (lo <= num <= hi):
                return False, f"CSS line-height {val!r} is outside conservative readable range", None
        return True, "ok", None

    return True, "ok", None


def _validate_css_selector(selector: str, label: str) -> tuple[bool, str, tuple[str, ...]]:
    """Require strictly scoped simple class selectors without security, global, or interactive targets."""
    parts = [p.strip() for p in selector.split(",")]
    if not parts or any(not p for p in parts):
        return False, f"{label} CSS contains malformed selector {selector!r}", ()
    normalized: list[str] = []
    for part in parts:
        if SENSITIVE_CSS_SELECTOR_RE.search(part):
            return False, f"{label} CSS references security, alert, approval, or modal selector ({part!r})", ()
        if not _CSS_SAFE_CLASS_SELECTOR_RE.match(part):
            return False, (
                f"{label} CSS selector {part!r} is not a simple scoped class selector "
                "(global, element, pseudo, or attribute selectors escalate to FULL)"
            ), ()
        normalized.append(" ".join(part.split()))
    return True, "ok", tuple(normalized)


def _parse_and_validate_css_ruleset(blob: str, label: str) -> tuple[bool, str]:
    """Parse flat CSS rulesets and verify selectors, bounded values, and foreground/background contrast."""
    stripped = _CSS_COMMENT_RE.sub("", blob)
    if "/*" in stripped or "*/" in stripped:
        return False, f"{label} CSS contains unclosed comment"
    if "@" in stripped:
        return False, f"{label} CSS contains @-rule not allowed under conservative UI_ONLY"

    pos = 0
    length = len(stripped)
    ruleset_count = 0
    seen_selectors: set[str] = set()

    while pos < length:
        while pos < length and stripped[pos].isspace():
            pos += 1
        if pos >= length:
            break
        brace_open = stripped.find("{", pos)
        if brace_open == -1:
            return False, f"{label} CSS contains unparseable trailing syntax outside ruleset"
        selector = stripped[pos:brace_open].strip()
        if not selector or "}" in selector:
            return False, f"{label} CSS contains malformed selector {selector!r}"
        sel_ok, sel_msg, norm_selectors = _validate_css_selector(selector, label)
        if not sel_ok:
            return False, sel_msg
        for ns in norm_selectors:
            if ns in seen_selectors:
                return False, (
                    f"{label} CSS repeats selector {ns!r} across multiple rulesets "
                    "(cross-ruleset property interaction cannot be statically proven; escalated to FULL)"
                )
            seen_selectors.add(ns)

        brace_close = stripped.find("}", brace_open + 1)
        if brace_close == -1:
            return False, f"{label} CSS contains unclosed ruleset block for {selector!r}"
        body = stripped[brace_open + 1 : brace_close]
        if "{" in body:
            return False, f"{label} CSS contains nested block not allowed under UI_ONLY"

        ruleset_count += 1
        seen_props: set[str] = set()
        fg_rgb: tuple[int, int, int] | None = None
        bg_rgb: tuple[int, int, int] | None = None

        for raw_decl in body.split(";"):
            decl = raw_decl.strip()
            if not decl:
                continue
            if ":" not in decl:
                return False, f"{label} CSS contains malformed declaration {decl!r}"
            prop, val = decl.split(":", 1)
            p_name = prop.strip().lower()
            if p_name in seen_props:
                return False, f"{label} CSS duplicates property {p_name!r} in {selector!r} (escalated to FULL)"
            if p_name in {"background", "background-color"} and ({"background", "background-color"} & seen_props):
                return False, f"{label} CSS mixes background and background-color in {selector!r} (escalated to FULL)"
            seen_props.add(p_name)

            ok, reason, parsed_rgb = _validate_css_declaration(prop, val)
            if not ok:
                return False, f"{label} CSS: {reason}"
            if p_name == "color":
                fg_rgb = parsed_rgb
            elif p_name in {"background", "background-color"}:
                bg_rgb = parsed_rgb

        # Contrast & visibility proof: prevent invisible/low-contrast foreground/background combinations.
        if bg_rgb is not None and fg_rgb is None:
            return False, (
                f"{label} CSS sets background color on {selector!r} without an explicit contrasting "
                "foreground color in the same ruleset (escalated to FULL)"
            )
        if fg_rgb is not None and bg_rgb is not None:
            cr = _contrast_ratio(fg_rgb, bg_rgb)
            if cr < 4.5:
                return False, (
                    f"{label} CSS foreground/background contrast ratio {cr:.2f}:1 on {selector!r} "
                    "is below conservative 4.5:1 visibility threshold (escalated to FULL)"
                )
        elif fg_rgb is not None and bg_rgb is None:
            cr_white = _contrast_ratio(fg_rgb, (255, 255, 255))
            if cr_white < 4.5:
                return False, (
                    f"{label} CSS sets light foreground color on {selector!r} without a verified dark "
                    f"background (contrast vs white {cr_white:.2f}:1 < 4.5:1; escalated to FULL)"
                )

        pos = brace_close + 1

    if ruleset_count == 0:
        return False, f"{label} CSS contains no verifiable rulesets"
    return True, "ok"


def verify_css_ui_only(old_source: str, new_source: str) -> tuple[bool, str]:
    """Verify both old and new CSS use ONLY conservatively bounded, contrast-verified cosmetic rules."""
    if old_source == new_source:
        return False, "no CSS content change detected"
    for label, blob in (("old", old_source), ("new", new_source)):
        if UNSAFE_CSS_RE.search(blob):
            return False, f"{label} CSS contains @import, url()/image-set()/src(), expression(), javascript:, or escape sequence"
        if DECEPTIVE_CSS_PROP_RE.search(blob):
            return False, f"{label} CSS contains hiding/overlay/content property not allowed under UI_ONLY"
        if SENSITIVE_CSS_SELECTOR_RE.search(blob):
            return False, f"{label} CSS references security, alert, approval, or modal selector"
        ok, msg = _parse_and_validate_css_ruleset(blob, label)
        if not ok:
            return False, msg
    return True, "verified strictly bounded, contrast-safe cosmetic CSS without hiding, displacement, overlay, or security-selector risk"

def _path_to_module(path: str) -> str | None:
    if not path.endswith(".py"):
        return None
    parts = Path(path).with_suffix("").parts
    if not parts:
        return None
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


def _app_of_path(path: str) -> str | None:
    parts = Path(path).parts
    if len(parts) >= 2 and parts[0] == "apps":
        return parts[1]
    return None


def _is_sensitive_path(path: str) -> bool:
    if path in POLICY_NAMES or path.startswith(POLICY_PREFIXES):
        return True
    if path.startswith("shop_core/"):
        return True
    app = _app_of_path(path)
    if app is None or app in SENSITIVE_APPS:
        return True
    return any(pat.search(path) for pat in SENSITIVE_PATH_PATTERNS)


def _resolve_relative_import(src_mod: str, is_package_init: bool, level: int, module: str | None) -> str | None:
    """Resolve a Python relative import (level >= 1) to an absolute dotted module name."""
    pkg_parts = src_mod.split(".") if is_package_init else src_mod.split(".")[:-1]
    up = level - 1
    if up > len(pkg_parts):
        return None
    base_parts = pkg_parts[: len(pkg_parts) - up] if up > 0 else pkg_parts
    if module:
        return ".".join([*base_parts, module]) if base_parts else module
    return ".".join(base_parts) if base_parts else None


def build_module_reverse_graph(repo_root: Path) -> dict[str, set[str]]:
    """Build a strict static module-level reverse import graph across apps/ AND shop_core/.

    Fails closed by raising ValueError if any non-test, non-migration Python file cannot be
    read or parsed (never silently ignoring dependency graph errors).
    """
    rev: dict[str, set[str]] = {}
    scan_dirs = [repo_root / "apps", repo_root / "shop_core"]
    for scan_dir in scan_dirs:
        if not scan_dir.is_dir():
            continue
        for py_file in sorted(scan_dir.rglob("*.py")):
            if "tests" in py_file.parts or "migrations" in py_file.parts or "__pycache__" in py_file.parts:
                continue
            rel = py_file.relative_to(repo_root).as_posix()
            src_mod = _path_to_module(rel)
            if not src_mod:
                continue
            is_pkg_init = py_file.name == "__init__.py"
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError) as exc:
                raise ValueError(f"dependency graph parse/read failure in {rel}: {exc}") from exc

            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    if node.level and node.level > 0:
                        resolved = _resolve_relative_import(src_mod, is_pkg_init, node.level, node.module)
                        if resolved is None:
                            raise ValueError(f"unresolvable relative import in {rel}")
                        target_mod = resolved
                    else:
                        target_mod = node.module or ""
                    if target_mod.startswith(("apps.", "shop_core")):
                        imported.add(target_mod)
                        for alias in node.names:
                            if alias.name != "*":
                                imported.add(f"{target_mod}.{alias.name}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith(("apps.", "shop_core")):
                            imported.add(alias.name)
            for target in imported:
                rev.setdefault(target, set()).add(src_mod)
    return rev


def compute_module_dependency_closure(
    changed_modules: Iterable[str],
    rev_graph: dict[str, set[str]],
) -> set[str]:
    visited: set[str] = set()
    queue = list(changed_modules)
    while queue:
        mod = queue.pop()
        if mod in visited:
            continue
        visited.add(mod)
        for dep in rev_graph.get(mod, ()):
            if dep not in visited:
                queue.append(dep)
    return visited


def _python_source_touches_sensitive_primitives(source: str, *, label: str) -> tuple[bool, str]:
    """Fail-closed static analysis of a Python file (called on BOTH old and new versions)."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return True, f"{label} Python file could not be parsed: {exc}"

    if SENSITIVE_PYTHON_TOKENS_RE.search(source):
        return True, f"{label} Python source references sensitive security/auth/payment/grant primitive"

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            parts = mod.split(".")
            if len(parts) >= 2 and parts[0] == "apps" and parts[1] in SENSITIVE_APPS:
                return True, f"{label} imports sensitive app {mod}"
            if mod.startswith(("shop_core", "django.contrib.auth", "django.middleware", "django.db.transaction", "importlib")):
                return True, f"{label} imports sensitive module {mod}"
            if any(alias.name == "*" for alias in node.names):
                return True, f"{label} uses wildcard import from {mod}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if len(parts) >= 2 and parts[0] == "apps" and parts[1] in SENSITIVE_APPS:
                    return True, f"{label} imports sensitive app {alias.name}"
                if alias.name.startswith(("shop_core", "importlib")):
                    return True, f"{label} imports sensitive/dynamic module {alias.name}"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in DYNAMIC_CALL_NAMES:
                return True, f"{label} uses dynamic call {node.func.id}()"
            if isinstance(node.func, ast.Attribute) and node.func.attr in SENSITIVE_PYTHON_CALL_ATTRS:
                return True, f"{label} calls sensitive method .{node.func.attr}()"
    return False, ""



def _count_test_methods_in_file(py_path: Path, class_name: str | None = None) -> int:
    """Count concrete def test_* methods in a Python test file (optionally scoped to class_name)."""
    try:
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return -1
    classes = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    if class_name is not None:
        cls = classes.get(class_name)
        if cls is None:
            return 0
        own = sum(
            1
            for item in cls.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_")
        )
        if own > 0:
            return own
        # Check same-module base classes if this class inherits test methods
        for base in cls.bases:
            if isinstance(base, ast.Name) and base.id in classes:
                inherited = sum(
                    1
                    for item in classes[base.id].body
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_")
                )
                if inherited > 0:
                    return inherited
        return 0

    total = 0
    for cls in classes.values():
        total += sum(
            1
            for item in cls.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_")
        )
    return total


def verify_scoped_labels_have_tests(
    selected_labels: Iterable[str],
    repo_root: Path | None,
) -> tuple[bool, str]:
    """Verify every selected scoped label resolves to real test methods in repo_root.

    Fails closed (returns False) whenever coverage cannot be reliably established.
    """
    labels = list(selected_labels)
    if not labels:
        return False, "no scoped test labels selected"
    if repo_root is None:
        return False, "repository root unavailable to verify scoped test coverage"
    root = Path(repo_root)
    if not root.is_dir():
        return False, f"repository root does not exist: {root}"

    discovered_counts: dict[str, int] = {}
    for label in labels:
        parts = [part for part in label.split(".") if part]
        if not parts:
            return False, f"invalid empty scoped label: {label!r}"
        pkg_dir = root.joinpath(*parts)
        mod_file = root.joinpath(*parts[:-1], parts[-1] + ".py") if parts else None

        if pkg_dir.is_dir():
            test_files: list[Path] = []
            if (pkg_dir / "tests.py").is_file():
                test_files.append(pkg_dir / "tests.py")
            tests_dir = pkg_dir / "tests"
            if tests_dir.is_dir():
                for tf in sorted(tests_dir.rglob("test*.py")):
                    if "__pycache__" not in tf.parts and tf.is_file():
                        test_files.append(tf)
            if not test_files:
                return False, f"scoped label '{label}' has no test files under {pkg_dir.relative_to(root)}"
            count = 0
            for tf in test_files:
                c = _count_test_methods_in_file(tf)
                if c < 0:
                    return False, f"could not parse test file {tf.relative_to(root)} for scoped label '{label}'"
                count += c
            if count <= 0:
                return False, f"scoped label '{label}' has zero discoverable test methods"
            discovered_counts[label] = count
        elif mod_file is not None and mod_file.is_file():
            count = _count_test_methods_in_file(mod_file)
            if count < 0:
                return False, f"could not parse test module {mod_file.relative_to(root)}"
            if count <= 0:
                return False, f"scoped test module '{label}' has zero discoverable test methods"
            discovered_counts[label] = count
        elif len(parts) >= 2 and root.joinpath(*parts[:-2], parts[-2] + ".py").is_file():
            parent_mod = root.joinpath(*parts[:-2], parts[-2] + ".py")
            count = _count_test_methods_in_file(parent_mod, class_name=parts[-1])
            if count < 0:
                return False, f"could not parse test module {parent_mod.relative_to(root)}"
            if count <= 0:
                return False, f"scoped test class '{label}' not found or has zero test methods"
            discovered_counts[label] = count
        else:
            return False, f"scoped test label '{label}' could not be resolved in repository"

    summary = ", ".join(f"{k}>={v}" for k, v in sorted(discovered_counts.items()))
    return True, f"verified suite-specific test coverage ({summary})"


def classify_changes(
    changes: tuple,
    *,
    read_blob: Callable[[str, str], str],
    base_sha: str,
    head_sha: str,
    repo_root: Path,
    event: str = "pull_request",
    base_ref: str = "main",
    release: bool = False,
    require_rehearsal: bool = False,
    force_full: bool = False,
    rev_graph: dict[str, set[str]] | None = None,
) -> ClassificationResult:
    """Classify a verified set of Change(status, path, old_mode, new_mode) objects."""
    changed_paths = tuple(sorted({c.path for c in changes}))

    def _full(reason: str, reasons: list[str] | None = None) -> ClassificationResult:
        return ClassificationResult(
            profile="FULL",
            route="full",
            reason=reason,
            reasons=tuple(reasons or [reason]),
            changed_paths=changed_paths,
        )

    if force_full:
        return _full("explicit force_full requested")
    if release or require_rehearsal:
        return _full("exact-commit release or mandatory rehearsal requires FULL")
    if event not in {"pull_request", "push"}:
        return _full(f"event {event!r} requires FULL (nightly/manual/unsupported)")
    if base_ref != "main":
        return _full(f"base branch {base_ref!r} is not main; FULL required")
    if not changes:
        return _full("empty or ambiguous change set")

    allowed_modes = {("A", "000000", "100644"), ("M", "100644", "100644"), ("D", "100644", "000000")}
    if any((c.status, c.old_mode, c.new_mode) not in allowed_modes for c in changes):
        return _full("file mode or Git status outside regular file policy")

    for c in changes:
        if c.path in POLICY_NAMES or c.path.startswith(POLICY_PREFIXES):
            if c.path == "AGENTS.md" and all(ch.path in DOC_PATHS for ch in changes):
                continue
            return _full(f"policy/workflow/deploy/dependency boundary changed: {c.path}")

    if all(c.path in DOC_PATHS for c in changes):
        return ClassificationResult(
            profile="DOCS_ONLY",
            route="docs",
            reason="verified Git diff contains allowlisted Markdown documentation only",
            reasons=("all changed paths are in DOC_PATHS",),
            changed_paths=changed_paths,
            min_tests=0,
        )

    # Deletions of any sensitive or non-scoped file -> FULL
    for c in changes:
        if c.status == "D":
            if _is_sensitive_path(c.path) or _app_of_path(c.path) not in SCOPED_ELIGIBLE_APPS:
                return _full(f"deletion of sensitive or non-scoped path: {c.path}")

    overall_profile = "TEXT_ONLY"
    reasons: list[str] = []
    selected_labels: set[str] = set()
    affected_apps: set[str] = set()
    run_browser = False
    lazy_rev_graph = rev_graph

    for c in changes:
        path = c.path
        app = _app_of_path(path)

        # Special allowlisted approval screen (release_history.html): ONLY reviewed heading/subtitle regions
        if path == OPS_RELEASE_HISTORY_TEMPLATE:
            if c.status != "M":
                return _full("non-modification change on release_history.html requires FULL")
            try:
                old_text = read_blob(base_sha, path)
                new_text = read_blob(head_sha, path)
            except Exception:
                return _full("could not read base/head content for release_history.html")
            ok, msg = verify_template_text_only(old_text, new_text, path=path)
            if not ok:
                return _full(f"release_history.html failed TEXT_ONLY structural proof: {msg}")
            overall_profile = _max_profile(overall_profile, "TEXT_ONLY")
            reasons.append(f"{path}: {msg}")
            selected_labels.update(OPS_RELEASE_HISTORY_TESTS)
            affected_apps.add("ops_center")
            continue

        if _is_sensitive_path(path):
            return _full(f"sensitive path modified: {path}")

        if app not in SCOPED_ELIGIBLE_APPS:
            return _full(f"unknown or non-scoped path: {path}")

        affected_apps.add(app)

        # Django HTML templates: ONLY proven TEXT_ONLY qualifies; any logic/form/structure change -> FULL
        if path.endswith(".html"):
            if c.status != "M":
                return _full(f"{path}: added or deleted template requires FULL")
            try:
                old_text = read_blob(base_sha, path)
                new_text = read_blob(head_sha, path)
            except Exception:
                return _full(f"could not read base/head content for {path}")
            ok, msg = verify_template_text_only(old_text, new_text, path=path)
            if not ok:
                return _full(f"{path}: non-text template logic/structure/form change requires FULL ({msg})")
            overall_profile = _max_profile(overall_profile, "TEXT_ONLY")
            reasons.append(f"{path}: {msg}")
            selected_labels.add(f"apps.{app}")
            continue

        # CSS: strictly cosmetic changes only (inspect BOTH old and new)
        if path.endswith(".css"):
            if c.status != "M":
                return _full(f"{path}: added or deleted CSS requires FULL")
            try:
                old_css = read_blob(base_sha, path)
                new_css = read_blob(head_sha, path)
            except Exception:
                return _full(f"could not read base/head CSS content for {path}")
            ok, msg = verify_css_ui_only(old_css, new_css)
            if not ok:
                return _full(f"{path}: {msg}")
            overall_profile = _max_profile(overall_profile, "UI_ONLY")
            reasons.append(f"{path}: {msg}")
            selected_labels.add(f"apps.{app}")
            run_browser = True
            continue

        # JavaScript: conservative fail-closed policy — ALL JS changes require FULL
        if path.endswith(".js"):
            return _full(f"{path}: JavaScript changes require FULL under conservative security policy")

        # Python files inside eligible apps
        if path.endswith(".py"):
            is_test_file = "/tests/" in path or path.endswith("/tests.py")
            if is_test_file:
                overall_profile = _max_profile(overall_profile, "SCOPED_FAST")
                reasons.append(f"{path}: test file in apps.{app}")
                selected_labels.add(f"apps.{app}")
                continue

            # Analyze BOTH old and new Python source
            if c.status in {"M", "D"}:
                try:
                    old_py = read_blob(base_sha, path)
                except Exception:
                    return _full(f"could not read base Python source for {path}")
                is_sens, sens_reason = _python_source_touches_sensitive_primitives(old_py, label="base")
                if is_sens:
                    return _full(f"{path}: {sens_reason}")
            if c.status in {"A", "M"}:
                try:
                    new_py = read_blob(head_sha, path)
                except Exception:
                    return _full(f"could not read head Python source for {path}")
                is_sens, sens_reason = _python_source_touches_sensitive_primitives(new_py, label="head")
                if is_sens:
                    return _full(f"{path}: {sens_reason}")

            mod_name = _path_to_module(path)
            if not mod_name:
                return _full(f"could not resolve Python module name for {path}")

            if lazy_rev_graph is None:
                try:
                    lazy_rev_graph = build_module_reverse_graph(repo_root)
                except ValueError as exc:
                    return _full(f"dependency graph could not be verified: {exc}")

            closure = compute_module_dependency_closure([mod_name], lazy_rev_graph)
            closure_apps = set()
            for m in closure:
                if m.startswith("shop_core"):
                    return _full(f"{path}: module has reverse dependent outside apps/ ({m})")
                parts = m.split(".")
                if len(parts) >= 2 and parts[0] == "apps":
                    closure_apps.add(parts[1])
                else:
                    return _full(f"{path}: unresolved dependency module {m}")

            sensitive_dependents = closure_apps & SENSITIVE_APPS
            if sensitive_dependents:
                return _full(
                    f"{path}: module has reverse dependents in sensitive apps {sorted(sensitive_dependents)}"
                )
            affected_apps.update(closure_apps)
            for dep_app in sorted(closure_apps):
                selected_labels.add(f"apps.{dep_app}")
            overall_profile = _max_profile(overall_profile, "SCOPED_FAST")
            reasons.append(f"{path}: dependency closure verified across apps {sorted(closure_apps)}")
            continue

        return _full(f"unknown file type in diff: {path}")

    if overall_profile == "SCOPED_FAST" and len(affected_apps) > 3:
        overall_profile = "STANDARD"
        reasons.append(f"escalated to STANDARD: blast radius spans {len(affected_apps)} apps")

    if overall_profile == "SCOPED_FAST" and "storefront_builder" in affected_apps and len(affected_apps) > 1:
        overall_profile = "STANDARD"
        reasons.append("escalated to STANDARD: storefront_builder combined with cross-app dependents")

    sorted_labels = tuple(sorted(selected_labels))
    if overall_profile in {"TEXT_ONLY", "UI_ONLY", "SCOPED_FAST"}:
        cov_ok, cov_msg = verify_scoped_labels_have_tests(sorted_labels, repo_root)
        if not cov_ok:
            return _full(f"scoped test coverage could not be reliably established: {cov_msg}")
        reasons.append(cov_msg)

    # min_tests=0 signals verified suite-specific exact discovered coverage (no arbitrary universal minimum)
    return ClassificationResult(
        profile=overall_profile,
        route=PROFILE_TO_ROUTE[overall_profile],
        reason=reasons[0] if reasons else f"classified as {overall_profile}",
        reasons=tuple(reasons),
        changed_paths=changed_paths,
        selected_labels=sorted_labels,
        affected_apps=tuple(sorted(affected_apps)),
        min_tests=0,
        run_browser_checks=run_browser,
    )
