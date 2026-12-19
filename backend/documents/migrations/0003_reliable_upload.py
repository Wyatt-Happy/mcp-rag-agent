import uuid

import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone


def retire_legacy_sessions(apps, schema_editor):
    UploadSession = apps.get_model('documents', 'UploadSession')
    for session in UploadSession.objects.filter(staging_key='').iterator():
        session.staging_key = f'staging/legacy-{session.pk}'
        session.status = 'cancelled'
        session.save(update_fields=['staging_key', 'status'])


class Migration(migrations.Migration):
    dependencies = [('documents', '0002_uploadsession')]

    operations = [
        migrations.AddField(
            model_name='document', name='created_at',
            field=models.DateTimeField(default=timezone.now),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='uploadsession', name='upload_id',
            field=models.UUIDField(default=uuid.uuid4, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='uploadsession', name='document',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='documents.document'),
        ),
        migrations.AddField(
            model_name='uploadsession', name='content_type',
            field=models.CharField(blank=True, default='', max_length=128),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='uploadsession', name='client_token',
            field=models.CharField(blank=True, max_length=128, null=True),
        ),
        migrations.AddField(
            model_name='uploadsession', name='staging_key',
            field=models.CharField(default='', max_length=500),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='uploadsession', name='sha256',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name='uploadsession', name='error_code',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name='uploadsession', name='completed_version',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='completed_uploads', to='documents.documentversion'),
        ),
        migrations.AddField(
            model_name='uploadsession', name='updated_at',
            field=models.DateTimeField(default=timezone.now),
            preserve_default=False,
        ),
        migrations.RunPython(retire_legacy_sessions, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='uploadsession', name='upload_id',
            field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
        ),
        migrations.AlterField(
            model_name='uploadsession', name='status',
            field=models.CharField(choices=[('uploading', '上传中'), ('finished', '已完成'), ('cancelled', '已取消'), ('rejected', '已拒绝')], default='uploading', max_length=16),
        ),
        migrations.AlterField(
            model_name='document', name='created_at',
            field=models.DateTimeField(auto_now_add=True),
        ),
        migrations.AlterField(
            model_name='uploadsession', name='updated_at',
            field=models.DateTimeField(auto_now=True),
        ),
        migrations.RemoveField(model_name='uploadsession', name='data'),
        migrations.AddConstraint(
            model_name='uploadsession',
            constraint=models.UniqueConstraint(condition=models.Q(('client_token__isnull', False)), fields=('user', 'knowledge_base', 'client_token'), name='upload_client_token_unique'),
        ),
        migrations.AddConstraint(
            model_name='uploadsession',
            constraint=models.CheckConstraint(condition=models.Q(('received_size__lte', models.F('total_size'))), name='upload_received_within_total'),
        ),
        migrations.CreateModel(
            name='DocumentEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('event_key', models.CharField(max_length=160, unique=True)),
                ('event_type', models.CharField(max_length=64)),
                ('payload', models.JSONField(default=dict)),
                ('status', models.CharField(choices=[('pending', '待投递'), ('processing', '投递中'), ('failed', '待重试'), ('completed', '已确认')], default='pending', max_length=16)),
                ('attempts', models.PositiveIntegerField(default=0)),
                ('worker_id', models.CharField(blank=True, max_length=128)),
                ('locked_until', models.DateTimeField(blank=True, null=True)),
                ('last_error', models.CharField(blank=True, max_length=500)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentversion')),
            ],
        ),
    ]
