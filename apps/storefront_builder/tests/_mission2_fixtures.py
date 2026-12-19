"""Deterministic, synthetic storefronts for the Mission 2 acceptance matrix."""
from hashlib import sha256
from html import escape
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image, ImageDraw


PRODUCTS = {
    "clothing_fashion": ("کت لینن", "Linen jacket"),
    "watches_luxury": ("ساعت مکانیکی", "Mechanical watch"),
    "home_appliances_hvac": ("تهویه اینورتر", "Inverter air conditioner"),
    "electronics": ("هدفون بی‌سیم", "Wireless headset"),
    "furniture_home_decor": ("صندلی چوب راش", "Beech chair"),
    "grocery_food": ("سبد میوه فصل", "Seasonal fruit box"),
}

HERO_LAYOUTS = {
    "clothing_fashion": "display:flex;flex-direction:row;align-items:center;gap:24px;",
    "watches_luxury": "display:flex;flex-direction:column;align-items:center;text-align:center;",
    "home_appliances_hvac": "display:grid;grid-template-columns:2fr 1fr;gap:16px;",
    "electronics": "display:grid;grid-template-columns:1fr 2fr;gap:16px;",
    "furniture_home_decor": "display:flex;flex-direction:row-reverse;align-items:center;gap:24px;",
    "grocery_food": "display:flex;flex-direction:column;align-items:stretch;",
}

CUSTOM_FA = {
    "/size-guide": "راهنمای اندازه", "/authentication": "اصالت کالا",
    "/installation": "نصب و راه‌اندازی", "/deals": "پیشنهادها",
    "/support": "پشتیبانی", "/rooms": "اتاق‌ها", "/care-guide": "راهنمای نگهداری",
    "/fresh-deals": "پیشنهادهای تازه", "/delivery-zones": "مناطق ارسال",
}


def scenario_options(fixture, locale):
    primary, accent, background = (value.strip() for value in fixture["color_preferences"].split(","))
    return {
        "palette": {"primary": primary, "accent": accent, "background": background},
        "template_name": fixture[f"template_name_{locale}"],
        "industry": fixture[f"industry_{locale}"],
        "business_description": fixture[f"business_desc_{locale}"],
        "target_audience": fixture[f"target_audience_{locale}"],
        "store_identity": fixture[f"store_identity_{locale}"],
        "style": fixture[f"style_{locale}"],
        "color_preferences": fixture["color_preferences"],
        "typography_preferences": fixture[f"typography_{locale}"],
        "store_locale": locale,
        "direction": "rtl" if locale == "fa" else "ltr",
        "pages": fixture["pages"],
        "requested_elements": fixture["requested_elements"],
        "requested_bindings": fixture["requested_bindings"],
    }


def _visual(industry, asset, palette):
    width, height = map(int, asset["aspect_ratio"].split(":"))
    scale = max(1, 640 // width)
    width, height = width * scale, height * scale
    picture = Image.new("RGB", (width, height), palette["background"])
    canvas = ImageDraw.Draw(picture)
    primary, accent = palette["primary"], palette["accent"]
    x, y, r = width // 2, height // 2, min(width, height) // 5
    canvas.rectangle((0, y + r, width, height), fill=palette["secondary"])
    if industry == "clothing_fashion":
        canvas.polygon([(x-r, y-2*r), (x-2*r, y-r), (x-r, y), (x-r, y+r), (x+r, y+r),
                        (x+r, y), (x+2*r, y-r), (x+r, y-2*r)], fill=primary, outline=accent, width=5)
    elif industry == "watches_luxury":
        canvas.rounded_rectangle((x-r//2, 0, x+r//2, height), radius=18, fill=primary)
        canvas.ellipse((x-r, y-r, x+r, y+r), fill=accent, outline=primary, width=5)
        canvas.line((x, y-r//2, x, y, x+r//2, y+r//4), fill=primary, width=7)
    elif industry == "home_appliances_hvac":
        canvas.rounded_rectangle((x-2*r, y-r, x+2*r, y+r), radius=22, fill=accent, outline=primary, width=6)
        for offset in range(2, 7):
            canvas.line((x-r, y+offset*8, x+2*r-25, y+offset*8), fill=primary, width=4)
    elif industry == "electronics":
        canvas.arc((x-r, y-r, x+r, y+r), 180, 360, fill=primary, width=18)
        for dx in (-r, r):
            canvas.rounded_rectangle((x+dx-18, y-10, x+dx+18, y+r), radius=14, fill=accent)
    elif industry == "furniture_home_decor":
        canvas.rounded_rectangle((x-r, y-r, x+r, y+r//2), radius=28, fill=accent)
        canvas.rectangle((x-r, y, x+r, y+r//2), fill=primary)
        for dx in (-r, r):
            canvas.line((x+dx, y, x+dx, y+r), fill=primary, width=12)
    else:
        for dx, dy in [(-r, 0), (0, -r//2), (r, 0)]:
            canvas.ellipse((x+dx-r//2, y+dy-r//2, x+dx+r//2, y+dy+r//2), fill=accent, outline=primary, width=4)
        canvas.polygon([(x-r*2, y), (x+r*2, y), (x+r, y+r), (x-r, y+r)], fill=primary)
    output = BytesIO()
    picture.save(output, format={"image/webp": "WEBP", "image/jpeg": "JPEG"}[asset["format"]])
    return output.getvalue()


def storefront_zip(contract, industry):
    brief = contract["layer_2_store_brief"]
    identity = brief["business_identity"]
    locale, direction = identity["store_locale"], identity["direction"]
    fa = locale == "fa"
    name, description, promise = (escape(identity[key]) for key in ("template_name", "business_description", "store_identity"))
    product = PRODUCTS[industry][0 if fa else 1]
    palette = brief["design_system"]["palette"]
    pages = brief["page_inventory"]
    assets = brief["asset_manifest"]
    files = {a["relative_path"]: _visual(industry, a, palette) for a in assets}
    var_lines = "".join(f"--{name}:{value};" for name, value in palette.items())
    files["assets/style.css"] = f"""
:root {{{var_lines}}}
body {{margin:0; color:var(--text); background:var(--background); font-family:{'Vazirmatn' if fa else 'Arial'}, sans-serif;}}
header, footer {{padding:16px; background:var(--surface); color:var(--text);}}
header nav {{display:flex; flex-wrap:wrap; gap:10px;}}
.page-section {{padding:16px;}}
.hero {{{HERO_LAYOUTS[industry]} padding:24px;}}
.hero-image, .category-image, .product-image {{width:100%; border-radius:8px;}}
.catalog {{display:grid;grid-template-columns:1fr 1fr;gap:16px;}}
.card {{padding:12px;background:var(--surface);border-radius:8px;}}
@media (max-width: 1024px) {{
  .hero {{display:flex;flex-direction:column;padding:12px;}}
}}
@media (max-width: 640px) {{
  .catalog {{grid-template-columns:1fr;}}
}}
""".strip().encode()
    names = {page["canonical_route"]: escape(
        CUSTOM_FA.get(page["canonical_route"], page["name_fa"]) if fa else page["name_en"]
    ) for page in pages}
    main_links = " ".join(f'<a href="{p["exact_html_filename"]}">{names[p["canonical_route"]]}</a>'
                          for p in pages if p["canonical_route"] in ("/", "/products", "/collections", "/about", "/rooms"))
    footer_links = " ".join(f'<a href="{p["exact_html_filename"]}">{names[p["canonical_route"]]}</a>'
                            for p in pages if p["canonical_route"] not in ("/", "/products", "/product-detail"))
    search = "جستجو" if fa else "Search"
    account = "حساب کاربری" if fa else "Account"
    cart = "سبد خرید" if fa else "Cart"
    header = (f'<header data-r4-region="header"><a href="index.html" data-r4-element="logo">{name}</a>'
              f'<nav>{main_links}</nav><input type="search" placeholder="{search}">'
              f'<a href="/account/" data-r4-element="account">{account}</a>'
              f'<a href="/cart/" data-r4-element="cart">{cart}</a></header>')
    footer = f'<footer data-r4-region="footer"><p>{promise}</p><nav>{footer_links}</nav></footer>'
    sample_cards = "".join(
        f'<article class="card" data-product-slot="{slot}">'
        f'<img class="product-image" src="assets/images/product-sample-0{slot + 1}.jpg" alt="{product}" data-r4-element="product_image">'
        f'<h3 data-r4-element="product_title">{product}</h3><span data-r4-element="product_price"></span>'
        f'<a href="product-detail.html">{("جزئیات" if fa else "Details")}</a>'
        f'<button data-r4-element="add_to_cart">{cart}</button></article>'
        for slot in range(4)
    )
    for page in pages:
        route = page["canonical_route"]
        extras = "".join(
            f'<img class="category-image" src="{a["relative_path"]}" alt="{names[route]}">'
            for a in assets if a["target_page"] == page["exact_html_filename"]
            and not a["asset_id"].startswith(("hero", "product-sample"))
        )
        heading = f'<h1>{names[route]}</h1>'
        if route == "/":
            body = (
                f'<section class="hero"><div><h1>{name}</h1><p>{description}</p>'
                f'<a href="products.html">{names["/products"]}</a></div>'
                f'<img class="hero-image" src="assets/images/hero-main.webp" alt="{product}"></section>'
                f'<section class="page-section"><h2>{promise}</h2>{extras}</section>'
                f'<section class="catalog">{sample_cards}</section>'
            )
        elif route == "/products":
            body = (f'<section class="page-section">{heading}<div data-r4-element="catalog_filters"></div>'
                    '<div data-r4-element="catalog_grid"></div><div data-r4-element="catalog_pagination"></div></section>')
        elif route == "/product-detail":
            markers = "".join(f'<div data-r4-element="{marker}"></div>' for marker in page["native_elements"])
            body = f'<section class="page-section">{heading}{markers}</section>'
        else:
            body = f'<section class="page-section">{heading}<p>{description}</p>{extras}<a href="products.html">{names["/products"]}</a></section>'
        html = (
            f'<!doctype html><html lang="{locale}" dir="{direction}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{name}</title>'
            f'<link rel="stylesheet" href="assets/style.css"></head><body>{header}<main>{body}</main>{footer}</body></html>'
        )
        files[page["exact_html_filename"]] = html.encode()
    manifest = {
        "canonical_contract_digest": contract["canonical_contract_digest"],
        "assets": "Original synthetic test illustrations",
        "files": {path: sha256(data).hexdigest() for path, data in files.items()},
    }
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for path, data in sorted(files.items()):
            archive.writestr(ZipInfo(path), data, compress_type=ZIP_DEFLATED)
    return output.getvalue(), manifest
