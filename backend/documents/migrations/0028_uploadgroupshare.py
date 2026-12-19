import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0027_uploadclassification')]

    operations = [
        migrations.CreateModel(
            name='UploadGroupShare',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False, verbose_name='ID')),
                ('system_confirmed', models.BooleanField(default=False)),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('shared', 'Shared'),
                    ('rejected', 'Rejected'), ('cancelled', 'Cancelled')], default='pending', max_length=16)),
                ('reason_code', models.CharField(blank=True, default='waiting_upload', max_length=32,
                    choices=[('', 'No error'), ('waiting_upload', 'Waiting for original version'),
                        ('waiting_publication', 'Waiting for publication'),
                        ('dependency_unavailable', 'Temporary dependency failure'),
                        ('retry_exhausted', 'Dependency retries exhausted'),
                        ('eligibility_changed', 'Sharing permission changed'),
                        ('source_changed', 'Original upload binding changed'),
                        ('upload_failed', 'Upload did not complete'),
                        ('original_deleted', 'Original file deleted'),
                        ('user_cancelled', 'Sharing cancelled by uploader'),
                        ('upload_cancelled', 'Upload cancelled')])),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('next_attempt_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('group', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    to='documents.workspacegroup')),
                ('upload_session', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                    related_name='group_share', to='documents.uploadsession')),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(status__in=[
                    'pending', 'shared', 'rejected', 'cancelled']), name='upload_group_share_status'),
                models.CheckConstraint(condition=models.Q(reason_code__in=[
                    '', 'waiting_upload', 'waiting_publication', 'dependency_unavailable',
                    'retry_exhausted', 'eligibility_changed', 'source_changed', 'upload_failed',
                    'original_deleted', 'user_cancelled', 'upload_cancelled']),
                    name='upload_group_share_reason'),
                models.CheckConstraint(condition=models.Q(attempts__lte=5),
                    name='upload_group_share_attempt_bound'),
                models.CheckConstraint(condition=models.Q(status='pending')
                    | models.Q(next_attempt_at__isnull=True), name='upload_group_share_terminal'),
            ]},
        ),
    ]
