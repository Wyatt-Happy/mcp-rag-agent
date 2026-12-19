from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('retrieval', '0008_web_search_policy')]

    operations = [
        migrations.AddField(
            model_name='indexgeneration',
            name='index_backend',
            field=models.CharField(
                choices=[('zvec', 'Zvec'), ('milvus', 'Milvus')], default='zvec', max_length=8),
        ),
        migrations.AddConstraint(
            model_name='indexgeneration',
            constraint=models.CheckConstraint(
                condition=models.Q(index_backend__in=['zvec', 'milvus']),
                name='index_generation_backend_known'),
        ),
    ]
