"""Passive private inbox relation; no delivery or approval replay."""
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('identity', '0005_administratorbinding'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='WorkspaceNotification',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('user', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                             related_name='workspace_notifications')),
                ('approval_type', models.CharField(max_length=24, choices=[
        ('group_create', 'Group creation'), ('group_join', 'Group joining'), ('group_leave', 'Group leaving')])),
                ('approval_id', models.PositiveBigIntegerField()),
                ('approval_revision', models.PositiveBigIntegerField()),
                ('outcome', models.CharField(max_length=16, choices=[('approved', 'Approved'), ('rejected', 'Rejected')])),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('read_at', models.DateTimeField(null=True, blank=True)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['user', 'approval_type', 'approval_id', 'approval_revision'],
                                                    name='workspace_notice_source_unique'),
                models.CheckConstraint(condition=models.Q(approval_type__in=['group_create', 'group_join', 'group_leave']),
                                                   name='workspace_notice_known_type'),
                models.CheckConstraint(condition=models.Q(outcome__in=['approved', 'rejected'],
                                                                       approval_id__gte=1, approval_revision__gte=2),
                                                   name='workspace_notice_valid_source'),
            ]},
        ),
    ]
