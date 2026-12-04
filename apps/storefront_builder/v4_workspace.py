"""Load the owned V4 shell and bind it to existing tenant-scoped R4 endpoints."""

import re
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.urls import reverse
from django.utils.html import format_html, json_script
from django.views.decorators.cache import never_cache

from apps.stores.resolution import resolve_storefront_url_for_store

from . import appearance_registry, global_region_registry
from .layout_preset_registry import list_selectable_templates
from .models import StorefrontPage
from .services import container_service, edit_history_service


@never_cache
def render_workspace(request, store, draft, page_type, sections, showcase):
    editor = reverse("dashboard:storefront-builder-r4-editor")
    urls = {
        key: reverse(f"dashboard:storefront-builder-{route}")
        for key, route in {
            "canvas": "preview", "preview": "v4-draft-overlay", "mutate": "r4-mutation",
            "history": "r4-history", "publish": "r4-publish", "template": "r4-switch-template",
        }.items()
    }
    urls["editor"] = f"{editor}?{urlencode({'page': page_type})}"
    appearance = draft.effective_appearance_config()
    header = draft.effective_header_config()
    footer = draft.effective_footer_config()
    region_options = [
        ("header", "header_variant", "سربرگ", header, global_region_registry.GLOBAL_HEADER_REGION),
        ("footer", "footer_variant", "پاورقی", footer, global_region_registry.GLOBAL_FOOTER_REGION),
        ("footer", "mobile_nav_variant", "ناوبری موبایل", footer, global_region_registry.GLOBAL_MOBILE_NAV_REGION),
    ]
    templates = []
    for item in list_selectable_templates():
        palette = appearance_registry.get_palette(item.default_palette_slug)
        templates.append({
            "key": item.key, "version": item.version, "label": item.label_fa,
            "description": item.description_fa, "page_count": len(item.pages),
            "colors": palette.colors if palette else {},
        })
    data = {
        "images": [
            {"id": asset.pk, "label": asset.display_name}
            for asset in store.media_assets.exclude(image="").order_by("-pk")[:100]
        ],
        "store": store.name,
        "inspector_base": reverse("dashboard:storefront-builder-r4-section-inspector", args=[0]),
        "design": [
            {
                "type": f"{region}.update", "key": key, "label": label, "value": config.get(key),
                "choices": [(variant.key, variant.label_fa) for variant in definition.variants],
            }
            for region, key, label, config, definition in region_options
        ] + [
            {
                "type": "appearance.update", "key": "palette_slug", "label": "پالت رنگ",
                "value": appearance.get("palette_slug"),
                "choices": [(palette.slug, palette.name_fa) for palette in appearance_registry.list_palettes()],
            }
        ],
        "page": page_type,
        "pages": list(StorefrontPage.PageType.choices),
        "draft": draft.pk,
        "revision": draft.edit_revision,
        "history": edit_history_service.history_state(draft),
        "regions": (draft.composition or {}).get("regions", {}),
        "sections": sections,
        "templates": templates,
        "showcase": [{"key": item["section_key"], "label": item["label"]} for item in showcase],
        "layouts": [
            [key, container_service.LAYOUT_PRESET_LABELS_FA.get(key, key)]
            for key in (*container_service.LAYOUT_PRESETS, *container_service.STACKED_LAYOUT_PRESETS)
        ],
        "published": resolve_storefront_url_for_store(store, request=request) or "",
        "versions": [
            {
                "number": version.version_number,
                "url": reverse("dashboard:storefront-builder-r4-restore", args=[version.pk]),
            }
            for version in draft.layout.versions.exclude(status=draft.Status.DRAFT).order_by("-version_number")[:20]
        ],
        "urls": urls,
        "csrf": get_token(request),
    }
    reference = settings.BASE_DIR / "docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html"
    try:
        source = reference.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise Http404 from exc
    # Keep every presentation node and stylesheet. The prototype program is
    # never loaded on the authenticated origin.
    shell, script, _ = source.partition("<script>")
    if not script:
        raise Http404

    data["canvas_interaction_css"] = "\n".join(
        re.findall(r"^\s*\.rs-node\.rs-(?:selected|drop-inside|drop-before|drop-after)\s*\{[^}]*\}", shell, re.MULTILINE)
    )
    catalogue = source.split("const ELEMENT_CATALOG = [", 1)[1].split("];", 1)[0]
    data["element_catalogue"] = re.findall(
        r"\{ type: '([^']+)', label: '([^']+)', group: '([^']+)' \}", catalogue
    )
    thumbnail = source.split("function buildThumbHTML(", 1)[1].split("`", 2)[1]
    thumbnail = re.sub(r"\$\{c\.([a-z]+)\}", r"var(--v4-thumb-\1)", thumbnail)
    data["template_thumbnail"] = thumbnail.replace("${title}", "")
    if request.GET.get("v4_state") == "1":
        return JsonResponse(data)
    adapter = format_html(
        '<script src="{}" defer></script>',
        staticfiles_storage.url("storefront_builder/r4_v4_adapter.js"),
    )
    return HttpResponse(f'{shell}{json_script(data, "r4-v4-data")}{adapter}</body></html>')
