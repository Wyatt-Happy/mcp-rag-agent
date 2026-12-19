from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('conversation', '0011_conversationrun_task_kind')]

    operations = [
        migrations.AddField(
            model_name='conversationproject', name='instructions',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='conversationrun', name='text_configuration_snapshot',
            field=models.JSONField(blank=True, default=None, null=True),
        ),
    ]
