# Phase 2 of the custom-domain management mission: durable edge-provisioning state and operations.
# Additive only: two new tables, no change to existing rows or constraints.

import uuid

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0020_store_onboarding_required_at"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="DomainInfrastructure",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("not_provisioned", "Not Provisioned"),
                            ("config_pending", "Config Pending"),
                            ("http_ready", "Http Ready"),
                            ("certificate_pending", "Certificate Pending"),
                            ("certificate_ready", "Certificate Ready"),
                            ("failed", "Failed"),
                            ("removing", "Removing"),
                            ("removed", "Removed"),
                        ],
                        db_index=True,
                        default="not_provisioned",
                        max_length=24,
                    ),
                ),
                ("config_sha256", models.CharField(blank=True, default="", max_length=64)),
                ("certificate_fingerprint_sha256", models.CharField(blank=True, default="", max_length=64)),
                ("certificate_not_before", models.DateTimeField(blank=True, null=True)),
                ("certificate_not_after", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("certificate_issuer", models.CharField(blank=True, default="", max_length=255)),
                ("served_certificate_verified_at", models.DateTimeField(blank=True, null=True)),
                ("renewal_failures", models.PositiveSmallIntegerField(default=0)),
                ("next_renewal_attempt_at", models.DateTimeField(blank=True, null=True)),
                ("last_error_category", models.CharField(blank=True, default="", max_length=40)),
                ("last_error_message", models.CharField(blank=True, default="", max_length=255)),
                ("manual_config_detected", models.BooleanField(default=False)),
                ("adopted_at", models.DateTimeField(blank=True, null=True)),
                ("adoption_note", models.CharField(blank=True, default="", max_length=255)),
                (
                    "domain",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="infrastructure",
                        to="stores.storedomain",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="DomainOperation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("operation_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("hostname", models.CharField(max_length=253)),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("provision", "Provision"),
                            ("renew", "Renew"),
                            ("remove", "Remove"),
                            ("inspect", "Inspect"),
                        ],
                        max_length=16,
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("submitted", "Submitted"),
                            ("succeeded", "Succeeded"),
                            ("failed", "Failed"),
                            ("cancelled", "Cancelled"),
                            ("expired", "Expired"),
                        ],
                        db_index=True,
                        default="pending",
                        max_length=16,
                    ),
                ),
                ("attempt", models.PositiveSmallIntegerField(default=0)),
                ("max_attempts", models.PositiveSmallIntegerField(default=6)),
                ("not_before", models.DateTimeField(default=django.utils.timezone.now)),
                ("submitted_at", models.DateTimeField(blank=True, null=True)),
                ("expires_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("error_category", models.CharField(blank=True, default="", max_length=40)),
                ("error_message", models.CharField(blank=True, default="", max_length=255)),
                ("result", models.JSONField(blank=True, default=dict)),
                (
                    "domain",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="operations",
                        to="stores.storedomain",
                    ),
                ),
                (
                    "requested_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="domainoperation",
            index=models.Index(fields=["status", "not_before"], name="idx_domainop_status_due"),
        ),
        migrations.AddConstraint(
            model_name="domainoperation",
            constraint=models.UniqueConstraint(
                condition=models.Q(("status__in", ["pending", "submitted"])),
                fields=("domain", "kind"),
                name="uniq_active_domain_operation_per_kind",
            ),
        ),
    ]
