"""An editable craft-store composition using the Universal Storefront Engine."""

from dataclasses import replace

from .appearance_registry import PaletteDefinition, register_palette
from .layout_preset_registry import (
    LayoutPresetDefinition,
    PresetSectionEntry,
    _complete_store_appearance,
    _u10_standard_non_home_pages,
    register_layout_preset,
)

register_palette(PaletteDefinition(
    slug="olive-and-blush",
    name_fa="زیتونی و گلبهی",
    group_fa="هنر و دست‌ساز",
    colors={
        "primary": "#596134", "secondary": "#ADC2BB", "accent": "#A34D58",
        "background": "#FBF6EF", "surface": "#FDF7F1", "text": "#252525",
        "muted": "#655C55", "border": "#E7E2D8",
    },
    theme_roles={"header_bg": "#FDF7F1", "price": "#596134", "footer_bg": "#ECE8D9"},
    section_tones=("#F1D7D3", "#DDE8E2", "#EEE6CB", "#F7EBE4", "#FDF7F1"),
))

_CARD_PRESENTATION = {
    "card_image_frame": "organic",
    "card_price_placement": "hanging",
    "show_card_subtitle": True,
}
_CARD = {
    "image_ratio": "square",
    "show_price": True,
    "show_quick_add": True,
    "show_badge": True,
}
_PAGES = _u10_standard_non_home_pages()
_PAGES["product_detail"] = tuple(
    replace(entry, settings={"show_stock_alerts": True}) if entry.section_key == "product_main" else entry
    for entry in _PAGES["product_detail"]
)
for page in ("listing", "search", "collection"):
    _PAGES[page] = tuple(
        replace(entry, settings={
            "layout_variant": "compact_toolbar", "show_availability_selector": True, **_CARD_PRESENTATION, "card": _CARD,
        }) if entry.section_key == "product_listing" else
        replace(entry, settings={**_CARD_PRESENTATION, "card": _CARD}) if entry.section_key == "collection_products" else entry
        for entry in _PAGES[page]
    )

_CRAFT_V1 = LayoutPresetDefinition(
    key="lelefi_craft",
    version="1",
    is_ready_template=True,
    allow_historical_selection=True,
    store_appearance=_complete_store_appearance(
        header="floating_card", hero="legacy_default", layout="legacy_default",
        product_view="legacy_default", card="legacy_default", badge="none", motion="none",
        footer="centered_contact", bottom_nav="floating_dock",
    ),
    label_fa="پف‌نخ | فروشگاه دست‌ساز",
    description_fa="ویترین صنایع دستی با هدر سه‌کپسولی، هیروی دوپنلی، قاب‌های ارگانیک و سبد کشویی.",
    default_palette_slug="olive-and-blush",
    appearance={
        "font": "Vazirmatn", "radius": 28, "button_radius": 24,
        "page_width_mode": "custom", "page_max_width": 1200, "page_gutter": 16,
        "contact_form_style": "panel",
    },
    header={
        "header_variant": "floating_card", "announcement_enabled": False,
        "show_wishlist": False, "cart_drawer_enabled": True,
        "geometry": {
            "card_split_pills": 1, "card_max_width": 1200, "card_height": 64,
            "card_pill_gap": 12, "card_padding": 8, "card_radius": 36, "band_height": 0,
        },
    },
    footer={
        "footer_variant": "centered_contact", "mobile_nav_variant": "floating_dock",
        "show_about": True, "show_contact": True, "show_quick_links": True,
        "show_newsletter": False, "show_social": True,
    },
    pages={
        **_PAGES,
        "home": (
            PresetSectionEntry("hero_banner", settings={
                "hero_style": "clean_slider", "autoplay": False, "show_arrows": True, "show_dots": True,
            }, row_key="craft_hero", row_span=6, semantic_slot_key="hero.primary"),
            PresetSectionEntry("image_text", settings={
                "title": "از کارگاه تا خانهٔ شما", "body_html": "<p>با دنیای دست‌سازه‌ها آشنا شوید.</p>",
            }, row_key="craft_hero", row_span=6, semantic_slot_key="hero.secondary"),
            PresetSectionEntry("category_grid", settings={
                "title": "دسته‌بندی محصولات", "heading_style": "decorative",
                "heading_caption": "Product categories", "display_mode": "photo_cards",
                "photo_frame": "organic", "photo_label_placement": "overlap", "item_limit": 5,
                "design": {"columns_desktop": 5, "columns_tablet": 3, "columns_mobile": 2},
            }, semantic_slot_key="categories.primary"),
            PresetSectionEntry("product_section", settings={
                "title": "منتخب دست‌سازه‌ها", "subtitle": "Shop favorites", "heading_style": "decorative",
                "data_source": "newest", "display_mode": "grid", "item_limit": 8, "show_view_all": True,
                "desktop_columns": 6, "tablet_columns": 4, "mobile_columns": 2, "grid_tablet_breakpoint": "1024",
                **_CARD_PRESENTATION, "card": _CARD,
            }, semantic_slot_key="products.featured"),
            PresetSectionEntry("image_text", settings={
                "title": "یک دلخوشی کوچک", "body_html": "<p>برای هدیه‌های کوچک و لحظه‌های روزمره.</p>",
                "image_position": "left",
            }, semantic_slot_key="promo.primary"),
            PresetSectionEntry("testimonials", settings={
                "style": "image_carousel", "heading_style": "decorative", "heading_caption": "Customer stories",
            }, semantic_slot_key="content.testimonials"),
            PresetSectionEntry("faq", settings={
                "heading_style": "decorative", "heading_caption": "Frequently asked questions",
            }, semantic_slot_key="content.faq"),
        ),
    },
)
register_layout_preset(_CRAFT_V1)
_hero, _story, *home_sections = _CRAFT_V1.pages["home"]
_CRAFT_V2 = replace(
    _CRAFT_V1,
    version="2",
    allow_historical_selection=True,
    header={
        **_CRAFT_V1.header,
        "geometry": {
            **_CRAFT_V1.header["geometry"],
            "card_height": 60, "card_pill_gap": 0, "card_padding": 4, "logo_height": 36,
        },
    },
    pages={
        **_CRAFT_V1.pages,
        "home": (
            replace(
                _hero,
                settings={**_hero.settings, "slider_ratio_mobile": "1.15", "slider_height_mode": "tall"},
                container_settings={"content_width": "full", "gap": 0, "height_mode": "equal", "mobile_mode": "stack_phone"},
            ),
            _story,
            *home_sections,
        ),
    },
)
register_layout_preset(_CRAFT_V2)

_hero_v2, *_home_v2 = _CRAFT_V2.pages["home"]
_CRAFT_V3 = replace(
    _CRAFT_V2,
    version="3",
    allow_historical_selection=True,
    pages={
        **_CRAFT_V2.pages,
        "home": (
            replace(_hero_v2, container_settings={**_hero_v2.container_settings, "second_cell_weight": 106}),
            *_home_v2,
        ),
    },
)
register_layout_preset(_CRAFT_V3)

_hero_v3, _story_v3, *_home_v3 = _CRAFT_V3.pages["home"]
register_layout_preset(replace(
    _CRAFT_V3,
    version="4",
    allow_historical_selection=False,
    pages={
        **_CRAFT_V3.pages,
        "home": (
            replace(_hero_v3, container_settings={**_hero_v3.container_settings, "overlay_header": True}),
            replace(_story_v3, settings={**_story_v3.settings, "block_style": "story"}),
            *_home_v3,
        ),
    },
))
