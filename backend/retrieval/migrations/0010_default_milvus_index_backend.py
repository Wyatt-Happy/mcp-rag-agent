from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('retrieval', '0009_index_generation_backend')]

    operations = [
        migrations.AlterField(
            model_name='indexgeneration',
            name='index_backend',
            field=models.CharField(
                choices=[('zvec', 'Zvec'), ('milvus', 'Milvus')], default='milvus', max_length=8),
        ),
    ]
