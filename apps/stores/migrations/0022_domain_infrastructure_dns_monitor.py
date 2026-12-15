# Phase 3.7: automatic DNS propagation monitoring state. Additive, nullable/defaulted columns only.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0021_domain_infrastructure_and_operations"),
    ]

    operations = [
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_monitor_state",
            field=models.CharField(db_index=True, default="idle", max_length=16),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_next_check_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_check_attempts",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_last_checked_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_last_ok_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_last_issue_code",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddField(
            model_name="domaininfrastructure",
            name="dns_monitor_expires_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
