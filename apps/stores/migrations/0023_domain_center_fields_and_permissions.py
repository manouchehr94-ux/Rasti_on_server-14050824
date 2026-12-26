# Phase 5: operations-center columns (provider detection, suspension, assignment) and fine-grained permissions. Additive.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0022_domain_infrastructure_dns_monitor"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="domaininfrastructure",
            options={
                "ordering": ["id"],
                "permissions": [
                    ("domain_center_view", "Can view the custom domain management center"),
                    ("domain_center_operate", "Can run domain checks, provisioning and retries"),
                    ("domain_center_suspend", "Can suspend, restore and disconnect custom domains"),
                    ("domain_center_assign", "Can assign domain support specialists"),
                    ("domain_center_audit", "Can read the domain operation audit trail"),
                ],
            },
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_provider_code",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_provider_confidence",
            field=models.CharField(blank=True, default="", max_length=8),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="suspended_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="suspension_reason",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_last_summary",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="assigned_to",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
