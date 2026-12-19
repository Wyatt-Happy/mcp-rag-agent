from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('operations', '0006_optional_backup_control')]
    operations = [
        migrations.AddField(model_name='backupconfiguration', name='probe_configuration_revision',
                            field=models.PositiveBigIntegerField(blank=True, null=True)),
        migrations.AddField(model_name='backupattempt', name='target_sha256',
                            field=models.CharField(blank=True, default='', max_length=64), preserve_default=False),
        migrations.AddField(model_name='backupattempt', name='retry_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='backupattempt', name='failure_count',
                            field=models.PositiveIntegerField(default=0)),
        migrations.RemoveConstraint(model_name='backupattempt', name='backup_one_active_attempt'),
        migrations.AddConstraint(model_name='backupattempt', constraint=models.UniqueConstraint(
            fields=('configuration',), condition=models.Q(status__in=[
                'queued', 'running', 'stopping', 'local_verified']), name='backup_one_active_attempt')),
    ]
