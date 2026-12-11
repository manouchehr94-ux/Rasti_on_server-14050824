# Final acceptance corrections: health-incident timing, the customer's provider choice, assisted-connection authorization evidence and
# external-access status, and a small per-job run record for the Domain Center. Additive only: new nullable/defaulted columns and one new table.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0027_domain_health_fields"),
    ]

    operations = [
        migrations.AlterField(
            model_name="domainoperation", name="kind",
            field=models.CharField(choices=[("provision", "Provision"), ("renew", "Renew"), ("remove", "Remove"), ("inspect", "Inspect"), ("restore", "Restore")], max_length=16),
        ),
        migrations.AddField(model_name="domaininfrastructure", name="health_failure_started_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="domaininfrastructure", name="customer_provider_code", field=models.CharField(blank=True, default="", max_length=40)),
        migrations.AddField(model_name="domainassistrequest", name="approved_zone", field=models.CharField(blank=True, default="", max_length=253)),
        migrations.AddField(
            model_name="domainassistrequest", name="external_access",
            field=models.CharField(choices=[("not_used", "دسترسی بیرونی استفاده نشده"), ("in_use", "دسترسی بیرونی در حال استفاده"), ("revocation_required", "لغو دسترسی بیرونی هنوز تأیید نشده"), ("revoked_confirmed", "لغو دسترسی بیرونی توسط مشتری تأیید شد")], default="not_used", max_length=24),
        ),
        migrations.AddField(model_name="domainassistrequest", name="external_access_updated_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="domainassistrequest", name="completion_evidence", field=models.JSONField(blank=True, default=dict)),
        migrations.CreateModel(
            name="DomainJobRun",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("job", models.CharField(max_length=40, unique=True)),
                ("last_started_at", models.DateTimeField(blank=True, null=True)),
                ("last_finished_at", models.DateTimeField(blank=True, null=True)),
                ("last_success_at", models.DateTimeField(blank=True, null=True)),
                ("last_status", models.CharField(blank=True, default="", max_length=16)),
                ("consecutive_failures", models.PositiveSmallIntegerField(default=0)),
                ("last_report", models.JSONField(blank=True, default=dict)),
            ],
        ),
    ]
