from django.db import migrations, models


def creation_condition():
    return (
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
        | (models.Q(status='cancelled', group__isnull=True, sharing_clearance__isnull=True,
                    decided_by=models.F('applicant'), decided_by__isnull=False, decided_at__isnull=False, revision__gte=2,
                    notification_pending=False, notification_revision=0)
           & ~models.Q(decision_key='') & ~models.Q(decision_digest='')))


def membership_condition():
    return (
        models.Q(status='pending', revision=1, decided_by__isnull=True, decided_at__isnull=True,
                 membership_clearance__isnull=True, decision_key='', decision_digest='',
                 notification_pending=False, notification_revision=0)
        | ((models.Q(status='approved', kind='join', membership_clearance__isnull=False)
            | models.Q(status='approved', kind='leave', membership_clearance__isnull=True)
            | models.Q(status='rejected', membership_clearance__isnull=True))
           & models.Q(decided_by__isnull=False, decided_at__isnull=False, revision__gte=2,
                      notification_revision=models.F('revision'))
           & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
        | (models.Q(status='cancelled', membership_clearance__isnull=True,
                    decided_by=models.F('applicant'), decided_by__isnull=False, decided_at__isnull=False, revision__gte=2,
                    notification_pending=False, notification_revision=0)
           & ~models.Q(decision_key='') & ~models.Q(decision_digest='')))


class Migration(migrations.Migration):
    dependencies = [('documents', '0028_uploadgroupshare')]
    operations = [
        migrations.RemoveConstraint(model_name='groupcreationrequest', name='gcr_known_status'),
        migrations.RemoveConstraint(model_name='groupcreationrequest', name='gcr_decision_consistent'),
        migrations.RemoveConstraint(model_name='groupmembershiprequest', name='gmr_known_status'),
        migrations.RemoveConstraint(model_name='groupmembershiprequest', name='gmr_decision_consistent'),
        migrations.AlterField(model_name='groupcreationrequest', name='status', field=models.CharField(
            choices=[('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')], default='pending', max_length=16)),
        migrations.AlterField(model_name='groupmembershiprequest', name='status', field=models.CharField(
            choices=[('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')], default='pending', max_length=16)),
        migrations.AddConstraint(model_name='groupcreationrequest', constraint=models.CheckConstraint(
            condition=models.Q(status__in=['pending', 'approved', 'rejected', 'cancelled']), name='gcr_known_status')),
        migrations.AddConstraint(model_name='groupcreationrequest', constraint=models.CheckConstraint(
            condition=creation_condition(), name='gcr_decision_consistent')),
        migrations.AddConstraint(model_name='groupmembershiprequest', constraint=models.CheckConstraint(
            condition=models.Q(status__in=['pending', 'approved', 'rejected', 'cancelled']), name='gmr_known_status')),
        migrations.AddConstraint(model_name='groupmembershiprequest', constraint=models.CheckConstraint(
            condition=membership_condition(), name='gmr_decision_consistent')),
    ]
