"""Passive W2-B relations; no invitations or memberships are created."""
from django.conf import settings
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [('documents', '0022_group_creation_request'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='GroupInvitation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group', models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)),
                ('issued_by', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('token_digest', models.CharField(max_length=64, unique=True)),
                ('expires_at', models.DateTimeField()),
                ('max_uses', models.PositiveSmallIntegerField(default=1)),
                ('uses', models.PositiveSmallIntegerField(default=0)),
                ('revoked', models.BooleanField(default=False)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('created_at', models.DateTimeField(default=timezone.now)),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(max_uses__gte=1, max_uses__lte=100,
                                uses__lte=models.F('max_uses'), revision__gte=1), name='group_invitation_bounds'),
            ]},
        ),
        migrations.CreateModel(
            name='GroupMembershipRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group', models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)),
                ('kind', models.CharField(max_length=8, choices=[('join', 'Join'), ('leave', 'Leave')])),
                ('applicant', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  related_name='group_membership_requests')),
                ('invitation', models.ForeignKey('documents.GroupInvitation', null=True, blank=True,
                                   on_delete=models.PROTECT)),
                ('membership_revision', models.PositiveBigIntegerField(default=0)),
                ('request_key', models.CharField(max_length=128)),
                ('request_digest', models.CharField(max_length=64)),
                ('reason', models.CharField(max_length=500, blank=True, default='')),
                ('status', models.CharField(max_length=16, default='pending', choices=[
        ('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')])),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('decided_by', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='group_membership_decisions')),
                ('decided_at', models.DateTimeField(null=True, blank=True)),
                ('membership_clearance', models.PositiveSmallIntegerField(null=True, blank=True)),
                ('decision_key', models.CharField(max_length=128, blank=True, default='')),
                ('decision_digest', models.CharField(max_length=64, blank=True, default='')),
                ('decision_reason', models.CharField(max_length=500, blank=True, default='')),
                ('notification_pending', models.BooleanField(default=False)),
                ('notification_revision', models.PositiveBigIntegerField(default=0)),
                ('created_at', models.DateTimeField(default=timezone.now)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['applicant', 'kind', 'request_key'], name='gmr_request_key_unique'),
                models.UniqueConstraint(fields=['applicant', 'group', 'kind'],
                                                    condition=models.Q(status='pending'), name='gmr_pending_target_unique'),
                models.CheckConstraint(condition=models.Q(kind__in=['join', 'leave']), name='gmr_known_kind'),
                models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected']),
                                                   name='gmr_known_status'),
                models.CheckConstraint(condition=models.Q(revision__gte=1), name='gmr_positive_revision'),
                models.CheckConstraint(condition=models.Q(membership_clearance__isnull=True)
                                                   | models.Q(membership_clearance__lte=3), name='gmr_clearance_bounds'),
                models.CheckConstraint(condition=models.Q(kind='join') | models.Q(invitation__isnull=True),
                                                   name='gmr_invitation_join_only'),
                models.CheckConstraint(condition=(
                                models.Q(status='pending', revision=1, decided_by__isnull=True, decided_at__isnull=True,
                                         membership_clearance__isnull=True, decision_key='', decision_digest='',
                                         notification_pending=False, notification_revision=0)
                                | ((models.Q(status='approved', kind='join', membership_clearance__isnull=False)
                                    | models.Q(status='approved', kind='leave', membership_clearance__isnull=True)
                                    | models.Q(status='rejected', membership_clearance__isnull=True))
                                   & models.Q(decided_by__isnull=False, decided_at__isnull=False, revision__gte=2,
                                              notification_revision=models.F('revision'))
                                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
                            ), name='gmr_decision_consistent'),
            ]},
        ),
    ]
