from django.templatetags.static import static
from apps.core.premium_icons import ASSET_DIR as PREMIUM_ICON_DIR, CANONICAL_IDS as PREMIUM_ICON_IDS, _REGISTRY as PREMIUM_ICON_REGISTRY
"""Load the owned V4 shell and bind it to existing tenant-scoped R4 endpoints."""

from hashlib import sha256
from pathlib import Path
import re
from urllib.parse import urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import staticfiles_storage
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.urls import reverse
from django.utils.html import format_html, json_script
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache

from apps.stores.authorization import COLLECTION_MANAGE, membership_has_permission
from apps.stores.resolution import resolve_storefront_url_for_store

from . import appearance_registry, global_region_registry
from .layout_preset_registry import list_layout_presets, list_selectable_templates
from .composition_schema import PRODUCT_ELEMENTS
from .models import StorefrontPage
from .services import container_service, edit_history_service, layout_service


@transaction.atomic
def export_design(request, store, draft, page_type, file_type):
    from .services.r4_mutation_service import R4MutationError, _lock_active_draft

    try:
        version = _lock_active_draft(store=store, base_revision=None, expected_draft_id=draft.pk)
    except R4MutationError:
        return JsonResponse({"error": "draft_changed"}, status=409)
    if file_type == "html":
        from .views import render_draft_design_preview

        preview = render_draft_design_preview(request, store, version, page_type, is_draft=True)
        if preview.status_code != 200:
            return JsonResponse({"error": "export_unavailable"}, status=409)
        response = _static_html_export(request, preview.content)
        page_name = page_type.strip("/").replace("/", "-") or "home"
        response.headers["Content-Disposition"] = content_disposition_header(True, f"{store.slug}-{page_name}.html")
        return response

    response = JsonResponse({
        "format": "rastisi-r4-design",
        "version": 1,
        "revision": version.edit_revision,
        "design": edit_history_service.snapshot_draft(version),
    }, json_dumps_params={"ensure_ascii": False, "indent": 2})
    response.headers["Content-Disposition"] = content_disposition_header(True, f"{store.slug}-rastisi.json")
    return response


def _static_html_export(request, content):
    html = BeautifulSoup(content, "html.parser")
    for tag in html.select("script, iframe, frame, object, embed, base, template, [x-cloak], "
                           "meta[http-equiv], [data-sfb-draft-chip], input[type=hidden]"):
        tag.decompose()
    for form in html.find_all("form"):
        form.unwrap()
    for tag in html.find_all(True):
        for key in list(tag.attrs):
            if key.startswith(("on", "hx-", "x-", "data-hx-", "@", ":")) or key in {
                "action", "formaction", "form", "srcdoc", "srcset", "ping",
            }:
                del tag[key]
            elif key in {"href", "src", "poster", "xlink:href"}:
                url = tag[key]
                if url.startswith("#"):
                    continue
                try:
                    absolute = urljoin(request.build_absolute_uri("/"), url)
                    scheme = urlsplit(absolute).scheme
                except ValueError:
                    scheme = ""
                if scheme in {"http", "https"}:
                    tag[key] = absolute
                else:
                    del tag[key]
        if tag.name in {"button", "input", "select", "textarea"}:
            tag["disabled"] = ""
    policy = (
        "default-src 'none'; script-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'; "
        "style-src 'unsafe-inline' http: https:; img-src http: https: data:; font-src http: https: data:"
    )
    if html.head:
        security = html.new_tag("meta", attrs={"http-equiv": "Content-Security-Policy", "content": policy})
        html.head.insert(0, security)
    return HttpResponse(str(html), content_type="text/html; charset=utf-8", headers={"Content-Security-Policy": policy})


@never_cache
def render_workspace(request, store, draft, page_type, sections, showcase, *, master=None, platform_master=False):
    file_type = request.GET.get("v4_export")
    if file_type in ("json", "html"):
        if master:
            from django.shortcuts import redirect

            if platform_master:
                target = reverse("portal_platform_admin:master-studio-api")
            else:
                view = "private" if master.library == master.Library.PRIVATE else "master"
                target = reverse(f"dashboard:storefront-builder-v4-{view}")
            return redirect(f"{target}?{urlencode({'export': master.pk, 'format': file_type, 'page': page_type})}")
        if draft is None:
            raise Http404
        return export_design(request, store, draft, page_type, file_type)

    from .master_factory import can_author_master, can_use_libraries, compute_master_metrics

    private_editor = bool(master and master.library == master.Library.PRIVATE)
    is_master_workspace = bool(platform_master and can_author_master(request))
    if platform_master:
        urls = {
            "dashboard": reverse("portal_platform_admin:home"),
            "platform_admin": reverse("portal_platform_admin:master-studio"),
            "master": reverse("portal_platform_admin:master-studio-api"),
            "master_instruction": reverse("portal_platform_admin:master-studio-instruction"),
            "gallery_catalogue": reverse("portal_platform_admin:master-studio-gallery-catalogue"),
            "media_upload": reverse("portal_platform_admin:master-studio-media-upload"),
            "editor": reverse("portal_platform_admin:master-studio-workspace"),
        }
        if master:
            urls["template_editor"] = urls["master"]
            urls["canvas"] = f'{urls["master"]}?canvas={master.pk}'
            urls["preview"] = f'{urls["master"]}?preview={master.pk}'
    else:
        editor = reverse("dashboard:storefront-builder-r4-v4")
        urls = {
            key: reverse(f"dashboard:storefront-builder-{route}")
            for key, route in {
                "canvas": "preview", "preview": "v4-draft-overlay", "mutate": "r4-mutation",
                "history": "r4-history", "publish": "r4-publish", "template": "r4-switch-template",
            }.items()
        }
        urls["dashboard"] = reverse("dashboard:dashboard")
        if not master and not is_master_workspace:
            urls["design_history"] = reverse("dashboard:storefront-builder-history")
            urls["sliders_hub"] = reverse("dashboard:storefront-builder-sliders")
        if can_use_libraries(request):
            urls["private"] = reverse("dashboard:storefront-builder-v4-private")
            urls["private_instruction"] = reverse("dashboard:storefront-builder-v4-private-instruction")
            urls["gallery_catalogue"] = reverse("dashboard:storefront-builder-v4-gallery-catalogue")
        if master and private_editor:
            urls["template_editor"] = urls["private"]
        from apps.stores.resolution import resolve_store_for_service

        if not master or resolve_store_for_service(request).pk == store.pk:
            urls["media_upload"] = reverse("dashboard:storefront-builder-r4-media-upload")
        urls["editor"] = f"{editor}?{urlencode({'page': page_type})}"
        if master:
            urls["canvas"] = f'{urls["template_editor"]}?canvas={master.pk}'
            urls["preview"] = f'{urls["template_editor"]}?preview={master.pk}'
        if not master and not is_master_workspace and membership_has_permission(
            getattr(request, "store_membership", None), COLLECTION_MANAGE,
        ):
            urls["collection_create"] = reverse("dashboard:collection-picker-create")
    document = (master.draft if master else (draft.composition if draft else {})) or {}
    composition_page = page_type.startswith("/")
    legacy_pages = list(StorefrontPage.PageType.choices)
    appearance = draft.effective_appearance_config() if draft else {}
    header = draft.effective_header_config() if draft else {}
    footer = draft.effective_footer_config() if draft else {}
    region_options = [
        ("header", "header_variant", "سربرگ", header, global_region_registry.GLOBAL_HEADER_REGION),
        ("footer", "footer_variant", "پاورقی", footer, global_region_registry.GLOBAL_FOOTER_REGION),
        ("footer", "mobile_nav_variant", "ناوبری موبایل", footer, global_region_registry.GLOBAL_MOBILE_NAV_REGION),
    ]
    def _preset_taxonomy(key, label):
        text = f"{key} {label}".lower()
        if any(k in text for k in ("beauty", "rose", "pink", "magenta", "زیبایی", "آرایشی")):
            industry = "زیبایی و آرایشی"
        elif any(k in text for k in ("digital", "tech", "neon", "rayan", "racer", "دیجیتال")):
            industry = "دیجیتال و فناوری"
        elif any(k in text for k in ("stationery", "kawaii", "gift", "cocoa", "تحریر", "هدیه")):
            industry = "لوازم تحریر و هدیه"
        elif any(k in text for k in ("decor", "home", "boutique", "sand", "atelier", "دکور", "خانه")):
            industry = "دکوراسیون و بوتیک"
        elif any(k in text for k in ("fashion", "street", "leather", "jewelry", "پوشاک", "مد")):
            industry = "مد و پوشاک"
        else:
            industry = "فروشگاه عمومی"
        if any(k in text for k in ("minimal", "clean", "quiet", "gallery", "مینیمال")):
            style = "مینیمال"
        elif any(k in text for k in ("noir", "luxury", "editorial", "atelier", "نشریه", "لوکس")):
            style = "لوکس و نشریه‌ای"
        elif any(k in text for k in ("campaign", "market", "promo", "utility", "tool", "کمپینی", "بازار")):
            style = "کمپینی و بازارگاهی"
        else:
            style = "مدرن و تعاملی"
        return industry, style

    preview_route_name = (
        "portal_platform_admin:master-studio-template-live-preview"
        if platform_master
        else "dashboard:storefront-builder-template-live-preview"
    )
    templates = []
    for item in list_selectable_templates():
        palette = appearance_registry.get_palette(item.default_palette_slug)
        industry, style = _preset_taxonomy(item.key, item.label_fa)
        templates.append({
            "key": item.key, "source": "registered_preset", "version": item.version, "label": item.label_fa,
            "description": item.description_fa, "page_count": len(item.pages),
            "industry": industry, "style": style,
            "preview_url": reverse(preview_route_name, args=[item.key]),
            "colors": palette.colors if palette else {},
        })
    registered_presets = []
    if is_master_workspace and can_author_master(request):
        for item in list_layout_presets():
            palette = appearance_registry.get_palette(item.default_palette_slug)
            industry, style = _preset_taxonomy(item.key, item.label_fa)
            registered_presets.append({
                "key": item.key, "version": item.version, "label": item.label_fa,
                "name": item.label_fa, "description": item.description_fa,
                "page_count": len(item.pages), "industry": industry, "style": style,
                "preview_url": reverse(preview_route_name, args=[item.key]),
                "colors": palette.colors if palette else {},
            })
    from .composition_schema import composition_pages
    from .master_factory import gallery_catalogue, master_pages, master_preview_regions

    page_settings = document.get("pages", {})
    if master:
        pages = master_pages(document, master.registered_preset)
    else:
        pages = [(path, label) for path, label in composition_pages(document) if path != "home"] + legacy_pages
    published = None if (master or not draft) else draft.layout.published_version
    visible_placements = set()
    if master or composition_page:
        visible_placements.update(master_preview_regions(request, document, master.registered_preset if master else None))
    elif document.get("pages"):
        visible_placements.update(
            region["placement"] for region in document.get("regions", {}).values()
            if not region["placement"].startswith("page:")
        )
    else:
        visible_placements.update(region["placement"] for region in document.get("regions", {}).values())
    visible_placements.add("unplaced")

    if platform_master:
        templates.extend(
            gallery_catalogue(
                url_name="portal_platform_admin:master-studio-gallery-preview",
                include_install=False,
            )
        )
    else:
        templates.extend(gallery_catalogue())
    from apps.catalog.services.product_publish_service import storefront_listing_products

    from .composition_design import COLOR_LABELS, FONT_STACKS, V4_COLOR_FALLBACK
    from .composition_navigation import V4_ICONS
    from .composition_style import CHOICES, METRICS

    system = document.get("design_system", {})
    system_colors = system.get("colors", {})
    data = {
        "composition_design": {
            "colors": [
                [name, COLOR_LABELS.get(name, name), color]
                for name, color in {**dict.fromkeys(COLOR_LABELS, V4_COLOR_FALLBACK), **system_colors}.items()
            ],
            "typography": system.get("typography", {}),
            "fonts": list(FONT_STACKS.items()),
        },
        "products": [
            {"id": pk, "name": name, "price": int(price) if price is not None else None}
            for pk, name, price in storefront_listing_products(store).order_by("name", "pk").values_list("pk", "name", "price")[:200]
        ],
        "images": [
            {"id": asset.pk, "label": asset.display_name}
            for asset in store.media_assets.exclude(image="").order_by("-pk")[:100]
        ],
        "store": "پلتفرم راستی‌سی (Master Studio)" if platform_master else store.name,
        "platform_master": bool(platform_master),
        "master_metrics": compute_master_metrics() if (is_master_workspace and can_author_master(request)) else None,
        "registered_presets": registered_presets,
        "inspector_base": "" if platform_master else reverse("dashboard:storefront-builder-r4-section-inspector", args=[0]),
        "design": [] if (master or not draft) else [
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
        "pages": pages,
        "page_settings": page_settings.get(page_type),
        "master": master.name if master else None,
        "private_editor": private_editor,
        "studio_scope": "private" if private_editor else ("master" if is_master_workspace else "customer"),
        "can_author_master": is_master_workspace and can_author_master(request),
        "dev_diagnostics_enabled": False,
        "navigation_icons": list(V4_ICONS.items()),
        "premium_icons": sorted(PREMIUM_ICON_IDS),
        "premium_icon_aliases": PREMIUM_ICON_REGISTRY.get("aliases", {}),
        "icon_static_prefix": static(f"{PREMIUM_ICON_DIR}/"),
        "style_choices": {
            name: sorted(values) for name, values in CHOICES.items()
        },
        "style_metrics": {name: [minimum, maximum] for name, (minimum, maximum, _) in METRICS.items()},
        "master_metadata": (
            {"name": master.name, "industry": master.industry, "style": master.style} if master else None
        ),
        "master_upgrade": None,
        "draft": master.pk if master else (draft.pk if draft else None),
        "revision": master.revision if master else (draft.edit_revision if draft else 0),
        "customer_draft": None if platform_master else ((customer_draft := draft or (
            layout_service.get_or_create_draft(resolve_store_for_service(request), user=request.user)
            if master and getattr(request, "user", None) and request.user.is_authenticated else None
        )) and customer_draft.pk),
        "customer_revision": None if platform_master else (customer_draft.edit_revision if customer_draft else None),
        "customer_store": "" if platform_master else (
            resolve_store_for_service(request).name if master else store.name
        ),
        "history": (
            {"can_undo": bool(master.undo_documents), "can_redo": bool(master.redo_documents)}
            if master
            else (edit_history_service.history_state(draft) if draft else {"can_undo": False, "can_redo": False})
        ),
        "regions": {
            identity: region for identity, region in document.get("regions", {}).items()
            if region["placement"] in visible_placements
        },
        "library": [
            {
                "id": identity, "name": item["name"], "kind": item["kind"],
                "bindable": item["nodes"][item["root"]]["type"] in PRODUCT_ELEMENTS | {"container"},
            }
            for identity, item in document.get("library", {}).items()
        ],
        "sections": sections,
        "templates": templates,
        "showcase": [{"key": item["section_key"], "label": item["label"]} for item in showcase],
        "layouts": [] if master or composition_page else [
            [key, container_service.LAYOUT_PRESET_LABELS_FA.get(key, key)]
            for key in (*container_service.LAYOUT_PRESETS, *container_service.STACKED_LAYOUT_PRESETS)
        ],
        "published": "" if (master or not draft or platform_master) else resolve_storefront_url_for_store(store, request=request) or "",
        "published_preview_pages": (
            [(path, label) for path, label in composition_pages(published.composition or {}) if path != "home"]
            + legacy_pages if published else []
        ),
        "versions": (
            [{"number": number} for number in master.releases.order_by("-number").values_list("number", flat=True)[:20]]
            if master
            else (
                [
                    {
                        "number": version.version_number,
                        "url": reverse("dashboard:storefront-builder-r4-restore", args=[version.pk]),
                    }
                    for version in draft.layout.versions.exclude(status=draft.Status.DRAFT).order_by("-version_number")[:20]
                ]
                if draft
                else []
            )
        ),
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
        re.findall(r"^\s*\.rs-node\.rs-(?:selected|multi|drop-inside|drop-before|drop-after)\s*\{[^}]*\}", shell, re.MULTILINE)
    )
    catalogue = source.split("const ELEMENT_CATALOG = [", 1)[1].split("];", 1)[0]
    if not master and draft and isinstance(draft.template_provenance, dict):
        installed_master = draft.template_provenance.get("master_release")
        if isinstance(installed_master, dict) and installed_master.get("template_id") and installed_master.get("number"):
            from .master_factory import gallery_product_ids, gallery_product_slots, gallery_releases
            newer = (
                gallery_releases()
                .filter(template_id=installed_master["template_id"], number__gt=installed_master["number"])
                .order_by("-number")
                .first()
            )
            if newer is not None:
                data["master_upgrade"] = {
                    "id": newer.pk,
                    "name": newer.metadata.get("name") or installed_master.get("name", ""),
                    "number": newer.number,
                    "install_url": reverse("dashboard:storefront-builder-v4-master-gallery", args=[newer.pk]),
                    "product_slots": len(gallery_product_ids(newer.document)),
                    "unresolved_product_slots": gallery_product_slots(newer.document),
                }
    data["element_catalogue"] = re.findall(
        r"\{ type: '([^']+)', label: '([^']+)', group: '([^']+)' \}", catalogue
    )
    thumbnail = source.split("function buildThumbHTML(", 1)[1].split("`", 2)[1]
    thumbnail = re.sub(r"\$\{c\.([a-z]+)\}", r"var(--v4-thumb-\1)", thumbnail)
    data["template_thumbnail"] = thumbnail.replace("${title}", "")
    if request.GET.get("v4_state") == "1":
        return JsonResponse(data)
    asset = "storefront_builder/r4_v4_adapter.js"
    adapter_url = staticfiles_storage.url(asset)
    if settings.DEBUG and (source_path := finders.find(asset)):
        adapter_url += "?v=" + sha256(Path(source_path).read_bytes()).hexdigest()[:16]
    adapter = format_html('<script src="{}" defer></script>', adapter_url)
    vazirmatn_url = staticfiles_storage.url("fonts/Vazirmatn-Variable.woff2")
    typography_style = (
        '<style id="rastisi-studio-typography">'
        f"@font-face{{font-family:'Vazirmatn';src:url('{vazirmatn_url}') format('woff2-variations'),"
        f"url('{vazirmatn_url}') format('woff2');font-weight:100 900;font-style:normal;font-display:swap;}}"
        ":root{--ui-font:'Vazirmatn','Segoe UI',Tahoma,sans-serif;}"
        "html,body,#app,.env-bar,.editor-topbar,.editor-ctx-banner,.left-panel,.rail,.modal-card,"
        ".element-editor,.floating-hud,.v4-dropdown-menu,.layer-item,button,input,select,textarea"
        "{font-family:var(--ui-font);}"
        "body{line-height:1.7;-webkit-font-smoothing:antialiased;}"
        "</style>"
    )
    factory_css_asset = "storefront_builder/r4_v4_template_factory.css"
    factory_css_url = staticfiles_storage.url(factory_css_asset)
    if settings.DEBUG and (css_source_path := finders.find(factory_css_asset)):
        factory_css_url += "?v=" + sha256(Path(css_source_path).read_bytes()).hexdigest()[:16]
    factory_css_link = format_html('<link rel="stylesheet" href="{}">', factory_css_url)
    shell = shell.replace("</head>", f"{typography_style}{factory_css_link}</head>", 1)
    shell = shell.replace('<div id="app">', '<div id="app" inert>', 1)
    return HttpResponse(f'{shell}{json_script(data, "r4-v4-data")}{adapter}</body></html>')
