from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('documents', '0008_uploadsession_security_checked_at_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='documentevent',
            name='claim_token',
            field=models.CharField(blank=True, default='', max_length=32),
        ),
    ]
