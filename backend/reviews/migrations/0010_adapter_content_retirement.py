import hashlib
import json

from django.db import migrations, models
import django.db.models.deletion


def separate_adapter_event_content(apps, schema_editor):
    Event = apps.get_model('reviews', 'AdapterReleaseEvent')
    Content = apps.get_model('reviews', 'AdapterReleaseEventContent')
    using = schema_editor.connection.alias
    for event in Event.objects.using(using).all().iterator():
        digest = hashlib.sha256(json.dumps(event.details, sort_keys=True, ensure_ascii=False,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        Content.objects.using(using).create(event_id=event.pk, details=event.details)
        Event.objects.using(using).filter(pk=event.pk).update(details_sha256=digest)


def restore_remaining_adapter_content(apps, schema_editor):
    Event = apps.get_model('reviews', 'AdapterReleaseEvent')
    Content = apps.get_model('reviews', 'AdapterReleaseEventContent')
    using = schema_editor.connection.alias
    for content in Content.objects.using(using).all().iterator():
        Event.objects.using(using).filter(pk=content.event_id).update(
            details={} if content.content_retired_at is not None else content.details)


class Migration(migrations.Migration):
    dependencies = [('reviews', '0009_training_run_content_retirement')]
    operations = [
        migrations.AddField(model_name='adapterrelease', name='content_retired_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='adapterrelease', name='retired_content_sha256',
                            field=models.CharField(blank=True, max_length=64)),
        migrations.AddField(model_name='adapterreleaseevent', name='details_sha256',
                            field=models.CharField(default='', max_length=64), preserve_default=False),
        migrations.CreateModel(name='AdapterReleaseEventContent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('details', models.JSONField(default=dict)),
            ('content_retired_at', models.DateTimeField(blank=True, null=True)),
            ('event', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                                           related_name='content', to='reviews.adapterreleaseevent')),
        ]),
        migrations.RunPython(separate_adapter_event_content, restore_remaining_adapter_content),
        migrations.RemoveField(model_name='adapterreleaseevent', name='details'),
    ]
