from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0033_retire_default_group')]

    operations = [migrations.AddField(
        model_name='uploadsession', name='progress_hidden_at',
        field=models.DateTimeField(null=True, blank=True))]
