from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('retrieval', '0003_generation_blank')]

    operations = [
        migrations.AddConstraint(
            model_name='indexgeneration',
            constraint=models.UniqueConstraint(
                condition=models.Q(('status', 'active')),
                fields=('knowledge_base',),
                name='index_generation_one_active',
            ),
        ),
    ]
