from collections import defaultdict

import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def backfill_store_checkout_cycles(apps, schema_editor):
    """Safely backfill legacy Cart.checkout_token into CartStoreCheckoutCycle
    when the target store can be determined unambiguously (either from an
    existing Order with that idempotency_key or from a single-store cart)."""
    db_alias = schema_editor.connection.alias
    Cart = apps.get_model("cart", "Cart")
    CartItem = apps.get_model("cart", "CartItem")
    CartStoreCheckoutCycle = apps.get_model("cart", "CartStoreCheckoutCycle")
    Order = apps.get_model("orders", "Order")

    used_tokens = set(
        CartStoreCheckoutCycle.objects.using(db_alias)
        .exclude(checkout_token="")
        .values_list("checkout_token", flat=True)
    )
    for cart in Cart.objects.using(db_alias).exclude(checkout_token="").iterator():
        token = cart.checkout_token
        if token in used_tokens:
            continue
        store_id = (
            Order.objects.using(db_alias)
            .filter(idempotency_key=token)
            .values_list("store_id", flat=True)
            .first()
        )
        if store_id is None:
            store_ids = list(
                CartItem.objects.using(db_alias)
                .filter(cart_id=cart.pk)
                .values_list("product__store_id", flat=True)
                .distinct()[:2]
            )
            if len(store_ids) == 1:
                store_id = store_ids[0]
        if store_id is None:
            continue
        CartStoreCheckoutCycle.objects.using(db_alias).get_or_create(
            cart_id=cart.pk,
            store_id=store_id,
            defaults={"checkout_token": token},
        )
        used_tokens.add(token)


def restore_legacy_checkout_tokens(apps, schema_editor):
    """Reverse backfill: restore single-store checkout tokens to Cart.checkout_token,
    leave zero-token carts empty, and abort rollback cleanly BEFORE the
    CartStoreCheckoutCycle table is dropped if any cart holds more than one
    non-empty per-store checkout token (which the legacy single-column schema
    cannot represent without silent data loss)."""
    db_alias = schema_editor.connection.alias
    Cart = apps.get_model("cart", "Cart")
    CartStoreCheckoutCycle = apps.get_model("cart", "CartStoreCheckoutCycle")

    tokens_by_cart = defaultdict(list)
    for cart_id, token in (
        CartStoreCheckoutCycle.objects.using(db_alias)
        .exclude(checkout_token="")
        .order_by("cart_id", "pk")
        .values_list("cart_id", "checkout_token")
    ):
        tokens_by_cart[cart_id].append(token)

    multi_token_carts = [cart_id for cart_id, tokens in tokens_by_cart.items() if len(tokens) > 1]
    if multi_token_carts:
        raise IrreversibleError(
            f"Cannot safely roll back cart.0010_cart_store_checkout_cycle: {len(multi_token_carts)} cart(s) "
            f"(first IDs: {multi_token_carts[:5]}) have multiple non-empty per-store checkout tokens, which "
            "cannot be represented in the legacy single Cart.checkout_token column without data loss."
        )

    Cart.objects.using(db_alias).exclude(checkout_token="").update(checkout_token="")
    for cart_id, tokens in tokens_by_cart.items():
        Cart.objects.using(db_alias).filter(pk=cart_id).update(checkout_token=tokens[0])


class Migration(migrations.Migration):

    dependencies = [
        ("cart", "0009_period_limit_delivery_validity"),
        ("catalog", "0008_store_scope_catalog_enforce_not_null"),
        ("orders", "0005_store_scope_orders_enforce_not_null"),
        ("stores", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="CartStoreCheckoutCycle",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="تاریخ بروزرسانی")),
                ("checkout_token", models.CharField(blank=True, default="", max_length=64, verbose_name="کلید تسویه‌حساب فروشگاه")),
                (
                    "cart",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="store_checkout_cycles",
                        to="cart.cart",
                        verbose_name="سبد خرید",
                    ),
                ),
                (
                    "store",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="cart_checkout_cycles",
                        to="stores.store",
                        verbose_name="فروشگاه",
                    ),
                ),
            ],
            options={
                "verbose_name": "چرخه‌ی تسویه‌حساب فروشگاه در سبد",
                "verbose_name_plural": "چرخه‌های تسویه‌حساب فروشگاه در سبد",
                "constraints": [
                    models.UniqueConstraint(fields=("cart", "store"), name="uniq_cart_store_checkout_cycle"),
                    models.UniqueConstraint(
                        condition=models.Q(("checkout_token", ""), _negated=True),
                        fields=("checkout_token",),
                        name="uniq_cart_store_checkout_token_when_set",
                    ),
                ],
            },
        ),
        migrations.RunPython(backfill_store_checkout_cycles, restore_legacy_checkout_tokens),
    ]
