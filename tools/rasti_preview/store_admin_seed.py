"""Deterministic, idempotent synthetic seed and manifest builder for Store Admin UI preview.

Guarantees (Mission 01 — A03/A04/A06 + F06/F08):
- Strictly synthetic data only; refuses to run unless Django is on an isolated
  SQLite preview database with fake email, console SMS, simulated payments, and
  RASTISI_QA_SIMULATOR_DB_CONFIRM matching the exact SQLite path.
- Idempotent & repeatable: re-running never deletes or overwrites user edits
  and never creates duplicate rows.
- Pre-seeds one synthetic draft placeholder product so visiting
  ``dashboard:product-add`` resumes it without mutating the database during
  visual capture.
- Produces a rich canonical, comparable manifest covering UI-affecting fields
  AND full SQLite business-table row counts (separating ``django_session``
  from business tables) so ``main`` and ``development`` databases can be
  verified for parity, drift, and zero business-data mutation during Capture.
- Resolves the 12 representative Store Admin URLs dynamically via Django
  ``reverse()`` and the seeded synthetic entities (never hardcoded/guessed URLs).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

PREVIEW_STORE_SLUG = "store-admin-ui-preview"
PREVIEW_OWNER_USERNAME = "preview-store-owner"
PREVIEW_OWNER_EMAIL = "preview-store-owner@example.invalid"
PREVIEW_OWNER_PHONE = "09120000100"
SYNTHETIC_MARKER = "دادهٔ مصنوعی پیش‌نمایش بازطراحی پنل فروشگاه"

# Fixed deterministic reference UTC timestamp so charts, orders, and inbox dates
# are identical across independent main and development databases.
REFERENCE_UTC = datetime(2026, 12, 1, 10, 0, 0, tzinfo=dt_timezone.utc)

CATEGORIES = (
    ("preview-watches", "ساعت مچی (آزمایشی)", None),
    ("preview-watches-classic", "کلاسیک (آزمایشی)", "preview-watches"),
    ("preview-watches-sport", "اسپرت و کرنوگراف (آزمایشی)", "preview-watches"),
)

BRANDS = (
    ("preview-brand-alborz", "البرز"),
    ("preview-brand-karoon", "کارون"),
    ("preview-brand-baran", "باران"),
)

# (sku, name, category_slug, brand_slug, price, discount_percent, asset_name, stock, expired_discount)
PRODUCTS = (
    ("SAUI-WATCH-01", "ساعت کلاسیک البرز صفحه سفید", "preview-watches-classic", "preview-brand-alborz", 2450000, 15, "cat-classic", 12, False),
    ("SAUI-WATCH-02", "ساعت کلاسیک البرز بند چرمی", "preview-watches-classic", "preview-brand-alborz", 2850000, 20, "cat-classic", 8, False),
    ("SAUI-WATCH-03", "ساعت کرنوگراف کارون صفحه مشکی", "preview-watches-sport", "preview-brand-karoon", 3950000, 25, "cat-chrono", 3, False),
    ("SAUI-WATCH-04", "ساعت کرنوگراف کارون بند استیل", "preview-watches-sport", "preview-brand-karoon", 4290000, 0, "cat-chrono", 0, False),
    ("SAUI-WATCH-05", "ساعت کوارتز باران صفحه آبی", "preview-watches-classic", "preview-brand-baran", 2190000, 10, "hero-watch", 15, False),
    ("SAUI-WATCH-06", "ساعت کوارتز باران بند قهوه‌ای", "preview-watches-classic", "preview-brand-baran", 2350000, 0, "cat-classic", 11, False),
    ("SAUI-WATCH-07", "ساعت اسپرت کارون صفحه خاکستری", "preview-watches-sport", "preview-brand-karoon", 3450000, 12, "cat-chrono", 2, False),
    ("SAUI-WATCH-08", "ساعت مینیمال البرز صفحه نقره‌ای", "preview-watches-classic", "preview-brand-alborz", 2690000, 0, "hero-watch", 10, False),
    ("SAUI-WATCH-09", "ساعت روزمره باران بند مشکی", "preview-watches-classic", "preview-brand-baran", 1980000, 0, "cat-classic", 14, False),
    ("SAUI-WATCH-10", "ساعت کرنوگراف کارون نسخه ویژه", "preview-watches-sport", "preview-brand-karoon", 3690000, 30, "cat-chrono", 5, True),
)

CUSTOMERS = (
    ("preview-cust-01", "09120000101", "سارا رضایی (آزمایشی)", "تهران", True),
    ("preview-cust-02", "09120000102", "امیرحسین مرادی (آزمایشی)", "اصفهان", False),
    ("preview-cust-03", "09120000103", "نیلوفر کریمی (آزمایشی)", "شیراز", False),
)

# (code, customer_username, status, payment_status, sku, qty, days_ago)
ORDERS = (
    ("SAUI-ORD-0001", "preview-cust-01", "pending", "pending", "SAUI-WATCH-01", 1, 1),
    ("SAUI-ORD-0002", "preview-cust-01", "processing", "paid", "SAUI-WATCH-02", 2, 3),
    ("SAUI-ORD-0003", "preview-cust-02", "shipped", "paid", "SAUI-WATCH-03", 1, 5),
    ("SAUI-ORD-0004", "preview-cust-03", "delivered", "paid", "SAUI-WATCH-05", 1, 9),
)


def assert_isolated_seed_environment(state_dir: Path) -> Path:
    """Fail-closed guard proving the active Django process is strictly isolated."""
    from django.conf import settings
    from django.db import connection

    if not settings.DEBUG:
        raise RuntimeError("Seed refused: DJANGO_DEBUG must be True in local preview.")
    if connection.vendor != "sqlite":
        raise RuntimeError(f"Seed refused: expected sqlite, got {connection.vendor!r}.")

    db_name = str(connection.settings_dict.get("NAME", ""))
    if not db_name or db_name == ":memory:":
        raise RuntimeError("Seed refused: database must be a persistent SQLite file inside preview state.")
    db_path = Path(db_name).resolve()
    resolved_state = Path(state_dir).resolve()
    try:
        db_path.relative_to(resolved_state)
    except ValueError as exc:
        raise RuntimeError(f"Seed refused: DB {db_path} escapes preview state {resolved_state}.") from exc

    confirm = getattr(settings, "RASTISI_QA_SIMULATOR_DB_CONFIRM", "") or ""
    if confirm != str(db_path):
        raise RuntimeError(
            "Seed refused: RASTISI_QA_SIMULATOR_DB_CONFIRM does not match the isolated SQLite DB path."
        )
    if getattr(settings, "RASTISI_EMAIL_PROVIDER", "") != "fake":
        raise RuntimeError("Seed refused: RASTISI_EMAIL_PROVIDER must be 'fake'.")
    if getattr(settings, "RASTISI_OWNER_SMS_BACKEND", "") != "console":
        raise RuntimeError("Seed refused: RASTISI_OWNER_SMS_BACKEND must be 'console'.")
    if not getattr(settings, "PAYMENTS_SIMULATION_ENABLED", False):
        raise RuntimeError("Seed refused: PAYMENTS_SIMULATION_ENABLED must be True.")
    if getattr(settings, "RASTISI_NOTIF_WEBPUSH_ENABLED", True):
        raise RuntimeError("Seed refused: RASTISI_NOTIF_WEBPUSH_ENABLED must be False.")
    if getattr(settings, "RASTISI_EMAIL_DNS_ADVISORY_LOOKUP", True):
        raise RuntimeError("Seed refused: RASTISI_EMAIL_DNS_ADVISORY_LOOKUP must be False.")
    return db_path


def _fallback_png_bytes(index: int) -> bytes:
    from PIL import Image

    palette = (
        (42, 61, 102),
        (56, 102, 82),
        (118, 66, 78),
        (92, 80, 128),
    )
    color = palette[(index - 1) % len(palette)]
    img = Image.new("RGB", (320, 320), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _load_asset_bytes(code_dir: Path, asset_name: str, index: int) -> bytes:
    ref_zip = code_dir / "docs" / "standard" / "reference_packages" / "reference_a_persian_luxury_watch.zip"
    if ref_zip.is_file():
        with ZipFile(ref_zip) as archive:
            entry = f"assets/{asset_name}.png"
            if entry in archive.namelist():
                return archive.read(entry)
    return _fallback_png_bytes(index)


def seed_store_admin_preview(
    *,
    code_dir: Path,
    state_dir: Path,
    admin_subdomain: str,
    public_host: str,
    owner_password: str | None = None,
) -> dict:
    """Seed deterministic, idempotent synthetic data for Store Admin comparison."""
    assert_isolated_seed_environment(state_dir)

    from django.contrib.auth import get_user_model
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.db import transaction
    from django.db.models import Q

    from apps.catalog.models import Brand, Category, MerchantCollection, Product, Vendor
    from apps.catalog.services import collection_service, promotion_service
    from apps.catalog.services.inventory_service import adjust_stock_manually
    from apps.catalog.services.product_draft_service import get_or_create_product_draft
    from apps.catalog.services.product_image_service import add_product_image
    from apps.core.models import ShopSettings
    from apps.customers.models import Address, Customer
    from apps.notifications.models import InboxItem, NotificationEvent
    from apps.orders.models import Order, OrderItem, PaymentGateway, ShippingMethod
    from apps.storefront_builder import layout_preset_registry
    from apps.storefront_builder.services import layout_service, preset_service
    from apps.stores.models import Store, StoreDomain, StoreMembership

    user_model = get_user_model()

    with transaction.atomic():
        store, store_created = Store.objects.get_or_create(
            slug=PREVIEW_STORE_SLUG,
            defaults={
                "name": "فروشگاه آزمایشی بازطراحی پنل",
                "status": Store.Status.ACTIVE,
                "admin_subdomain": admin_subdomain,
            },
        )
        if store.admin_subdomain != admin_subdomain:
            store.admin_subdomain = admin_subdomain
            store.save(update_fields=["admin_subdomain"])

        owner, owner_created = user_model.objects.get_or_create(
            username=PREVIEW_OWNER_USERNAME,
            defaults={
                "email": PREVIEW_OWNER_EMAIL,
                "first_name": "مدیر",
                "last_name": "آزمایشی",
                "is_staff": True,
                "is_active": True,
            },
        )
        if owner_password:
            owner.set_password(owner_password)
            owner.save(update_fields=["password"])
        elif owner_created:
            owner.set_unusable_password()
            owner.save(update_fields=["password"])

        if store_created:
            ShopSettings.provision_for(store)
        if not StoreMembership.objects.filter(store=store, user=owner).exists():
            StoreMembership.objects.create(
                store=store,
                user=owner,
                role=StoreMembership.Role.OWNER,
                status=StoreMembership.MembershipStatus.ACTIVE,
                accepted_at=REFERENCE_UTC,
            )
        if not StoreDomain.objects.filter(store=store, hostname=public_host).exists():
            StoreDomain.objects.create(
                store=store,
                hostname=public_host,
                is_primary=True,
                verification_status=StoreDomain.VerificationStatus.VERIFIED,
                verified_at=REFERENCE_UTC,
            )

        if store_created:
            draft_layout = layout_service.get_or_create_draft(store, user=owner)
            preset_service.apply_preset(
                draft_layout,
                layout_preset_registry.get_layout_preset("stationery_spectrum"),
            )
            layout_service.publish(store)

        vendor, _ = Vendor.objects.get_or_create(
            store=store,
            slug="preview-vendor",
            defaults={"name": "فروشنده آزمایشی راستی‌سی"},
        )

        category_map: dict[str, Category] = {}
        for slug, name, parent_slug in CATEGORIES:
            parent = category_map.get(parent_slug) if parent_slug else None
            cat, _ = Category.objects.get_or_create(
                store=store,
                slug=slug,
                defaults={"name": name, "parent": parent},
            )
            category_map[slug] = cat

        brand_map: dict[str, Brand] = {}
        for slug, name in BRANDS:
            brand, _ = Brand.objects.get_or_create(
                store=store,
                slug=slug,
                defaults={"name": name},
            )
            brand_map[slug] = brand

        products_by_sku: dict[str, Product] = {}
        for idx, (sku, name, cat_slug, brand_slug, price, disc, asset, stock, expired) in enumerate(PRODUCTS, start=1):
            product, prod_created = Product.objects.get_or_create(
                store=store,
                sku=sku,
                defaults={
                    "name": name,
                    "slug": sku.lower(),
                    "vendor": vendor,
                    "category": category_map[cat_slug],
                    "brand": brand_map[brand_slug],
                    "price": Decimal(str(price)),
                    "status": Product.Status.ACTIVE,
                    "visibility": Product.Visibility.PUBLIC,
                    "description": f"{SYNTHETIC_MARKER} — {name}",
                },
            )
            if prod_created:
                adjust_stock_manually(
                    store=store,
                    product=product,
                    new_stock=stock,
                    actor=owner,
                    note=SYNTHETIC_MARKER,
                )
                if disc:
                    start_at = REFERENCE_UTC - timedelta(days=5) if expired else REFERENCE_UTC
                    hours = 24 if expired else 24 * 90
                    promotion_service.start_promotion(
                        store,
                        [product],
                        discount_percent=disc,
                        now=start_at,
                        hours=hours,
                    )
                Product.objects.filter(pk=product.pk).update(created_at=REFERENCE_UTC - timedelta(days=20 - idx))
            if not product.images.exists():
                raw_png = _load_asset_bytes(code_dir, asset, idx)
                upload = SimpleUploadedFile(f"{sku.lower()}.png", raw_png, content_type="image/png")
                add_product_image(product, upload, alt=product.name)
            products_by_sku[sku] = product

        # Pre-seed exactly ONE synthetic draft placeholder so GET /admin-portal/products/new/
        # resumes it cleanly during automated capture without creating new DB rows.
        draft_product = get_or_create_product_draft(store, owner)
        if not draft_product.description:
            Product.objects.filter(pk=draft_product.pk).update(
                description=f"{SYNTHETIC_MARKER} — پیش‌نویس آماده افزودن کالا",
                created_at=REFERENCE_UTC,
            )

        if not MerchantCollection.objects.filter(store=store).filter(
            Q(name="کالکشن بهاری پیش‌نمایش") | Q(description=SYNTHETIC_MARKER)
        ).exists():
            collection_service.create_collection(
                store,
                name="کالکشن بهاری پیش‌نمایش",
                description=SYNTHETIC_MARKER,
                product_ids=[products_by_sku[sku].pk for sku, *_ in PRODUCTS[:5]],
            )

        shipping, _ = ShippingMethod.objects.get_or_create(
            store=store,
            slug="preview-express",
            defaults={
                "name": "ارسال پیشتاز آزمایشی",
                "method_type": ShippingMethod.MethodType.FLAT_RATE,
                "is_active": True,
            },
        )
        gateway, _ = PaymentGateway.objects.get_or_create(
            store=store,
            slug="cod",
            defaults={
                "name": "پرداخت در محل (آزمایشی)",
                "description": SYNTHETIC_MARKER,
                "is_active": True,
            },
        )

        customers_by_username: dict[str, Customer] = {}
        for idx, (uname, phone, full_name, city, is_vip) in enumerate(CUSTOMERS, start=1):
            c_user, c_user_created = user_model.objects.get_or_create(
                username=uname,
                defaults={
                    "email": f"{uname}@example.invalid",
                    "first_name": full_name.split()[0],
                    "is_active": True,
                },
            )
            if c_user_created:
                c_user.set_unusable_password()
                c_user.save(update_fields=["password"])
            cust, cust_created = Customer.objects.get_or_create(
                phone=phone,
                defaults={
                    "user": c_user,
                    "full_name": full_name,
                    "email": f"{uname}@example.invalid",
                    "city": city,
                    "is_vip": is_vip,
                },
            )
            if cust_created:
                Address.objects.create(
                    customer=cust,
                    receiver_name=full_name,
                    phone=phone,
                    province=city,
                    city=city,
                    postal_code=f"111111110{idx}",
                    full_address=f"نشانی کاملاً مصنوعی {idx}، {city}",
                    is_default=True,
                )
                Customer.objects.filter(pk=cust.pk).update(created_at=REFERENCE_UTC - timedelta(days=15 - idx))
            customers_by_username[uname] = cust

        for code, cust_uname, status, pay_status, sku, qty, days_ago in ORDERS:
            cust = customers_by_username[cust_uname]
            prod = products_by_sku[sku]
            unit_price = prod.price
            line_total = unit_price * qty
            shipping_cost = Decimal("50000")
            grand_total = line_total + shipping_cost
            order, ord_created = Order.objects.get_or_create(
                code=code,
                defaults={
                    "store": store,
                    "customer": cust,
                    "vendor": vendor,
                    "shipping_method": shipping,
                    "payment_gateway": gateway,
                    "status": status,
                    "payment_status": pay_status,
                    "items_total": line_total,
                    "shipping_cost": shipping_cost,
                    "grand_total": grand_total,
                    "shipping_method_name": shipping.name,
                    "shipping_method_code": shipping.slug,
                    "address": {
                        "receiver_name": cust.full_name,
                        "phone": cust.phone,
                        "province": cust.city,
                        "city": cust.city,
                        "full_address": f"نشانی مصنوعی {cust.city}",
                    },
                    "note": SYNTHETIC_MARKER,
                },
            )
            if ord_created:
                OrderItem.objects.create(
                    order=order,
                    product=prod,
                    product_name=prod.name,
                    sku=prod.sku,
                    quantity=qty,
                    unit_price=unit_price,
                    line_total=line_total,
                )
                Order.objects.filter(pk=order.pk).update(created_at=REFERENCE_UTC - timedelta(days=days_ago))

        for uname, cust in customers_by_username.items():
            cust_orders = list(Order.objects.filter(store=store, customer=cust))
            total_spent = sum((o.grand_total for o in cust_orders), Decimal("0"))
            Customer.objects.filter(pk=cust.pk).update(
                orders_count=len(cust_orders),
                total_spent=total_spent,
            )

        scope_key = f"store:{store.pk}"
        inbox_specs = (
            (
                "preview-order-created-0001",
                "order.created",
                "orders",
                "سفارش جدید آزمایشی SAUI-ORD-0001 ثبت شد",
                "مبلغ سفارش ۲٬۵۰۰٬۰۰۰ تومان — در انتظار بررسی",
                "dashboard:order-detail",
                {"code": "SAUI-ORD-0001"},
                1,
            ),
            (
                "preview-low-stock-03",
                "inventory.low_stock",
                "inventory",
                "هشدار موجودی کم: ساعت کرنوگراف کارون صفحه مشکی",
                "موجودی باقی‌مانده: ۳ عدد (داده مصنوعی)",
                "dashboard:inventory-list",
                {},
                2,
            ),
            (
                "preview-payment-ok-0002",
                "payment.succeeded",
                "orders",
                "پرداخت آزمایشی سفارش SAUI-ORD-0002 تأیید شد",
                "پرداخت شبیه‌سازی‌شده محلی — بدون تراکنش واقعی",
                "dashboard:order-detail",
                {"code": "SAUI-ORD-0002"},
                3,
            ),
        )
        for dedupe_key, type_key, category, title, summary, link_name, link_kwargs, days_ago in inbox_specs:
            event, _ = NotificationEvent.objects.get_or_create(
                scope_key=scope_key,
                dedupe_key=dedupe_key,
                defaults={
                    "type_key": type_key,
                    "category": category,
                    "scope": NotificationEvent.Scope.STORE,
                    "store": store,
                    "title": title,
                    "summary": summary,
                    "details": SYNTHETIC_MARKER,
                    "link_name": link_name,
                    "link_kwargs": link_kwargs,
                    "occurred_at": REFERENCE_UTC - timedelta(days=days_ago),
                },
            )
            InboxItem.objects.get_or_create(
                event=event,
                user=owner,
                defaults={"scope_key": scope_key, "popup": False},
            )

        # H02: Bootstrap canonical lazy defaults idempotently BEFORE computing baseline manifest
        # so read-only navigation of the 12 Store Admin routes never mutates business tables:
        #   - apps/catalog/services/tag_service.py: ensure_default_collections(store) -> catalog_producttag (0 -> 6)
        #   - apps/portal/services/platform_config_service.py: get_platform_configuration() -> portal_platformconfiguration (0 -> 1)
        #   - apps/sms/models.py: SmsTemplate.ensure_defaults() -> sms_smstemplate (3 -> 29)
        from apps.catalog.services.tag_service import ensure_default_collections
        from apps.portal.services.platform_config_service import get_platform_configuration
        from apps.sms.models import SmsTemplate

        ensure_default_collections(store)
        get_platform_configuration()
        SmsTemplate.ensure_defaults()

    return {
        "store_slug": store.slug,
        "owner_username": PREVIEW_OWNER_USERNAME,
        "owner_email": PREVIEW_OWNER_EMAIL,
        "manifest": build_seed_manifest(store),
        "routes": resolve_representative_routes(store),
    }


def _collect_table_row_counts() -> tuple[dict[str, int], dict[str, int]]:
    """Collect row counts for all SQLite tables, separating session tables from business tables (F08)."""
    from django.db import connection

    session_tables = {"django_session"}
    business_counts: dict[str, int] = {}
    session_counts: dict[str, int] = {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        tables = [row[0] for row in cursor.fetchall()]
        for table in tables:
            quoted = connection.ops.quote_name(table)
            cursor.execute(f"SELECT COUNT(*) FROM {quoted}")
            count = int(cursor.fetchone()[0])
            if table in session_tables:
                session_counts[table] = count
            else:
                business_counts[table] = count
    return business_counts, session_counts


def build_seed_manifest(store) -> dict:
    """Build a rich, host-independent, PK-independent canonical manifest for parity & drift detection (F08)."""
    from apps.catalog.models import Brand, Category, MerchantCollection, Product, StockMovement
    from apps.core.models import ShopSettings
    from apps.customers.models import Customer
    from apps.notifications.models import InboxItem
    from apps.orders.models import Order

    shop_settings_obj = ShopSettings.objects.filter(store=store).first()
    shop_settings_snapshot = {
        "exists": shop_settings_obj is not None,
        "shop_name": getattr(shop_settings_obj, "shop_name", ""),
        "currency_label": getattr(shop_settings_obj, "currency_label", ""),
    }

    products = [
        {
            "sku": p.sku,
            "name": p.name,
            "slug": p.slug,
            "price": str(p.price),
            "discount_percent": int(getattr(p, "discount_percent", 0) or 0),
            "status": p.status,
            "visibility": p.visibility,
            "stock": p.stock,
            "category_slug": p.category.slug if p.category_id else None,
            "brand_slug": p.brand.slug if p.brand_id else None,
            "image_count": p.images.count(),
        }
        for p in Product.objects.filter(store=store, is_draft_placeholder=False)
        .select_related("category", "brand")
        .order_by("sku")
    ]
    draft_placeholders = Product.objects.filter(store=store, is_draft_placeholder=True).count()
    categories = [
        {
            "slug": c.slug,
            "name": c.name,
            "parent_slug": c.parent.slug if c.parent_id else None,
        }
        for c in Category.objects.filter(store=store).select_related("parent").order_by("slug")
    ]
    brands = list(
        Brand.objects.filter(store=store).order_by("slug").values("slug", "name")
    )
    collections = [
        {
            "name": c.name,
            "item_count": c.items.count(),
        }
        for c in MerchantCollection.objects.filter(store=store).order_by("name")
    ]
    customers = [
        {
            "phone": c.phone,
            "full_name": c.full_name,
            "city": c.city,
            "is_vip": c.is_vip,
            "orders_count": c.orders_count,
            "total_spent": str(c.total_spent),
        }
        for c in Customer.objects.filter(orders__store=store).distinct().order_by("phone")
    ]
    orders = [
        {
            "code": o.code,
            "status": o.status,
            "payment_status": o.payment_status,
            "items_total": str(o.items_total),
            "shipping_cost": str(o.shipping_cost),
            "grand_total": str(o.grand_total),
            "item_count": o.items.count(),
        }
        for o in Order.objects.filter(store=store).order_by("code")
    ]
    inbox_items = [
        {
            "dedupe_key": item.event.dedupe_key,
            "type_key": item.event.type_key,
            "title": item.event.title,
            "severity": item.event.severity,
            "is_read": item.read_at is not None,
            "is_archived": item.archived_at is not None,
            "pinned": item.pinned,
        }
        for item in InboxItem.objects.filter(event__store=store).select_related("event").order_by("event__dedupe_key")
    ]
    stock_movement_count = StockMovement.objects.filter(product__store=store).count()
    business_table_counts, session_table_counts = _collect_table_row_counts()

    canonical = {
        "schema_version": 2,
        "store_slug": store.slug,
        "store_name": store.name,
        "shop_settings": shop_settings_snapshot,
        "counts": {
            "products": len(products),
            "draft_placeholders": draft_placeholders,
            "categories": len(categories),
            "brands": len(brands),
            "collections": len(collections),
            "customers": len(customers),
            "orders": len(orders),
            "inbox_items": len(inbox_items),
            "stock_movements": stock_movement_count,
        },
        "entities": {
            "products": products,
            "categories": categories,
            "brands": brands,
            "collections": collections,
            "customers": customers,
            "orders": orders,
            "inbox_items": inbox_items,
        },
        "business_table_counts": business_table_counts,
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        **canonical,
        "session_table_counts": session_table_counts,
        "manifest_sha256": hashlib.sha256(encoded).hexdigest(),
    }


def compare_manifests(main_manifest: dict, dev_manifest: dict) -> dict:
    """Compare two canonical manifests and report business parity/drift separately from session counts (F08)."""
    main_hash = main_manifest.get("manifest_sha256", "")
    dev_hash = dev_manifest.get("manifest_sha256", "")
    diffs: list[dict] = []

    for section in ("counts", "business_table_counts"):
        m_sec = main_manifest.get(section, {})
        d_sec = dev_manifest.get(section, {})
        for key in sorted(set(m_sec) | set(d_sec)):
            if m_sec.get(key) != d_sec.get(key):
                diffs.append({
                    "section": section,
                    "key": key,
                    "main": m_sec.get(key),
                    "development": d_sec.get(key),
                })

    m_entities = main_manifest.get("entities", {})
    d_entities = dev_manifest.get("entities", {})
    for key in sorted(set(m_entities) | set(d_entities)):
        if m_entities.get(key) != d_entities.get(key):
            diffs.append({
                "section": "entities",
                "key": key,
                "main_len": len(m_entities.get(key) or []),
                "development_len": len(d_entities.get(key) or []),
            })

    if main_manifest.get("shop_settings") != dev_manifest.get("shop_settings"):
        diffs.append({
            "section": "shop_settings",
            "key": "shop_settings",
            "main": main_manifest.get("shop_settings"),
            "development": dev_manifest.get("shop_settings"),
        })

    session_changed = main_manifest.get("session_table_counts") != dev_manifest.get("session_table_counts")

    return {
        "equal": main_hash == dev_hash and not diffs,
        "main_sha256": main_hash,
        "development_sha256": dev_hash,
        "differences": diffs,
        "session_counts_changed": session_changed,
        "main_session_counts": main_manifest.get("session_table_counts", {}),
        "development_session_counts": dev_manifest.get("session_table_counts", {}),
    }


def resolve_representative_routes(store) -> list[dict]:
    """Resolve the 12 representative Store Admin routes dynamically from Django URLconf + seeded data."""
    from django.urls import reverse

    from apps.catalog.models import Product
    from apps.orders.models import Order

    first_product = (
        Product.objects.filter(store=store, is_draft_placeholder=False)
        .order_by("sku")
        .first()
    )
    first_order = Order.objects.filter(store=store).order_by("code").first()
    if first_product is None or first_order is None:
        raise RuntimeError("Seeded synthetic product or order missing; cannot resolve representative routes.")

    specs = [
        ("01_dashboard", "داشبورد", reverse("dashboard:dashboard"), False),
        ("02_product_list", "لیست کالاها", reverse("dashboard:product-list"), False),
        ("03_product_add", "افزودن کالا", reverse("dashboard:product-add"), True),
        ("04_product_edit", "ویرایش کالا", reverse("dashboard:product-edit", kwargs={"pk": first_product.pk}), False),
        ("05_category_list", "دسته‌بندی‌ها", reverse("dashboard:category-list"), False),
        ("06_order_list", "لیست سفارش‌ها", reverse("dashboard:order-list"), False),
        ("07_order_detail", "جزئیات سفارش", reverse("dashboard:order-detail", kwargs={"code": first_order.code}), False),
        ("08_customer_list", "مشتریان", reverse("dashboard:customer-list"), False),
        ("09_report_list", "گزارش‌ها", reverse("dashboard:report-list"), False),
        ("10_settings", "تنظیمات", reverse("dashboard:settings"), False),
        ("11_inventory_list", "موجودی", reverse("dashboard:inventory-list"), False),
        ("12_inbox", "صندوق اعلان‌ها", reverse("dashboard:inbox-home"), False),
    ]
    return [
        {
            "key": key,
            "label": label,
            "path": path,
            "allow_redirect_to_edit": allow_redirect,
        }
        for key, label, path, allow_redirect in specs
    ]
