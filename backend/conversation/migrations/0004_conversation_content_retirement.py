from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('conversation', '0003_conversationrun_model_configuration')]
    operations = [
        migrations.AddField(
            model_name='conversationrun', name='source_version_ids',
            field=models.JSONField(blank=True, default=None, null=True)),
        migrations.AddField(
            model_name='conversationrun', name='content_retired_at',
            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(
            model_name='conversationmessage', name='run',
            field=models.ForeignKey(blank=True, null=True,
                                    on_delete=django.db.models.deletion.PROTECT,
                                    related_name='messages', to='conversation.conversationrun')),
    ]
