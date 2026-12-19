"""Opt-in MFA starts disabled; historical managed factors are not migrated."""
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('identity', '0007_user_deletion'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='VoluntaryMFA',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('enabled', models.BooleanField(default=False)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('encrypted_secret', models.BinaryField(blank=True, default=bytes)),
                ('last_used_step', models.BigIntegerField(default=-1)),
                ('recovery_hashes', models.JSONField(default=list)),
                ('candidate_secret', models.BinaryField(blank=True, default=bytes)),
                ('candidate_revision', models.PositiveBigIntegerField(default=1)),
                ('candidate_identity_revision', models.PositiveBigIntegerField(default=0)),
                ('candidate_expires_at', models.DateTimeField(blank=True, null=True)),
                ('failed_attempts', models.PositiveSmallIntegerField(default=0)),
                ('locked_until', models.DateTimeField(blank=True, null=True)),
                ('challenge_digest', models.CharField(blank=True, max_length=64)),
                ('challenge_expires_at', models.DateTimeField(blank=True, null=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.OneToOneField(on_delete=models.PROTECT, related_name='voluntary_mfa',
                                             to=settings.AUTH_USER_MODEL)),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(revision__gte=1, candidate_revision__gte=1),
                                       name='voluntary_mfa_positive_revisions'),
                models.CheckConstraint(condition=models.Q(failed_attempts__lte=5, last_used_step__gte=-1),
                                       name='voluntary_mfa_attempt_step_bounds'),
            ]},
        ),
        migrations.CreateModel(
            name='VoluntaryMFAEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(max_length=32)),
                ('successful', models.BooleanField()),
                ('reason', models.CharField(max_length=500)),
                ('factor_revision', models.PositiveBigIntegerField()),
                ('identity_revision', models.PositiveBigIntegerField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.ForeignKey(on_delete=models.PROTECT, related_name='voluntary_mfa_events',
                                          to=settings.AUTH_USER_MODEL)),
                ('actor', models.ForeignKey(on_delete=models.PROTECT, related_name='voluntary_mfa_events_authored',
                                           to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
