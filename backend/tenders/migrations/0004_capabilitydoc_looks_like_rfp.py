from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenders", "0003_ai_fallback_flags"),
    ]

    operations = [
        migrations.AddField(
            model_name="capabilitydoc",
            name="looks_like_rfp",
            field=models.BooleanField(default=False),
        ),
    ]
