# REVIEW-04: operation generations (fencing). Additive, defaulted columns.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stores", "0024_domain_activation_grant"),
    ]

    operations = [
        migrations.AddField(
            model_name="domaininfrastructure",
            name="edge_generation",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="domainoperation",
            name="generation",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
