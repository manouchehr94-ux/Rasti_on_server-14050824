"""Run the craft Ready Template in an isolated, loopback-only Django instance."""

import argparse
from io import BytesIO
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--data", type=Path, default=ROOT.parent / "lelefi-qa-data")
    options = parser.parse_args()
    data = options.data.resolve()
    data.mkdir(parents=True, exist_ok=True)
    for name in (
        "DATABASE_URL", "REDIS_URL", "RASTISI_RATE_LIMIT_CACHE_URL",
        "RASTISI_OWNER_SMS_USERNAME", "RASTISI_OWNER_SMS_PASSWORD",
        "RASTISI_OWNER_SMS_API_KEY", "PAYMENT_CREDENTIAL_KEY",
    ):
        os.environ.pop(name, None)
    os.environ.update(
        DJANGO_SETTINGS_MODULE="shop_core.settings", DJANGO_DEBUG="1",
        DJANGO_ALLOWED_HOSTS="localhost,127.0.0.1,.rastisi.localhost",
        RASTISI_ENABLE_CRAFT_TEMPLATE_QA="1",
        RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
        RASTISI_OWNER_SMS_BACKEND="console",
        RASTISI_QA_PAYMENT_SIMULATOR="1",
        PAYMENTS_SIMULATION_ENABLED="1",
        RASTISI_EMAIL_PROVIDER="fake",
        DJANGO_MEDIA_ROOT=str(data / "media"),
        DJANGO_PRIVATE_MEDIA_ROOT=str(data / "private-media"),
    )
    sys.path.insert(0, str(ROOT))
    import django
    from django.conf import settings

    settings.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(data / "qa.sqlite3")}}
    settings.CACHES = {
        alias: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": f"{data}:{alias}"}
        for alias in ("default", "ratelimit")
    }
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    django.setup()
    from django.core.management import call_command

    call_command("migrate", interactive=False, verbosity=0)
    seed()
    port = options.port
    print(f"Storefront: http://pofnakh-shop.rastisi.localhost:{port}/", flush=True)
    print(f"Studio: http://pofnakh-studio.rastisi.localhost:{port}/admin-portal/storefront-builder/r4/", flush=True)
    for slug in ("clothing", "digital"):
        print(f"QA {slug}: http://{slug}-shop.rastisi.localhost:{port}/", flush=True)
        print(f"Studio {slug}: http://{slug}-studio.rastisi.localhost:{port}/admin-portal/storefront-builder/r4/", flush=True)
    call_command("runserver", f"127.0.0.1:{port}", use_reloader=False)


def seed():
    from django.db import transaction

    with transaction.atomic():
        owner = seed_store()
        seed_independent_stores(owner)


def seed_store():
    from django.contrib.auth import get_user_model
    from django.core.files.base import ContentFile
    from django.urls import reverse
    from django.utils import timezone
    from PIL import Image, ImageDraw

    from apps.catalog.models import Category, MerchantCollection, MerchantCollectionItem, Product, ProductImage, ProductVariant, Vendor
    from apps.content.models import ContentPage, HeroSlide, MediaAsset
    from apps.core.models import ShopSettings
    from apps.orders.models import PaymentGateway, ShippingMethod
    from apps.storefront_builder.layout_preset_registry import get_layout_preset
    from apps.storefront_builder.services import layout_service, preset_service, r4_mutation_service
    from apps.stores.models import Store, StoreDomain, StoreMembership

    def artwork(index, wide=False):
        width, height = (1000, 590) if wide else (520, 520)
        backgrounds = ("#ECE2D0", "#DCE5D4", "#F2D8D4", "#EADDCB", "#DBE8E3")
        foregrounds = ("#A9654C", "#688159", "#A45671", "#A07936", "#537E74")
        image = Image.new("RGB", (width, height), backgrounds[index % 5])
        draw = ImageDraw.Draw(image)
        x, y = width // 2, height // 2
        color = foregrounds[index % 5]
        draw.ellipse((x - 130, y + 95, x + 130, y + 132), fill="#CFC2B2")
        for offset in (-58, 58):
            draw.ellipse((x + offset - 31, y - 126, x + offset + 31, y - 65), fill=color)
        draw.ellipse((x - 111, y - 100, x + 111, y + 105), fill=color)
        for row in range(-65, 85, 12):
            for column in range(-74, 79, 12):
                if (column / 82) ** 2 + (row / 91) ** 2 < 1:
                    draw.arc((x + column - 4, y + row - 4, x + column + 4, y + row + 4), 0, 150, fill="#F5DFCF")
        for offset in (-35, 35):
            draw.ellipse((x + offset - 4, y - 22, x + offset + 4, y - 13), fill="#302520")
        draw.arc((x - 15, y - 15, x + 15, y + 15), 15, 165, fill="#302520", width=3)
        output = BytesIO()
        image.save(output, format="WEBP", quality=88)
        return ContentFile(output.getvalue(), name=f"qa-craft-{index}.webp")

    store, _ = Store.objects.get_or_create(
        slug="pofnakh-qa",
        defaults={"name": "پف‌نخ", "status": Store.Status.ACTIVE, "admin_subdomain": "pofnakh-studio"},
    )
    ShopSettings.provision_for(store)
    ShippingMethod.objects.get_or_create(store=store, slug="qa-post", defaults={"name": "پست آزمایشی", "cost": 45000})
    PaymentGateway.objects.get_or_create(store=store, slug="qa-simulated", defaults={"name": "پرداخت شبیه‌سازی‌شده"})
    # Repair the early local fixture, which created variants but left the parent marked simple.
    Product.objects.filter(store=store, slug="craft-item-0").update(product_type=Product.ProductType.VARIABLE)
    StoreDomain.objects.get_or_create(
        hostname="pofnakh-shop.rastisi.localhost", defaults={
            "store": store, "is_primary": True, "verified_at": timezone.now(),
            "verification_status": StoreDomain.VerificationStatus.VERIFIED,
        },
    )
    user, created = get_user_model().objects.get_or_create(username="pofnakh-owner@example.test", defaults={"is_staff": True, "email": "pofnakh-owner@example.test"})
    if created:
        from secrets import token_urlsafe
        password = token_urlsafe(12)
        user.set_password(password)
        user.save(update_fields=["password"])
        print(f"Local QA credentials: {user.username} / {password}", flush=True)
    StoreMembership.objects.get_or_create(
        store=store, user=user, defaults={
            "role": StoreMembership.Role.OWNER, "status": StoreMembership.MembershipStatus.ACTIVE,
            "accepted_at": timezone.now(),
        },
    )
    print(f"Studio path: {reverse('dashboard:storefront-builder-r4-editor')}", flush=True)
    if layout_service.get_or_create_layout(store).published_version_id:
        return user

    vendor = Vendor.objects.create(store=store, name="کارگاه آزمایشی پف‌نخ", slug="qa-workshop")
    collection = MerchantCollection.objects.create(store=store, name="هدیه‌های کارگاه", slug="workshop-gifts", image=artwork(2, wide=True))
    for index, title in enumerate(("عروسک‌های نخی", "آویز کیف", "هدیه‌های کوچک", "دکور اتاق", "دست‌سازه‌های رنگی")):
        category = Category.objects.create(store=store, name=title, slug=f"craft-{index}", image=artwork(index))
        for item in range(2):
            number = index * 2 + item
            product = Product.objects.create(
                store=store, vendor=vendor, category=category, name=f"{title} · مدل {item + 1}", slug=f"craft-item-{number}",
                sku=f"CRAFT-{number}", price=175000 + number * 22500, stock=0 if index == 2 else 6,
                product_type=Product.ProductType.VARIABLE if number == 0 else Product.ProductType.SIMPLE,
                status=Product.Status.ACTIVE, subtitle="دست‌سازهٔ فروشگاه آزمایشی",
                description="این کالا برای آزمایش کاتالوگ و خرید محلی ثبت شده است.",
            )
            ProductImage.objects.create(product=product, image=artwork(number), is_cover=True)
            if number == 0:
                ProductImage.objects.create(product=product, image=artwork(4), is_cover=False)
                for order, (label, stock) in enumerate((("زیتونی", 6), ("گلبهی", 0))):
                    ProductVariant.objects.create(
                        product=product, attribute="رنگ", value=label, stock=stock, display_order=order,
                    )
            if item == 0:
                MerchantCollectionItem.objects.create(collection=collection, product=product, order=index)

    for slug, title in (("about", "معرفی کارگاه"), ("contact", "تماس با کارگاه"), ("terms", "قوانین فروشگاه")):
        ContentPage.objects.create(
            store=store, slug=slug, title=title, body="محتوای نمونه برای آزمایش فروشگاه محلی.",
            status=ContentPage.Status.PUBLISHED, published_at=timezone.now(),
            show_in_footer=True, contact_form_enabled=slug == "contact",
        )
    draft = layout_service.get_or_create_draft(store, user=user)
    preset_service.apply_preset(draft, get_layout_preset("lelefi_craft"))
    sections = list(draft.get_page("home").sections.order_by("order", "id"))
    hero = next(section for section in sections if section.section_key == "hero_banner")
    for index in range(3):
        HeroSlide.objects.create(store=store, section=hero, desktop_image=artwork(index, wide=True), is_active=True, display_order=index)

    def patch(section, settings_patch):
        draft.refresh_from_db()
        r4_mutation_service.apply_mutation(
            store=store, actor=user, base_revision=draft.edit_revision,
            mutation={"type": "section.update_settings", "section_id": section.pk, "patch": settings_patch},
        )

    for index, section in enumerate(section for section in sections if section.section_key == "image_text"):
        asset = MediaAsset.objects.create(store=store, image=artwork(index + 3))
        patch(section, {"image_media_asset_id": asset.pk})
    testimonials = next(section for section in sections if section.section_key == "testimonials")
    review_assets = [MediaAsset.objects.create(store=store, image=artwork(index)) for index in range(3)]
    patch(testimonials, {"items": [
        {"name": f"نمونهٔ آزمایشی {index + 1}", "quote": "نمونهٔ نمایشی برای بررسی تصویر و چیدمان.",
         "image_media_asset_id": asset.pk, "image_alt": "تصویر نمونهٔ دست‌سازه"}
        for index, asset in enumerate(review_assets)
    ]})
    faq = next(section for section in sections if section.section_key == "faq")
    patch(faq, {"items": [{"question": "چطور موجودی را بررسی کنم؟", "answer": "وضعیت موجودی در صفحهٔ هر کالا نمایش داده می‌شود."}]})
    layout_service.publish(store, user=user)
    return user


def seed_independent_stores(owner):
    """Build two unrelated Ready Templates on isolated tenants using the same Studio mutations."""
    from django.utils import timezone

    from apps.catalog.models import Category, MerchantCollection, MerchantCollectionItem, Product, Vendor
    from apps.core.models import ShopSettings
    from apps.storefront_builder.services import layout_service, preset_service, r4_mutation_service
    from apps.stores.models import Store, StoreDomain, StoreMembership

    fixtures = (
        ("clothing", "پوشاک آزمایشی", "street_drop", "پیراهن کتانی", "category", "panel"),
        ("digital", "دیجیتال آزمایشی", "neon_digital_store", "هدفون بی‌سیم", "collection", "wide"),
    )
    for slug, name, template, product_name, kind, surface in fixtures:
        store, _ = Store.objects.get_or_create(
            slug=f"{slug}-qa",
            defaults={"name": name, "status": Store.Status.ACTIVE, "admin_subdomain": f"{slug}-studio"},
        )
        ShopSettings.provision_for(store)
        StoreDomain.objects.get_or_create(
            hostname=f"{slug}-shop.rastisi.localhost",
            defaults={
                "store": store, "is_primary": True, "verified_at": timezone.now(),
                "verification_status": StoreDomain.VerificationStatus.VERIFIED,
            },
        )
        StoreMembership.objects.get_or_create(
            store=store, user=owner,
            defaults={
                "role": StoreMembership.Role.OWNER, "status": StoreMembership.MembershipStatus.ACTIVE,
                "accepted_at": timezone.now(),
            },
        )
        if layout_service.get_or_create_layout(store).published_version_id:
            continue
        category = Category.objects.create(store=store, name=name, slug="qa-samples")
        collection = MerchantCollection.objects.create(store=store, name=name, slug="qa-selection")
        vendor = Vendor.objects.create(store=store, name=name, slug="qa-vendor")
        product = Product.objects.create(
            store=store, category=category, vendor=vendor, name=product_name, slug="qa-sample",
            sku=f"QA-{slug.upper()}", price=250000, stock=2, status=Product.Status.ACTIVE,
        )
        MerchantCollectionItem.objects.create(collection=collection, product=product, order=0)
        draft = layout_service.get_or_create_draft(store, user=owner)
        preset_service.apply_preset_by_key(draft, template)
        page_type, resource = ("listing", category) if kind == "category" else ("collection", collection)
        key = f"{kind}:{resource.pk}"

        def edit(mutation):
            draft.refresh_from_db(fields=["edit_revision"])
            return r4_mutation_service.apply_mutation(
                store=store, actor=owner, base_revision=draft.edit_revision, mutation=mutation,
            )

        edit({"type": "page.composition.customize", "page_type": page_type, "resource_key": key})
        edit({"type": "row.add", "page_type": page_type, "resource_key": key})
        page = draft.pages.get(page_type=page_type, resource_key=key)
        row = page.containers.order_by("-order", "-pk").first()
        cell = row.cells.first()
        edit({"type": "cell.add_section", "section_key": "rich_text", "cell_id": cell.pk})
        block = cell.blocks.get(section_key="rich_text")
        edit({"type": "section.update_settings", "section_id": block.pk, "patch": {"body_html": f"<p>{name} · چیدمان مستقل</p>"}})
        edit({"type": "appearance.update", "patch": {"page_surfaces": {"checkout": surface}}})
        layout_service.publish(store, user=owner)


if __name__ == "__main__":
    main()
