import hashlib
import json

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def separate_attempt_content(apps, schema_editor):
    Attempt = apps.get_model('reviews', 'ReviewAttempt')
    Content = apps.get_model('reviews', 'ReviewAttemptContent')
    using = schema_editor.connection.alias
    for attempt in Attempt.objects.using(using).all().iterator():
        digest = hashlib.sha256(json.dumps(attempt.details, sort_keys=True, ensure_ascii=False,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        Content.objects.using(using).create(attempt_id=attempt.pk, details=attempt.details)
        Attempt.objects.using(using).filter(pk=attempt.pk).update(details_sha256=digest)


def restore_remaining_content(apps, schema_editor):
    Attempt = apps.get_model('reviews', 'ReviewAttempt')
    Content = apps.get_model('reviews', 'ReviewAttemptContent')
    using = schema_editor.connection.alias
    for content in Content.objects.using(using).all().iterator():
        Attempt.objects.using(using).filter(pk=content.attempt_id).update(
            details={} if content.content_retired_at is not None else content.details)


class Migration(migrations.Migration):
    dependencies = [('reviews', '0006_adapterrelease_artifact_sha256'),
                    ('documents', '0012_documentdeletion'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField(model_name='evidencefeedback', name='content_retired_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='reviewtask', name='content_retired_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='reviewattempt', name='details_sha256',
                            field=models.CharField(default='', max_length=64), preserve_default=False),
        migrations.CreateModel(name='ReviewAttemptContent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('details', models.JSONField(default=dict)),
            ('content_retired_at', models.DateTimeField(blank=True, null=True)),
            ('attempt', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                                             related_name='content', to='reviews.reviewattempt')),
        ]),
        migrations.CreateModel(name='ReviewRetirement', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('asset_fingerprint', models.CharField(max_length=64)),
            ('details', models.JSONField(default=dict)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                         related_name='review_retirements', to='documents.documentversion')),
            ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                          related_name='review_retirements', to='documents.documentdeletion')),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                       related_name='review_retirements', to=settings.AUTH_USER_MODEL)),
        ], options={'constraints': [models.UniqueConstraint(fields=['version', 'asset_fingerprint'],
                                                            name='review_retirement_asset_unique')]}),
        migrations.RunPython(separate_attempt_content, restore_remaining_content),
        migrations.RemoveField(model_name='reviewattempt', name='details'),
    ]
