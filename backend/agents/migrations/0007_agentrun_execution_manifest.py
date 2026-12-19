from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('agents', '0006_evidence_workflow')]
    operations = [migrations.AddField(
        model_name='agentrun', name='execution_manifest', field=models.JSONField(default=dict))]
