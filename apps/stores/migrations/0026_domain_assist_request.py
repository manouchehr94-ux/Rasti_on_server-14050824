# Phase 6: assisted domain connection. Additive: two new tables, no existing table or column is touched.

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0025_edge_generation_fencing"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="DomainAssistRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("request_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("hostname", models.CharField(max_length=253)),
                ("method", models.CharField(choices=[("delegated_access", "دسترسی تفویضی با سطح محدود"), ("scoped_api", "توکن API محدود و یک‌بارمصرف"), ("screen_session", "جلسهٔ هدایت‌شده با اشتراک صفحه")], max_length=24)),
                ("status", models.CharField(choices=[("requested", "ثبت شد"), ("assigned", "به کارشناس سپرده شد"), ("in_progress", "در حال انجام"), ("awaiting_customer", "منتظر پاسخ شما"), ("completed", "انجام شد"), ("declined", "رد شد"), ("cancelled", "لغو شد"), ("expired", "منقضی شد")], db_index=True, default="requested", max_length=24)),
                ("customer_note", models.CharField(blank=True, default="", max_length=500)),
                ("scope", models.JSONField(default=list)),
                ("consented_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                ("closed_at", models.DateTimeField(blank=True, null=True)),
                ("closure_note", models.CharField(blank=True, default="", max_length=255)),
                ("assigned_to", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("domain", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="assist_requests", to="stores.storedomain")),
                ("requested_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("store", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="domain_assist_requests", to="stores.store")),
            ],
            options={"ordering": ["-id"]},
        ),
        migrations.AddConstraint(
            model_name="domainassistrequest",
            constraint=models.UniqueConstraint(
                condition=models.Q(status__in=["requested", "assigned", "in_progress", "awaiting_customer"]), fields=("domain",),
                name="uniq_active_assist_per_domain",
            ),
        ),
        migrations.AddIndex(
            model_name="domainassistrequest",
            index=models.Index(fields=["status", "expires_at"], name="idx_assist_status_expiry"),
        ),
        migrations.CreateModel(
            name="DomainAssistMessage",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("role", models.CharField(choices=[("customer", "Customer"), ("specialist", "Specialist"), ("system", "System")], max_length=12)),
                ("body", models.CharField(max_length=1000)),
                ("assist", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="messages", to="stores.domainassistrequest")),
                ("author", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["id"]},
        ),
    ]
