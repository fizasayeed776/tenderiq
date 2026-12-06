from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenders", "0002_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="rfp",
            name="ai_unavailable",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="proposal",
            name="ai_unavailable",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="requirement",
            name="fit_is_basic",
            field=models.BooleanField(default=False),
        ),
    ]
