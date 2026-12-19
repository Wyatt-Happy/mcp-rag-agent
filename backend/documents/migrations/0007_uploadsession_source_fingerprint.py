from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0006_uploadsession_cleanup_error_and_more')]
    operations = [migrations.AddField(
        model_name='uploadsession', name='source_fingerprint',
        field=models.CharField(blank=True, default='', max_length=80))]
