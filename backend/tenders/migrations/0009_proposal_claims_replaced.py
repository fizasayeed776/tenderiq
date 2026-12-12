from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenders", "0008_alter_rfp_owner"),
    ]

    operations = [
        migrations.AddField(
            model_name="proposal",
            name="claims_replaced",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
