from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0014_mineru_job')]
    operations = [migrations.AlterField(model_name='parsesecuritycheck', name='checked_at',
        field=models.DateTimeField(default=django.utils.timezone.now))]
