#!/usr/bin/env python3
"""Build the three official RastiSi working reference HTML/ZIP template packages.

Reference A: Persian luxury watch store (RTL, warm luxury palette, Master portable)
Reference B: Modern electronics store (dark-navy/teal palette, catalog filtering, Master portable)
Reference C: Private store-specific boutique design (Customer Studio private import)
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "docs" / "standard" / "reference_packages"


def _make_artwork_png(width: int, height: int, bg: tuple[int, int, int], accent: tuple[int, int, int], accent2: tuple[int, int, int], style: str = "luxury") -> bytes:
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    # Subtle layered geometric composition so previews look like real editorial banners/cards
    draw.rectangle([0, int(height * 0.78), width, height], fill=accent2)
    if style == "luxury":
        cx, cy = int(width * 0.5), int(height * 0.44)
        r = int(min(width, height) * 0.28)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=accent, width=6)
        draw.ellipse([cx - r + 14, cy - r + 14, cx + r - 14, cy + r - 14], outline=accent, width=2)
        draw.line([cx, cy, cx, cy - int(r * 0.58)], fill=accent, width=4)
        draw.line([cx, cy, cx + int(r * 0.42), cy + int(r * 0.16)], fill=accent, width=3)
    elif style == "tech":
        pad = int(min(width, height) * 0.14)
        draw.rounded_rectangle([pad, pad, width - pad, int(height * 0.72)], radius=18, outline=accent, width=4)
        for i in range(3):
            y = pad + 26 + i * 24
            draw.line([pad + 24, y, width - pad - 24 - i * 30, y], fill=accent, width=3)
    else:
        for i in range(4):
            inset = 20 + i * 18
            draw.rectangle([inset, inset, width - inset, int(height * 0.72) - i * 8], outline=accent, width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_reference_a_luxury_watch_zip() -> bytes:
    """Reference A — Persian luxury watch store (RTL, warm luxury palette, WCAG AA contrast)."""
    hero_png = _make_artwork_png(960, 520, (28, 22, 18), (212, 168, 92), (46, 36, 28), style="luxury")
    cat_classic = _make_artwork_png(480, 360, (38, 30, 24), (212, 168, 92), (58, 45, 34), style="luxury")
    cat_chrono = _make_artwork_png(480, 360, (24, 30, 36), (196, 154, 82), (40, 48, 56), style="luxury")
    atelier_png = _make_artwork_png(800, 440, (44, 34, 26), (222, 184, 110), (28, 22, 18), style="luxury")

    css = """:root {
  --primary: #2B2118;
  --secondary: #5C4328;
  --accent: #7A4B1E;
  --background: #FAF7F2;
  --surface: #FFFFFF;
  --text: #1F1812;
  --muted: #5C5146;
  --border: #E5DDD2;
  --success: #166534;
  --warning: #92400E;
  --error: #991B1B;
}
body { background-color: var(--background); color: var(--text); font-family: 'Vazirmatn', sans-serif; direction: rtl; margin: 0; line-height: 1.7; }
header { background-color: var(--surface); border-bottom-width: 1px; border-bottom-style: solid; border-bottom-color: var(--border); padding: 16px 28px; display: flex; justify-content: space-between; align-items: center; gap: 16px; }
.brand-link { font-size: 20px; font-weight: 700; color: var(--primary); text-decoration: none; }
nav { display: flex; gap: 18px; align-items: center; }
.nav-link { color: var(--text); text-decoration: none; font-size: 14px; font-weight: 500; }
.header-actions { display: flex; gap: 12px; align-items: center; }
.hero { background-color: var(--primary); color: #FFFFFF; padding: 40px 28px; display: grid; grid-template-columns: 1fr 1fr; gap: 28px; align-items: center; }
.hero-title { font-size: 32px; font-weight: 700; color: #FFFFFF; margin: 0 0 12px 0; }
.hero-sub { font-size: 15px; color: #EFE6D8; margin: 0 0 20px 0; }
.btn-gold { background-color: var(--accent); color: #FFFFFF; padding: 12px 24px; border-radius: 8px; text-decoration: none; font-weight: 600; }
.trust-bar { background-color: var(--surface); border-bottom-width: 1px; border-bottom-style: solid; border-bottom-color: var(--border); padding: 16px 28px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; text-align: center; }
.section-block { padding: 32px 28px; }
.section-title { font-size: 22px; font-weight: 700; color: var(--primary); margin: 0 0 18px 0; }
.watch-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; }
.product-card { background-color: var(--surface); border-width: 1px; border-style: solid; border-color: var(--border); border-radius: 14px; padding: 16px; display: flex; flex-direction: column; gap: 10px; }
.card-cta { background-color: var(--primary); color: #FFFFFF; padding: 10px 16px; border-radius: 8px; font-weight: 600; }
.cat-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 20px; }
.cat-card { background-color: var(--surface); border-width: 1px; border-style: solid; border-color: var(--border); border-radius: 14px; padding: 16px; display: flex; flex-direction: column; gap: 10px; }
.pdp-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 28px; padding: 28px; background-color: var(--surface); border-radius: 16px; }
footer { background-color: var(--primary); color: #FAF7F2; padding: 32px 28px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; }
.footer-link { color: #EFE6D8; text-decoration: none; font-size: 13px; }
@media (max-width: 1024px) { .hero, .pdp-grid { grid-template-columns: 1fr; } .watch-grid { grid-template-columns: repeat(2, 1fr); } footer { grid-template-columns: 1fr; } }
@media (max-width: 640px) { .watch-grid, .cat-grid, .trust-bar { grid-template-columns: 1fr; } header { flex-wrap: wrap; } }
"""

    header_html = """<header>
  <a class="store-logo brand-link" href="index.html">گالری ساعت زرین</a>
  <nav>
    <a class="nav-link" href="index.html">خانه</a>
    <a class="nav-link" href="products.html">کالکشن ساعت</a>
    <a class="nav-link" href="categories.html">دسته‌بندی‌ها</a>
    <a class="nav-link" href="/cart/">سبد خرید</a>
    <a class="nav-link" href="/account/">حساب کاربری</a>
  </nav>
  <div class="header-actions">
    <div class="store-search" data-r4-element="search">جستجو</div>
    <div class="store-account">حساب</div>
    <div class="store-cart">سبد خرید</div>
  </div>
</header>"""

    footer_html = """<footer>
  <div>
    <h3>گالری ساعت زرین</h3>
    <p>نماینده رسمی ساعت‌های مکانیکی و کلاسیک با ضمانت اصالت و گارانتی پنج‌ساله.</p>
  </div>
  <div>
    <h4>دسترسی سریع</h4>
    <a class="footer-link" href="products.html">همه ساعت‌ها</a>
    <a class="footer-link" href="categories.html">دسته‌بندی‌ها</a>
    <a class="footer-link" href="/cart/">سبد خرید</a>
    <a class="footer-link" href="/checkout/">تسویه‌حساب</a>
  </div>
  <div>
    <h4>پشتیبانی</h4>
    <p>تهران، خیابان فرشته · ۰۲۱-۲۲۰۰۰۰۰۰</p>
  </div>
</footer>"""

    index_html = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>گالری ساعت زرین — ساعت‌های لوکس و کلاسیک</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
{header_html}
<main>
  <section class="hero">
    <div>
      <h1 class="hero-title">اصالت زمان در دستان شما</h1>
      <p class="hero-sub">مجموعه منتخب ساعت‌های اتوماتیک سوئیسی و کرنوگراف‌های کلاسیک با شناسنامه رسمی و بسته‌بندی تشریفاتی.</p>
      <a class="btn-gold" href="products.html">مشاهده کالکشن ۱۴۰۵</a>
    </div>
    <img src="assets/hero-watch.png" alt="ساعت مکانیکی لوکس زرین">
  </section>
  <section class="trust-bar">
    <div><strong>ضمانت اصالت ۵ ساله</strong><p>کارت گارانتی بین‌المللی</p></div>
    <div><strong>ارسال بیمه‌شده رایگان</strong><p>تحویل ویژه در سراسر کشور</p></div>
    <div><strong>مشاوره تخصصی ساعت‌شناسی</strong><p>همراهی کارشناسان پیش از خرید</p></div>
  </section>
  <section class="section-block">
    <h2 class="section-title">شاهکارهای منتخب</h2>
    <div class="watch-grid">
      <article class="product-card" data-product-slot="0">
        <div data-r4-element="product_image"></div>
        <h3 data-r4-element="product_title">ساعت اتوماتیک کرنومتر کلاسیک</h3>
        <span data-r4-element="product_price">۴۸,۵۰۰,۰۰۰ تومان</span>
        <span data-r4-element="product_old_price">۵۲,۰۰۰,۰۰۰ تومان</span>
        <button class="card-cta" data-r4-element="add_to_cart">افزودن به سبد خرید</button>
        <button data-r4-element="wishlist">افزودن به علاقه‌مندی‌ها</button>
      </article>
      <article class="product-card" data-product-slot="1">
        <div data-r4-element="product_image"></div>
        <h3 data-r4-element="product_title">کرنوگراف رزگلد بند چرم طبیعی</h3>
        <span data-r4-element="product_price">۶۴,۰۰۰,۰۰۰ تومان</span>
        <button class="card-cta" data-r4-element="add_to_cart">افزودن به سبد خرید</button>
        <button data-r4-element="wishlist">افزودن به علاقه‌مندی‌ها</button>
      </article>
      <article class="product-card" data-product-slot="2">
        <div data-r4-element="product_image"></div>
        <h3 data-r4-element="product_title">ساعت غواصی سرامیکی ضدآب</h3>
        <span data-r4-element="product_price">۳۹,۲۰۰,۰۰۰ تومان</span>
        <button class="card-cta" data-r4-element="add_to_cart">افزودن به سبد خرید</button>
        <button data-r4-element="wishlist">افزودن به علاقه‌مندی‌ها</button>
      </article>
    </div>
  </section>
  <section class="section-block">
    <h2 class="section-title">کارگاه و اصالت ساخت</h2>
    <div class="cat-grid">
      <img src="assets/atelier.png" alt="کارگاه ساعت‌سازی">
      <div>
        <h3>مهندسی دقیق و خدمات پس از فروش مادام‌العمر</h3>
        <p>تمامی ساعت‌های ارائه‌شده در گالری زرین پیش از تحویل توسط استادکاران مجرب کالیبره و بررسی می‌شوند.</p>
        <a class="btn-gold" href="categories.html">کاوش در دسته‌بندی‌ها</a>
      </div>
    </div>
  </section>
</main>
{footer_html}
</body>
</html>"""

    products_html = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>کالکشن ساعت‌ها — گالری زرین</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
{header_html}
<main class="section-block">
  <h1 class="section-title">فهرست کامل ساعت‌های لوکس</h1>
  <div data-r4-element="catalog_filters"></div>
  <div data-r4-element="catalog_grid"></div>
  <div data-r4-element="catalog_pagination"></div>
</main>
{footer_html}
</body>
</html>"""

    pdp_html = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>جزئیات ساعت — گالری زرین</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
{header_html}
<main class="section-block">
  <div data-r4-element="product_breadcrumbs"></div>
  <section class="pdp-grid">
    <div data-r4-element="product_gallery"></div>
    <div>
      <h1 data-r4-element="product_title">ساعت مکانیکی نمونه</h1>
      <div data-r4-element="product_price">۴۸,۵۰۰,۰۰۰ تومان</div>
      <div data-r4-element="product_stock">موجود در گالری</div>
      <div data-r4-element="product_variants"></div>
      <div data-r4-element="product_quantity"></div>
      <button class="card-cta" data-r4-element="add_to_cart">افزودن به سبد خرید</button>
      <button data-r4-element="wishlist">ذخیره در علاقه‌مندی‌ها</button>
    </div>
  </section>
  <section class="section-block">
    <div data-r4-element="product_description"></div>
    <div data-r4-element="product_attributes"></div>
    <div data-r4-element="related_products"></div>
  </section>
</main>
{footer_html}
</body>
</html>"""

    categories_html = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>دسته‌بندی ساعت‌ها — گالری زرین</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
{header_html}
<main class="section-block">
  <h1 class="section-title">دسته‌بندی‌های تخصصی</h1>
  <div class="cat-grid">
    <article class="cat-card">
      <img src="assets/cat-classic.png" alt="ساعت‌های کلاسیک">
      <h2>ساعت‌های کلاسیک و رسمی</h2>
      <p>طراحی ظریف برای مجالس و استایل رسمی.</p>
      <a class="btn-gold" href="products.html">مشاهده مدل‌ها</a>
    </article>
    <article class="cat-card">
      <img src="assets/cat-chrono.png" alt="ساعت‌های کرنوگراف">
      <h2>کرنوگراف و اسپرت</h2>
      <p>دقت زمان‌سنجی بالا همراه با بدنه مقاوم استیل و سرامیک.</p>
      <a class="btn-gold" href="products.html">مشاهده مدل‌ها</a>
    </article>
  </div>
</main>
{footer_html}
</body>
</html>"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("assets/style.css", css)
        zf.writestr("assets/hero-watch.png", hero_png)
        zf.writestr("assets/cat-classic.png", cat_classic)
        zf.writestr("assets/cat-chrono.png", cat_chrono)
        zf.writestr("assets/atelier.png", atelier_png)
        zf.writestr("index.html", index_html)
        zf.writestr("products.html", products_html)
        zf.writestr("product-detail.html", pdp_html)
        zf.writestr("categories.html", categories_html)
    return buf.getvalue()


def build_reference_b_modern_electronics_zip() -> bytes:
    """Reference B — Modern electronics store (distinct tech identity, responsive catalog & filtering)."""
    hero_png = _make_artwork_png(960, 500, (13, 27, 42), (45, 212, 191), (27, 38, 59), style="tech")
    promo_png = _make_artwork_png(640, 360, (15, 23, 42), (56, 189, 248), (30, 41, 59), style="tech")

    css = """:root {
  --primary: #0F172A;
  --secondary: #1E293B;
  --accent: #0F766E;
  --background: #F1F5F9;
  --surface: #FFFFFF;
  --text: #0F172A;
  --muted: #475569;
  --border: #CBD5E1;
  --success: #15803D;
  --warning: #B45309;
  --error: #B91C1C;
}
body { background-color: var(--background); color: var(--text); font-family: 'Vazirmatn', sans-serif; direction: rtl; margin: 0; }
header { background-color: var(--primary); color: #FFFFFF; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; gap: 16px; }
.logo-tech { color: #FFFFFF; font-size: 20px; font-weight: 700; text-decoration: none; }
nav { display: flex; gap: 16px; align-items: center; }
.nav-a { color: #E2E8F0; text-decoration: none; font-size: 14px; }
.hero-tech { background-color: var(--secondary); color: #FFFFFF; padding: 36px 24px; display: grid; grid-template-columns: 1fr 1fr; gap: 24px; align-items: center; }
.btn-tech { background-color: var(--accent); color: #FFFFFF; padding: 12px 22px; border-radius: 10px; text-decoration: none; font-weight: 600; }
.grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; padding: 24px; }
.product-card { background-color: var(--surface); border-width: 1px; border-style: solid; border-color: var(--border); border-radius: 12px; padding: 14px; display: flex; flex-direction: column; gap: 8px; }
.pdp-wrap { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; padding: 24px; background-color: var(--surface); border-radius: 14px; }
.sec { padding: 24px; }
footer { background-color: var(--primary); color: #E2E8F0; padding: 28px 24px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }
@media (max-width: 1024px) { .hero-tech, .pdp-wrap { grid-template-columns: 1fr; } .grid-4 { grid-template-columns: repeat(2, 1fr); } footer { grid-template-columns: 1fr; } }
@media (max-width: 640px) { .grid-4 { grid-template-columns: 1fr; } header { flex-wrap: wrap; } }
"""

    header_html = """<header>
  <a class="store-logo logo-tech" href="index.html">تک‌نوآ دیجیتال</a>
  <nav>
    <a class="nav-a" href="index.html">خانه</a>
    <a class="nav-a" href="products.html">محصولات دیجیتال</a>
    <a class="nav-a" href="/cart/">سبد خرید</a>
    <a class="nav-a" href="/checkout/">تسویه‌حساب</a>
  </nav>
  <div class="store-search" data-r4-element="search">جستجوی گجت...</div>
  <div class="store-cart">سبد</div>
</header>"""

    footer_html = """<footer>
  <div><h3>تک‌نوآ دیجیتال</h3><p>فروشگاه تخصصی لپ‌تاپ، موبایل و تجهیزات هوشمند با گارانتی معتبر.</p></div>
  <div><h4>صفحات کاربردی</h4><a class="nav-a" href="products.html">کاتالوگ محصولات</a><a class="nav-a" href="/account/">حساب کاربری</a></div>
  <div><h4>تماس</h4><p>پشتیبانی ۷ روز هفته</p></div>
</footer>"""

    cards_html = "\n".join(
        f"""      <article class="product-card" data-product-slot="{idx}">
        <div data-r4-element="product_image"></div>
        <h3 data-r4-element="product_title">گجت هوشمند سری {idx + 1}</h3>
        <span data-r4-element="product_price">{12 + idx * 4},900,000 تومان</span>
        <span data-r4-element="product_discount">۱۰٪ تخفیف</span>
        <button class="btn-tech" data-r4-element="add_to_cart">خرید سریع</button>
      </article>"""
        for idx in range(4)
    )

    index_html = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>تک‌نوآ دیجیتال — فروشگاه مدرن الکترونیک</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
{header_html}
<main>
  <section class="hero-tech">
    <div>
      <h1>نسل تازه تجهیزات هوشمند و دیجیتال</h1>
      <p>مقایسه تخصصی مشخصات فنی، ارسال سریع و ضمانت رجیستری رسمی.</p>
      <a class="btn-tech" href="products.html">مشاهده کاتالوگ و فیلترها</a>
    </div>
    <img src="assets/hero-tech.png" alt="تجهیزات دیجیتال مدرن">
  </section>
  <section class="sec">
    <h2>پرفروش‌ترین محصولات دیجیتال</h2>
    <div class="grid-4">
{cards_html}
    </div>
  </section>
  <section class="sec">
    <div class="hero-tech">
      <div>
        <h2>پیشنهاد ویژه گیمینگ و مهندسی</h2>
        <p>سیستم‌های منتخب با پردازنده‌های نسل جدید و تخفیف نقدی.</p>
        <a class="btn-tech" href="products.html">مشاهده پیشنهادها</a>
      </div>
      <img src="assets/promo-tech.png" alt="پیشنهاد ویژه دیجیتال">
    </div>
  </section>
</main>
{footer_html}
</body>
</html>"""

    products_html = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>کاتالوگ و فیلتر محصولات — تک‌نوآ</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
{header_html}
<main class="sec">
  <h1>فیلتر و جستجوی محصولات دیجیتال</h1>
  <div data-r4-element="catalog_filters"></div>
  <div data-r4-element="catalog_grid"></div>
  <div data-r4-element="catalog_pagination"></div>
</main>
{footer_html}
</body>
</html>"""

    pdp_html = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>مشخصات فنی محصول — تک‌نوآ</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
{header_html}
<main class="sec">
  <div data-r4-element="product_breadcrumbs"></div>
  <section class="pdp-wrap">
    <div data-r4-element="product_gallery"></div>
    <div>
      <h1 data-r4-element="product_title">محصول دیجیتال نمونه</h1>
      <div data-r4-element="product_price">۱۹,۵۰۰,۰۰۰ تومان</div>
      <div data-r4-element="product_variants"></div>
      <div data-r4-element="product_quantity"></div>
      <button class="btn-tech" data-r4-element="add_to_cart">افزودن به سبد خرید</button>
    </div>
  </section>
  <section class="sec">
    <div data-r4-element="product_description"></div>
    <div data-r4-element="product_attributes"></div>
    <div data-r4-element="related_products"></div>
  </section>
</main>
{footer_html}
</body>
</html>"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("assets/style.css", css)
        zf.writestr("assets/hero-tech.png", hero_png)
        zf.writestr("assets/promo-tech.png", promo_png)
        zf.writestr("index.html", index_html)
        zf.writestr("products.html", products_html)
        zf.writestr("product-detail.html", pdp_html)
    return buf.getvalue()


def build_reference_c_private_store_zip() -> bytes:
    """Reference C — Private store-specific boutique design for direct Customer Studio import."""
    banner_png = _make_artwork_png(880, 440, (24, 58, 55), (239, 214, 172), (16, 40, 38), style="boutique")

    css = """:root {
  --primary: #183A37;
  --secondary: #2B5954;
  --accent: #8C4A27;
  --background: #FBF9F5;
  --surface: #FFFFFF;
  --text: #1A2421;
  --muted: #4E5E59;
  --border: #DCE4E0;
}
body { background-color: var(--background); color: var(--text); font-family: 'Vazirmatn', sans-serif; direction: rtl; margin: 0; }
header { background-color: var(--surface); border-bottom-width: 1px; border-bottom-style: solid; border-bottom-color: var(--border); padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
nav { display: flex; gap: 16px; }
.hero-priv { background-color: var(--primary); color: #FFFFFF; padding: 32px 24px; display: grid; grid-template-columns: 1fr 1fr; gap: 24px; align-items: center; }
.btn-priv { background-color: var(--accent); color: #FFFFFF; padding: 10px 20px; border-radius: 8px; text-decoration: none; font-weight: 600; }
.cards { display: grid; grid-template-columns: repeat(2, 1fr); gap: 18px; padding: 24px; }
.product-card { background-color: var(--surface); border-width: 1px; border-style: solid; border-color: var(--border); border-radius: 12px; padding: 16px; display: flex; flex-direction: column; gap: 8px; }
footer { background-color: var(--primary); color: #FBF9F5; padding: 20px 24px; text-align: center; }
@media (max-width: 768px) { .hero-priv, .cards { grid-template-columns: 1fr; } }
"""

    index_html = """<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>بوتیک اختصاصی عطر و چای سبز</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
<header>
  <a class="store-logo" href="index.html">بوتیک اختصاصی سرو</a>
  <nav>
    <a href="index.html">خانه</a>
    <a href="products.html">محصولات</a>
    <a href="/cart/">سبد خرید</a>
  </nav>
  <div class="store-cart">سبد خرید</div>
</header>
<main>
  <section class="hero-priv">
    <div>
      <h1>طراحی اختصاصی فروشگاه سرو</h1>
      <p>این بسته مستقیماً در Customer Studio وارد می‌شود و در کتابخانه خصوصی فروشگاه باقی می‌ماند.</p>
      <a class="btn-priv" href="products.html">مشاهده محصولات فروشگاه</a>
    </div>
    <img src="assets/banner.png" alt="بنر اختصاصی فروشگاه سرو">
  </section>
  <section class="cards">
    <article class="product-card" data-product-slot="0">
      <div data-r4-element="product_image"></div>
      <h3 data-r4-element="product_title">محصول اختصاصی اول</h3>
      <span data-r4-element="product_price">۱,۲۵۰,۰۰۰ تومان</span>
      <button class="btn-priv" data-r4-element="add_to_cart">افزودن به سبد</button>
    </article>
    <article class="product-card" data-product-slot="1">
      <div data-r4-element="product_image"></div>
      <h3 data-r4-element="product_title">محصول اختصاصی دوم</h3>
      <span data-r4-element="product_price">۹۸۰,۰۰۰ تومان</span>
      <button class="btn-priv" data-r4-element="add_to_cart">افزودن به سبد</button>
    </article>
  </section>
</main>
<footer><p>فروشگاه اختصاصی سرو — تمامی حقوق محفوظ است</p></footer>
</body>
</html>"""

    products_html = """<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>محصولات فروشگاه سرو</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
<main>
  <h1>محصولات فروشگاه سرو</h1>
  <div data-r4-element="catalog_filters"></div>
  <div data-r4-element="catalog_grid"></div>
</main>
</body>
</html>"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("assets/style.css", css)
        zf.writestr("assets/banner.png", banner_png)
        zf.writestr("index.html", index_html)
        zf.writestr("products.html", products_html)
    return buf.getvalue()


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    outputs = {
        OUT_DIR / "reference_a_persian_luxury_watch.zip": build_reference_a_luxury_watch_zip(),
        OUT_DIR / "reference_b_modern_electronics.zip": build_reference_b_modern_electronics_zip(),
        OUT_DIR / "reference_c_private_store_design.zip": build_reference_c_private_store_zip(),
    }
    for path, content in outputs.items():
        path.write_bytes(content)
        print(f"Wrote {path.relative_to(REPO_ROOT)} ({len(content)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
