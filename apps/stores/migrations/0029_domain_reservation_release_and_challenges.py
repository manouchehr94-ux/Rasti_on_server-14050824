import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0028_domain_operations_visibility"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="storedomain",
            name="verification_expires_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="زمان انقضای توکن تأیید"),
        ),
        migrations.AddField(
            model_name="storedomain",
            name="released_at",
            field=models.DateTimeField(
                blank=True,
                help_text=(
                    "فقط برای رزروهای دامنه‌ی اختصاصیِ هرگزتأییدنشده که پس از انقضای TTL یا "
                    "اثباتِ مالکیتِ تازه‌ی مالکِ واقعی آزاد شده‌اند؛ ردیف برای حفظِ تاریخچه‌ی "
                    "DomainAssistRequest/DomainAssistMessage و لاگ ممیزی در دیتابیس باقی می‌ماند."
                ),
                null=True,
                verbose_name="زمان آزادسازی رزرو تأییدنشده",
            ),
        ),
        migrations.AlterField(
            model_name="storedomain",
            name="hostname",
            field=models.CharField(
                db_index=True,
                help_text="نام میزبان نرمال‌شده (بدون پروتکل/مسیر/پورت).",
                max_length=253,
                verbose_name="نام میزبان",
            ),
        ),
        migrations.AddConstraint(
            model_name="storedomain",
            constraint=models.UniqueConstraint(
                condition=models.Q(("released_at__isnull", True)),
                fields=("hostname",),
                name="uniq_active_or_retired_domain_hostname",
            ),
        ),
        migrations.AddConstraint(
            model_name="storedomain",
            constraint=models.CheckConstraint(
                check=models.Q(("released_at__isnull", True))
                | (models.Q(("verified_at__isnull", True)) & ~models.Q(("verification_status", "verified"))),
                name="released_domain_is_never_verified",
            ),
        ),
        migrations.AddConstraint(
            model_name="storedomain",
            constraint=models.CheckConstraint(
                check=models.Q(("released_at__isnull", True)) | models.Q(("is_primary", False)),
                name="released_domain_is_never_primary",
            ),
        ),
        migrations.AddConstraint(
            model_name="storedomain",
            constraint=models.CheckConstraint(
                check=models.Q(("released_at__isnull", True)) | models.Q(("retired_at__isnull", True)),
                name="released_domain_is_never_retired",
            ),
        ),
        migrations.AddConstraint(
            model_name="storedomain",
            constraint=models.CheckConstraint(
                check=models.Q(("released_at__isnull", True)) | models.Q(("domain_type", "custom_domain")),
                name="released_domain_is_custom_only",
            ),
        ),
        migrations.CreateModel(
            name="DomainOwnershipChallenge",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("hostname", models.CharField(db_index=True, max_length=253, verbose_name="نام میزبان نرمال‌شده")),
                (
                    "purpose",
                    models.CharField(
                        choices=[("reclaim_unverified", "بازپس‌گیری رزرو تأییدنشده با اثبات DNS")],
                        default="reclaim_unverified",
                        max_length=32,
                        verbose_name="هدف چالش",
                    ),
                ),
                ("token_hash", models.CharField(max_length=64, unique=True, verbose_name="هش SHA-256 توکن چالش")),
                ("expires_at", models.DateTimeField(verbose_name="زمان انقضای چالش")),
                ("consumed_at", models.DateTimeField(blank=True, null=True, verbose_name="زمان مصرف چالش")),
                ("invalidated_at", models.DateTimeField(blank=True, null=True, verbose_name="زمان ابطال چالش")),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="domain_ownership_challenges",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="کاربر درخواست‌کننده",
                    ),
                ),
                (
                    "consumed_domain",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="consumed_ownership_challenges",
                        to="stores.storedomain",
                        verbose_name="دامنه‌ی ایجادشده با این چالش",
                    ),
                ),
                (
                    "store",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="domain_ownership_challenges",
                        to="stores.store",
                        verbose_name="فروشگاه درخواست‌کننده",
                    ),
                ),
            ],
            options={
                "verbose_name": "چالش یک‌بارمصرف مالکیت دامنه",
                "verbose_name_plural": "چالش‌های یک‌بارمصرف مالکیت دامنه",
                "ordering": ["-created_at"],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("consumed_at__isnull", True), ("invalidated_at__isnull", True)),
                        fields=("store", "hostname", "purpose"),
                        name="uniq_active_domain_ownership_challenge",
                    ),
                    models.CheckConstraint(
                        check=models.Q(("consumed_at__isnull", True)) | models.Q(("invalidated_at__isnull", True)),
                        name="challenge_not_both_consumed_and_invalidated",
                    ),
                ],
            },
        ),
    ]
