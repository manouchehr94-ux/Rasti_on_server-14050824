import django.db.models.deletion
from django.db import migrations, models


def backfill_store_checkout_cycles(apps, schema_editor):
    """Safely backfill legacy Cart.checkout_token into CartStoreCheckoutCycle
    when the target store can be determined unambiguously (either from an
    existing Order with that idempotency_key or from a single-store cart)."""
    Cart = apps.get_model("cart", "Cart")
    CartItem = apps.get_model("cart", "CartItem")
    CartStoreCheckoutCycle = apps.get_model("cart", "CartStoreCheckoutCycle")
    Order = apps.get_model("orders", "Order")

    used_tokens = set(
        CartStoreCheckoutCycle.objects.exclude(checkout_token="").values_list("checkout_token", flat=True)
    )
    for cart in Cart.objects.exclude(checkout_token="").iterator():
        token = cart.checkout_token
        if token in used_tokens:
            continue
        store_id = (
            Order.objects.filter(idempotency_key=token)
            .values_list("store_id", flat=True)
            .first()
        )
        if store_id is None:
            store_ids = list(
                CartItem.objects.filter(cart_id=cart.pk)
                .values_list("product__store_id", flat=True)
                .distinct()[:2]
            )
            if len(store_ids) == 1:
                store_id = store_ids[0]
        if store_id is None:
            continue
        CartStoreCheckoutCycle.objects.get_or_create(
            cart_id=cart.pk,
            store_id=store_id,
            defaults={"checkout_token": token},
        )
        used_tokens.add(token)


class Migration(migrations.Migration):

    dependencies = [
        ("cart", "0009_period_limit_delivery_validity"),
        ("orders", "0001_initial"),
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
        migrations.RunPython(backfill_store_checkout_cycles, migrations.RunPython.noop),
    ]
