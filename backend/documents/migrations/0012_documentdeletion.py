from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [('documents', '0010_uploadsession_process_overrides'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(name='DocumentDeletion', fields=[
        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
        ('identity_revision', models.PositiveBigIntegerField()),
        ('requested_revision', models.PositiveBigIntegerField()),
        ('policy_version', models.PositiveBigIntegerField()),
        ('source_key', models.CharField(max_length=500)),
        ('source_sha256', models.CharField(max_length=64)),
        ('source_size', models.PositiveBigIntegerField()),
        ('reason', models.CharField(max_length=500)),
        ('status', models.CharField(choices=[('pending', '待清理'), ('blocked', '清理受阻'), ('core_purged', '原文与解析索引已清理')], default='pending', max_length=16)),
        ('blocked_reason', models.CharField(blank=True, default='', max_length=64)),
        ('remaining_asset_groups', models.JSONField(default=list)),
        ('requested_at', models.DateTimeField(default=django.utils.timezone.now)),
        ('core_purged_at', models.DateTimeField(blank=True, null=True)),
        ('requested_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ('version', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='deletion_request', to='documents.documentversion')),
    ], options={'constraints': [
        models.CheckConstraint(condition=models.Q(status__in=['pending', 'blocked', 'core_purged']), name='document_deletion_status_known'),
        models.CheckConstraint(condition=models.Q(identity_revision__gte=1, requested_revision__gte=1, policy_version__gte=1), name='document_deletion_revisions_positive'),
        models.CheckConstraint(condition=~models.Q(reason=''), name='document_deletion_reason_required'),
    ]})]
