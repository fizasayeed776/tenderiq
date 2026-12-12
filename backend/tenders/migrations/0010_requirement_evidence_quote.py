from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenders", "0009_proposal_claims_replaced"),
    ]

    operations = [
        migrations.AddField(
            model_name="requirement",
            name="fit_is_unverified",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="requirement",
            name="fit_evidence_quote",
            field=models.TextField(blank=True),
        ),
    ]
