from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('operations', '0004_quotabucket_quota_bucket_total_within_limit'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ResourcePressure',
            fields=[
                ('host_id', models.CharField(max_length=128, primary_key=True, serialize=False)),
                ('generation', models.CharField(max_length=128)),
                ('sequence', models.PositiveBigIntegerField()),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('observed_at', models.DateTimeField()),
                ('received_at', models.DateTimeField()),
                ('configuration_sha256', models.CharField(max_length=64)),
                ('sample', models.JSONField(default=dict)),
                ('sample_ok', models.BooleanField(default=False)),
                ('hold_level', models.PositiveSmallIntegerField(default=80)),
                ('low_since', models.DateTimeField(blank=True, null=True)),
            ],
            options={
                'permissions': [('manage_resource_pressure', 'Can report and resume resource pressure holds')],
                'constraints': [
                    models.CheckConstraint(condition=models.Q(hold_level__in=[0, 80, 90, 95]), name='resource_pressure_known_hold'),
                    models.CheckConstraint(condition=models.Q(sequence__gte=1, revision__gte=1), name='resource_pressure_positive_versions'),
                ],
            },
        ),
        migrations.CreateModel(
            name='ResourcePressureEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('revision', models.PositiveBigIntegerField()),
                ('action', models.CharField(choices=[('sample', '采样'), ('resume', '恢复')], max_length=16)),
                ('details', models.JSONField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('pressure', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='operations.resourcepressure')),
            ],
            options={'constraints': [models.UniqueConstraint(fields=('pressure', 'revision'), name='resource_pressure_event_revision_unique')]},
        ),
    ]
