from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('retrieval', '0010_default_milvus_index_backend')]

    operations = [
        migrations.AddField(
            model_name='indexgeneration',
            name='write_active',
            field=models.BooleanField(default=True),
        ),
        migrations.AddConstraint(
            model_name='indexgeneration',
            constraint=models.UniqueConstraint(
                fields=['knowledge_base'],
                condition=models.Q(status='active', write_active=True),
                name='index_generation_one_active_writer',
            ),
        ),
        migrations.RemoveConstraint(
            model_name='indexgeneration',
            name='index_generation_one_active',
        ),
    ]
