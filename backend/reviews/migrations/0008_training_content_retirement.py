import hashlib
import json
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def separate_training_content(apps, schema_editor):
    Sample = apps.get_model('reviews', 'TrainingSample')
    Content = apps.get_model('reviews', 'TrainingSampleContent')
    using = schema_editor.connection.alias
    for sample in Sample.objects.using(using).all().iterator():
        payload = {name: getattr(sample, name) for name in ('document_family', 'text', 'authorization_ref', 'metadata')}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        Content.objects.using(using).create(sample_id=sample.pk, **payload)
        Sample.objects.using(using).filter(pk=sample.pk).update(content_sha256=digest)


def restore_remaining_training_content(apps, schema_editor):
    Sample = apps.get_model('reviews', 'TrainingSample')
    Content = apps.get_model('reviews', 'TrainingSampleContent')
    using = schema_editor.connection.alias
    for content in Content.objects.using(using).all().iterator():
        payload = ({'document_family': '', 'text': '', 'authorization_ref': '', 'metadata': {}}
                   if content.content_retired_at is not None else
                   {name: getattr(content, name) for name in ('document_family', 'text', 'authorization_ref', 'metadata')})
        Sample.objects.using(using).filter(pk=content.sample_id).update(**payload)


class Migration(migrations.Migration):
    dependencies = [('reviews', '0007_review_content_retirement'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField(model_name='trainingdataset', name='content_retired_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='trainingsample', name='content_sha256',
                            field=models.CharField(default='', max_length=64), preserve_default=False),
        migrations.CreateModel(name='TrainingSampleContent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('document_family', models.CharField(max_length=256)), ('text', models.TextField()),
            ('authorization_ref', models.CharField(max_length=256)), ('metadata', models.JSONField(default=dict)),
            ('content_retired_at', models.DateTimeField(blank=True, null=True)),
            ('sample', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='content', to='reviews.trainingsample')),
        ]),
        migrations.CreateModel(name='TrainingRetirement', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('asset_fingerprint', models.CharField(max_length=64)), ('details', models.JSONField(default=dict)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='training_retirements', to='documents.documentversion')),
            ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='training_retirements', to='documents.documentdeletion')),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='training_retirements', to=settings.AUTH_USER_MODEL)),
        ], options={'constraints': [models.UniqueConstraint(fields=['version', 'asset_fingerprint'], name='training_retirement_asset_unique')]}),
        # Reverse recreates non-null legacy columns before copying remaining
        # bodies back. Temporary empty defaults keep that intermediate schema
        # valid without resurrecting retired text.
        migrations.AlterField(model_name='trainingsample', name='document_family',
                              field=models.CharField(default='', max_length=256)),
        migrations.AlterField(model_name='trainingsample', name='text', field=models.TextField(default='')),
        migrations.AlterField(model_name='trainingsample', name='authorization_ref',
                              field=models.CharField(default='', max_length=256)),
        migrations.RunPython(separate_training_content, restore_remaining_training_content),
        *[migrations.RemoveField(model_name='trainingsample', name=name)
          for name in ('document_family', 'text', 'authorization_ref', 'metadata')],
    ]
