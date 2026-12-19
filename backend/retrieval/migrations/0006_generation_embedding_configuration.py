from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('retrieval', '0005_contextual_projection')]
    operations = [
        migrations.AddField(model_name='indexgeneration', name='embedding_configuration',
                            field=models.JSONField(default=dict)),
        migrations.AddField(model_name='indexgeneration', name='embedding_dimension',
                            field=models.PositiveIntegerField(default=0)),
    ]
