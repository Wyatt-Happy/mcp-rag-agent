from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('reviews', '0008_training_content_retirement')]
    operations = [
        migrations.AddField(model_name='trainingrun', name='content_retired_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='trainingrun', name='retired_content_sha256',
                            field=models.CharField(blank=True, max_length=64)),
    ]
