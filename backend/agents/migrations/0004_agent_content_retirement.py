from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('agents', '0003_agenttoolcall_completed_at_agenttoolcall_error_code_and_more')]
    operations = [
        migrations.AddField(
            model_name='agentrun', name='checkpoint_sources_known',
            field=models.BooleanField(default=False)),
        migrations.AddField(
            model_name='agentrun', name='content_retired_at',
            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(
            model_name='agenttoolcall', name='source_version_ids',
            field=models.JSONField(blank=True, default=None, null=True)),
    ]
