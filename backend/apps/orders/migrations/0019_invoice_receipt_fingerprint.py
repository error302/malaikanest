from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0018_authenticated_pickup_collection"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="receipt_fingerprint",
            field=models.CharField(blank=True, editable=False, max_length=64, null=True),
        ),
    ]
