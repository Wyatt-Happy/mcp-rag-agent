import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('operations', '0005_resource_pressure'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(name='BackupConfiguration', fields=[
            ('id', models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
            ('revision', models.PositiveBigIntegerField(default=1)),
            ('enabled', models.BooleanField(default=False)),
            ('profile_id', models.CharField(blank=True, max_length=64)),
            ('target_root', models.CharField(blank=True, max_length=1024)),
            ('probe', models.JSONField(default=dict)),
            ('schedule_anchor', models.DateTimeField(blank=True, null=True)),
            ('next_due_at', models.DateTimeField(blank=True, null=True)),
            ('current_attempt_id', models.UUIDField(blank=True, null=True)),
            ('last_local_at', models.DateTimeField(blank=True, null=True)),
            ('last_remote_at', models.DateTimeField(blank=True, null=True)),
            ('last_remote_recovery_point_at', models.DateTimeField(blank=True, null=True)),
            ('last_failure_code', models.CharField(blank=True, max_length=64)),
            ('updated_at', models.DateTimeField(auto_now=True)),
        ], options={'constraints': [
            models.CheckConstraint(condition=models.Q(id=1, revision__gte=1), name='backup_configuration_singleton'),
            models.CheckConstraint(condition=models.Q(enabled=False) | models.Q(
                schedule_anchor__isnull=False, next_due_at__isnull=False), name='backup_enabled_has_schedule'),
        ]}),
        migrations.CreateModel(name='BackupAttempt', fields=[
            ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ('configuration_revision', models.PositiveBigIntegerField()),
            ('configuration_sha256', models.CharField(max_length=64)),
            ('source_id', models.CharField(max_length=128)),
            ('due_at', models.DateTimeField()),
            ('status', models.CharField(choices=[('queued', '待执行'), ('running', '执行中'),
                ('stopping', '收束中'), ('cancelled', '已取消'), ('failed', '失败'),
                ('local_verified', '本地已校验'), ('remote_committed', '异地已提交')], default='queued', max_length=24)),
            ('claim_token', models.UUIDField(blank=True, null=True)),
            ('cancel_requested', models.BooleanField(default=False)),
            ('backup_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
            ('checkpoint', models.CharField(blank=True, max_length=32)),
            ('manifest_sha256', models.CharField(blank=True, max_length=64)),
            ('error_code', models.CharField(blank=True, max_length=64)),
            ('started_at', models.DateTimeField(blank=True, null=True)),
            ('finished_at', models.DateTimeField(blank=True, null=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('configuration', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                to='operations.backupconfiguration')),
        ], options={'constraints': [
            models.CheckConstraint(condition=models.Q(configuration_revision__gte=1), name='backup_attempt_positive_revision'),
            models.CheckConstraint(condition=models.Q(status__in=['queued', 'running', 'stopping',
                'cancelled', 'failed', 'local_verified', 'remote_committed']), name='backup_attempt_known_status'),
            models.UniqueConstraint(fields=('configuration',), condition=models.Q(
                status__in=['queued', 'running', 'stopping']), name='backup_one_active_attempt'),
        ]}),
        migrations.CreateModel(name='BackupControlEvent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('revision', models.PositiveBigIntegerField()),
            ('action', models.CharField(max_length=24)),
            ('details', models.JSONField(default=dict)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('actor', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('configuration', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                to='operations.backupconfiguration')),
        ]),
    ]
