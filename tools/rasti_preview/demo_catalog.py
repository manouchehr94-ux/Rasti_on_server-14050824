"""Opt-in catalog for the isolated A01 Windows and Cloud preview."""
from datetime import timedelta
from pathlib import Path
from zipfile import ZipFile


WATCHES = (
    ("ساعت کلاسیک البرز صفحه سفید", 2450000, 15, "cat-classic", 8),
    ("ساعت کلاسیک البرز بند چرمی", 2850000, 20, "cat-classic", 12),
    ("ساعت کرنوگراف کارون صفحه مشکی", 3950000, 25, "cat-chrono", 6),
    ("ساعت کرنوگراف کارون بند استیل", 4290000, 18, "cat-chrono", 9),
    ("ساعت کوارتز باران صفحه آبی", 2190000, 10, "hero-watch", 15),
    ("ساعت کوارتز باران بند قهوه‌ای", 2350000, 0, "cat-classic", 11),
    ("ساعت اسپرت کارون صفحه خاکستری", 3450000, 12, "cat-chrono", 8),
    ("ساعت مینیمال البرز صفحه نقره‌ای", 2690000, 0, "hero-watch", 10),
    ("ساعت روزمره باران بند مشکی", 1980000, 0, "cat-classic", 14),
    ("ساعت کرنوگراف کارون نسخه قدیمی", 3690000, 30, "cat-chrono", 4),
)
DEMO_MARKER = "دادهٔ آزمایشی A01 ویژهٔ پیش‌نمایش محلی"


def seed_demo_catalog():
    from django.conf import settings
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.db import connection, transaction
    from django.db.models import Q
    from django.utils import timezone

    from apps.catalog.models import Brand, Category, MerchantCollection, Product, Vendor
    from apps.catalog.services import collection_service, promotion_service
    from apps.catalog.services.inventory_service import adjust_stock_manually
    from apps.catalog.services.product_image_service import add_product_image
    from apps.stores.models import Store

    if not (settings.DEBUG and connection.vendor == "sqlite"
            and Path(connection.settings_dict["NAME"]).name == "preview.sqlite3"):
        raise RuntimeError("The A01 demo catalog requires the isolated local preview database.")

    reference = Path(__file__).resolve().parents[2] / "docs/standard/reference_packages/reference_a_persian_luxury_watch.zip"
    now = timezone.now()
    with transaction.atomic(), ZipFile(reference) as images:
        store = Store.objects.select_for_update().get(
            slug="a01-local-preview", admin_subdomain="a01-studio", status=Store.Status.ACTIVE,
        )
        vendor, _ = Vendor.objects.get_or_create(store=store, slug="a01-demo-watches", defaults={"name": "فروشنده آزمایشی A01"})
        category, _ = Category.objects.get_or_create(
            store=store, slug="a01-demo-watches", defaults={"name": "ساعت مچی (آزمایشی A01)"},
        )
        brands = [
            Brand.objects.get_or_create(store=store, slug=f"a01-demo-watch-{i}", defaults={"name": name})[0]
            for i, name in enumerate(("البرز", "کارون", "باران"), start=1)
        ]
        products = []
        created_count = 0
        for index, (name, price, percent, asset, stock) in enumerate(WATCHES, start=1):
            sku = f"A01-DEMO-WATCH-{index:02}"
            product, created = Product.objects.get_or_create(store=store, sku=sku, defaults={
                "name": name, "slug": sku.lower(), "vendor": vendor, "category": category,
                "brand": brands[(index - 1) // 2 % len(brands)], "price": price,
                "status": Product.Status.ACTIVE, "visibility": Product.Visibility.PUBLIC,
                "description": f"{DEMO_MARKER} — {name} با جعبه و دفترچهٔ راهنما. تصویر نمایشی است.",
            })
            if DEMO_MARKER not in product.description:
                continue
            if created:
                created_count += 1
                adjust_stock_manually(store=store, product=product, new_stock=stock, actor=None, note=DEMO_MARKER)
                if percent:
                    expired = index == len(WATCHES)
                    promotion_service.start_promotion(
                        store, [product], discount_percent=percent,
                        now=now - timedelta(days=2) if expired else now,
                        hours=24 if expired else 24 * 90,
                    )
            if not product.images.exists():
                upload = SimpleUploadedFile(f"{sku.lower()}.png", images.read(f"assets/{asset}.png"), content_type="image/png")
                add_product_image(product, upload, alt=product.name)
            products.append(product)
        if not MerchantCollection.objects.filter(store=store).filter(
            Q(name="کالکشن بهاری") | Q(description=DEMO_MARKER),
        ).exists():
            collection_service.create_collection(
                store, name="کالکشن بهاری", description=DEMO_MARKER,
                product_ids=[product.pk for product in products[:5]],
            )
    return created_count
