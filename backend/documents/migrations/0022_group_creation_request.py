"""Passive W2-A schema: no creation, approval or notification delivery."""
from django.conf import settings
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [('documents', '0021_workspace_file_access'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='GroupCreationRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('applicant', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  related_name='group_creation_requests')),
                ('name', models.CharField(max_length=200)),
                ('version_ids', models.JSONField(default=list)),
                ('request_key', models.CharField(max_length=128)),
                ('request_digest', models.CharField(max_length=64)),
                ('reason', models.CharField(max_length=500, blank=True, default='')),
                ('status', models.CharField(max_length=16, default='pending', choices=[
        ('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')])),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('group', models.OneToOneField('documents.WorkspaceGroup', null=True, blank=True,
                                on_delete=models.PROTECT, related_name='creation_request')),
                ('decided_by', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='group_creation_decisions')),
                ('decided_at', models.DateTimeField(null=True, blank=True)),
                ('sharing_clearance', models.PositiveSmallIntegerField(null=True, blank=True)),
                ('decision_key', models.CharField(max_length=128, blank=True, default='')),
                ('decision_digest', models.CharField(max_length=64, blank=True, default='')),
                ('decision_reason', models.CharField(max_length=500, blank=True, default='')),
                ('notification_pending', models.BooleanField(default=False)),
                ('notification_revision', models.PositiveBigIntegerField(default=0)),
                ('created_at', models.DateTimeField(default=timezone.now)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['applicant', 'request_key'], name='gcr_request_key_unique'),
                models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected']),
                                                   name='gcr_known_status'),
                models.CheckConstraint(condition=models.Q(revision__gte=1), name='gcr_positive_revision'),
                models.CheckConstraint(condition=models.Q(sharing_clearance__isnull=True)
                                                   | models.Q(sharing_clearance__lte=3), name='gcr_clearance_bounds'),
                models.CheckConstraint(condition=(
                                models.Q(status='pending', revision=1, group__isnull=True, decided_by__isnull=True,
                                         decided_at__isnull=True, sharing_clearance__isnull=True, decision_key='',
                                         decision_digest='', notification_pending=False, notification_revision=0)
                                | (models.Q(status='approved', group__isnull=False, decided_by__isnull=False,
                                            decided_at__isnull=False, sharing_clearance__isnull=False,
                                            revision__gte=2, notification_revision=models.F('revision'))
                                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
                                | (models.Q(status='rejected', group__isnull=True, decided_by__isnull=False,
                                            decided_at__isnull=False, sharing_clearance__isnull=True,
                                            revision__gte=2, notification_revision=models.F('revision'))
                                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
                            ), name='gcr_decision_consistent'),
            ]},
        ),
    ]
