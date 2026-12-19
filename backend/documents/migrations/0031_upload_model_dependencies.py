from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0030_direct_group_creation')]
    operations = [
        migrations.AddField(model_name='uploadsession', name='model_dependencies',
                            field=models.JSONField(default=dict, blank=True)),
        migrations.AddField(model_name='uploadsession', name='model_interrupted_at',
                            field=models.DateTimeField(null=True, blank=True)),
    ]
