from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('retrieval', '0002_index_projection')]
    operations = [
        migrations.AlterField(model_name='indexgeneration', name='parser_version',
                              field=models.CharField(blank=True, default='', max_length=64)),
        migrations.AlterField(model_name='indexgeneration', name='embedding_version',
                              field=models.CharField(blank=True, default='', max_length=64)),
        migrations.AlterField(model_name='indexgeneration', name='reranker_version',
                              field=models.CharField(blank=True, default='', max_length=64)),
    ]
