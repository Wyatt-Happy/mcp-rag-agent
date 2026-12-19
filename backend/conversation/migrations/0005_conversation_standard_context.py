from django.db import migrations, models
from django.utils import timezone


def retire_before_reverse(apps, schema_editor):
    database = schema_editor.connection.alias
    Run = apps.get_model('conversation', 'ConversationRun')
    Message = apps.get_model('conversation', 'ConversationMessage')
    Event = apps.get_model('conversation', 'StreamEvent')
    affected = Run.objects.using(database).exclude(
        applicability_context={}, standard_source_contexts={})
    for run in affected.iterator():
        Run.objects.using(database).filter(pk=run.pk).update(
            status='cancelled', error_code='standard_context_rollback', question='', answer='', citations=[],
            completed_at=timezone.now(), content_retired_at=run.content_retired_at or timezone.now())
        Message.objects.using(database).filter(run_id=run.pk).update(content='', citations=[])
        Event.objects.using(database).filter(run_id=run.pk).update(payload={})


class Migration(migrations.Migration):
    dependencies = [('conversation', '0004_conversation_content_retirement')]
    operations = [
        migrations.AddField(model_name='conversationrun', name='applicability_context',
                            field=models.JSONField(blank=True, default=dict)),
        migrations.AddField(model_name='conversationrun', name='standard_source_contexts',
                            field=models.JSONField(blank=True, default=dict)),
        migrations.RunPython(migrations.RunPython.noop, retire_before_reverse),
    ]
