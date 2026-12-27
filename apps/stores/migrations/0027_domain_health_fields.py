# Phase 8: continuous post-activation health of custom domains. Additive: nullable/defaulted columns on one existing table.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0026_domain_assist_request"),
    ]

    operations = [
        migrations.AddField(model_name="domaininfrastructure", name="health_state", field=models.CharField(blank=True, db_index=True, default="", max_length=12)),
        migrations.AddField(model_name="domaininfrastructure", name="health_issue_code", field=models.CharField(blank=True, default="", max_length=40)),
        migrations.AddField(model_name="domaininfrastructure", name="health_checked_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="domaininfrastructure", name="health_dns_checked_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="domaininfrastructure", name="health_next_check_at", field=models.DateTimeField(blank=True, db_index=True, null=True)),
        migrations.AddField(model_name="domaininfrastructure", name="health_failures", field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name="domaininfrastructure", name="health_ok_streak", field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name="domaininfrastructure", name="health_last_ok_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="domaininfrastructure", name="health_incident_started_at", field=models.DateTimeField(blank=True, null=True)),
    ]
