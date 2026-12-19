from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge_bases', '0009_organization_governance')]
    operations = [
        migrations.AddField(model_name='knowledgebase', name='recovery_authorization_pending', field=models.BooleanField(default=False)),
        migrations.AddField(model_name='knowledgebase', name='recovery_content_pending', field=models.BooleanField(default=False)),
        migrations.AlterModelOptions(name='knowledgebase', options={
            'permissions': [('quarantine_recovery', 'Can quarantine restored knowledge bases')]}),
    ]
