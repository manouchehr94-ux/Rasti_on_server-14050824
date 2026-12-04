"""One-time HERITAGE fixture for the local R4 visual review."""
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

ADMIN_HOST = "heritage-studio.rastisi.localhost"
PUBLIC_HOST = "heritage-shop.localhost"
SLUG = "heritage-v4-review"

COLORS = {
    "primary": "#6B2737", "secondary": "#2B4138", "accent": "#9B6B43",
    "background": "#F7F3EB", "surface": "#FFFDF9", "text": "#261C1A", "muted": "#74645B",
}


def composition(asset_id, product_url):
    from apps.storefront_builder.composition_schema import SCHEMA_VERSION, validate_composition

    def leaf(kind, text=None, url=None, **style):
        props = {} if text is None else {"text": text}
        if url:
            props["link"] = {"kind": "external_https" if url.startswith("https:") else "internal_path", "value": url}
        return {"type": kind, "props": props, "style": style}

    def container(axis, children, *, stack=False, **style):
        return {"axis": axis, "children": children, "style": style, "stack": stack}

    def columns(*children, **style):
        return container("inline", children, stack=True, **style)

    def rows(*children, **style):
        return container("block", children, **style)

    ink = COLORS["text"]
    paper = COLORS["surface"]
    footer_ink = "#F7F3EB"
    nav = [leaf("menu_item", title, url, font_size_px=12, foreground=ink) for title, url in (
        ("خانه", "/"), ("محصولات", product_url), ("دسته‌بندی", product_url),
        ("وبلاگ", "/journal/"), ("تماس با ما", "/contact/"),
    )]
    header = columns(
        leaf("link", "HERITAGE", "/", font_size_px=20, font_weight=800, foreground=ink),
        columns(columns(*nav[:3], gap_px=16), columns(*nav[3:], gap_px=16), gap_px=16),
        columns(leaf("search"), leaf("account"), leaf("cart"), gap_px=8),
        background=paper, foreground=ink, padding_px=14, gap_px=16,
        border_width_px=1, border_color="#D6C8B2",
    )
    title = leaf("heading", "طراحی کلاسیک با وقار و اعتماد ماندگار", font_size_px=33, font_weight=800, foreground=ink)
    title["overrides"] = {"mobile": {"style": {"font_size_px": 23}}}
    hero_image = {
        "type": "image", "props": {"asset_id": asset_id, "alt": "HERITAGE"},
        "style": {"height": {"mode": "fixed", "px": 300}, "width": {"mode": "fill"}, "radius_px": 6},
    }
    hero = columns(rows(
        title,
        leaf("text", "مناسب برای چرم، فرش و صنایع دستی اصیل.", font_size_px=14, foreground=COLORS["muted"]),
        leaf("button", "بازدید کلکسیون", product_url, background=COLORS["primary"], foreground="#FFFFFF",
             radius_px=4, padding_px=11, font_size_px=13, font_weight=700, width={"mode": "hug"}),
        gap_px=14,
    ), hero_image, padding_px=36, gap_px=28, background=COLORS["background"])
    footer = rows(
        columns(
            rows(leaf("link", "HERITAGE", "/", font_size_px=18, font_weight=800, foreground=footer_ink),
                 leaf("social_link", "پشتیبانی WhatsApp", "https://wa.me/", foreground="#86EFAC"), gap_px=8),
            rows(leaf("heading", "صفحات فروشگاه", font_size_px=13, foreground=footer_ink),
                 leaf("link", "فهرست محصولات", product_url, foreground="#CFC8BE"),
                 leaf("link", "درباره ما", "/about/", foreground="#CFC8BE"),
                 leaf("link", "تماس با ما", "/contact/", foreground="#CFC8BE"), align="center", gap_px=8),
            rows(leaf("heading", "شبکه‌های اجتماعی", font_size_px=13, foreground=footer_ink),
                 leaf("social_link", "Instagram", "https://instagram.com/", foreground=footer_ink), gap_px=8),
            gap_px=24,
        ),
        leaf("divider", foreground="#74645B"),
        leaf("text", "© ۱۴۰۵ HERITAGE — فوتر مشترک مرکزی (تغییر در این فوتر روی تمام صفحات اعمال می‌شود)",
             font_size_px=11, foreground="#9CA3AF", align="center"),
        background="#2A1D1F", foreground=footer_ink, padding_px=36, gap_px=22,
    )

    regions = {}
    for placement, tree in (("shared_header", header), ("home_start", hero), ("shared_footer", footer)):
        nodes = {}

        def add(source, path):
            node_id = str(uuid5(NAMESPACE_URL, f"rastisi:{SLUG}:{placement}:{path}"))
            if "axis" not in source:
                nodes[node_id] = source
                return node_id
            axis, children = source["axis"], source["children"]
            cells = []
            for index, child in enumerate(children):
                cell_path = f"{path}/{index}"
                cell_id = str(uuid5(NAMESPACE_URL, f"rastisi:{SLUG}:{placement}:{cell_path}:cell"))
                nodes[cell_id] = {"type": "cell", "children": [add(child, cell_path)]}
                cells.append(cell_id)
            weight, rest = divmod(10000, len(cells))
            tracks = [{"cell": cell, "weight": weight + (index < rest)} for index, cell in enumerate(cells)]
            node = {"type": "container", "children": cells, "layout": {"axis": axis, "tracks": tracks}, "style": source["style"]}
            if source["stack"]:
                node["overrides"] = {"mobile": {"layout": {"axis": "block", "tracks": tracks, "row_sizing": "content"}}}
            nodes[node_id] = node
            return node_id

        root = add(tree, "root")
        key = str(uuid5(NAMESPACE_URL, f"rastisi:{SLUG}:{placement}"))
        regions[key] = {"placement": placement, "root": root, "nodes": nodes}

    document = {"schema_version": SCHEMA_VERSION, "regions": regions}
    validate_composition(document, asset_ids={asset_id})
    return document


@transaction.atomic
def provision(owner):
    """Create the review tenant once. Existing review drafts and A01 are preserved."""
    from django.urls import reverse

    from apps.content.models import MediaAsset
    from apps.core.models import ShopSettings
    from apps.storefront_builder.services import layout_service
    from apps.stores.models import Store, StoreDomain, StoreMembership

    if not settings.DEBUG or not settings.RASTISI_R4_COMPOSITION_ENABLED:
        raise RuntimeError("HERITAGE review requires the local R4 preview configuration.")
    store, created = Store.objects.get_or_create(
        slug=SLUG, defaults={"name": "HERITAGE", "status": Store.Status.ACTIVE, "admin_subdomain": "heritage-studio"},
    )
    if not created:
        if not StoreMembership.objects.filter(
            store=store, user=owner, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE,
        ).exists():
            raise RuntimeError("The HERITAGE review slug belongs to another account.")
        return store
    ShopSettings.provision_for(store)
    StoreMembership.objects.create(store=store, user=owner, role=StoreMembership.Role.OWNER,
                                   status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
    StoreDomain.objects.create(store=store, hostname=PUBLIC_HOST, is_primary=True,
                               verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now())
    draft = layout_service.get_or_create_draft(store, user=owner)
    draft.sections.all().delete()
    from apps.storefront_builder.models import StorefrontContainer
    StorefrontContainer.all_objects.filter(page__version=draft).delete()
    hero = Path(__file__).with_name("fixtures") / "heritage-hero.png"
    asset = MediaAsset(store=store, image=ContentFile(hero.read_bytes(), name=hero.name), original_filename=hero.name)
    asset.full_clean()
    asset.save()
    draft.composition = composition(asset.pk, reverse("catalog:product-list"))
    draft.appearance_config = layout_service.validate_appearance_config({
        **draft.appearance_config, "color_overrides": {key: value for key, value in COLORS.items() if key != "accent"},
    })
    draft.save(update_fields=["composition", "appearance_config", "updated_at"])
    return store
