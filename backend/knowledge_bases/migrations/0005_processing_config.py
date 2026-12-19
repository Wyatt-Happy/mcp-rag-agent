from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge_bases', '0004_actiongrant_and_more')]

    operations = [
        migrations.AddField(
            model_name='knowledgebase',
            name='processing_config',
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name='knowledgebase',
            name='processing_config_version',
            field=models.PositiveBigIntegerField(default=1),
        ),
        migrations.AddConstraint(
            model_name='knowledgebase',
            constraint=models.CheckConstraint(
                condition=models.Q(processing_config_version__gte=1),
                name='kb_processing_config_version_positive',
            ),
        ),
    ]
