from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("storefront_builder", "0028_master_gallery_publication"),
    ]

    operations = [
        migrations.AddField(
            model_name="mastercompositiontemplate",
            name="registered_preset",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
