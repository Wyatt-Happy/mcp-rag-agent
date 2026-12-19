from django.conf import settings
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge_bases', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='knowledgebase', name='access_scope',
            field=models.CharField(choices=[('organization', '组织共用'), ('project', '项目共用'), ('restricted', '项目受限')], default='restricted', max_length=16),
        ),
        migrations.AddConstraint(
            model_name='knowledgebase',
            constraint=models.CheckConstraint(condition=models.Q(('access_scope__in', ['organization', 'project', 'restricted'])), name='kb_access_scope_known'),
        ),
        migrations.CreateModel(
            name='OrganizationMembership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('role', models.CharField(choices=[('reader', '查询者'), ('uploader', '上传者'), ('reviewer', '资料审核者'), ('manager', '库管理员'), ('security', '安全管理员'), ('operations', '运维人员')], default='reader', max_length=16)),
                ('clearance', models.PositiveSmallIntegerField(default=0)),
                ('denied', models.BooleanField(default=False)),
                ('expires_at', models.DateTimeField(blank=True, null=True)),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.organization')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddConstraint(
            model_name='organizationmembership',
            constraint=models.UniqueConstraint(fields=('user', 'organization'), name='org_membership_user_unique'),
        ),
        migrations.AddConstraint(
            model_name='organizationmembership',
            constraint=models.CheckConstraint(condition=models.Q(('clearance__lte', 3)), name='org_membership_clearance_range'),
        ),
        migrations.AddConstraint(
            model_name='organizationmembership',
            constraint=models.CheckConstraint(condition=models.Q(('role__in', ['reader', 'uploader', 'reviewer', 'manager', 'security', 'operations'])), name='org_membership_role_known'),
        ),
        migrations.CreateModel(
            name='ProjectMembership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('role', models.CharField(choices=[('reader', '查询者'), ('uploader', '上传者'), ('reviewer', '资料审核者'), ('manager', '库管理员'), ('security', '安全管理员'), ('operations', '运维人员')], default='reader', max_length=16)),
                ('clearance', models.PositiveSmallIntegerField(default=0)),
                ('denied', models.BooleanField(default=False)),
                ('expires_at', models.DateTimeField(blank=True, null=True)),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.project')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddConstraint(
            model_name='projectmembership',
            constraint=models.UniqueConstraint(fields=('user', 'project'), name='project_membership_user_unique'),
        ),
        migrations.AddConstraint(
            model_name='projectmembership',
            constraint=models.CheckConstraint(condition=models.Q(('clearance__lte', 3)), name='project_membership_clearance_range'),
        ),
        migrations.AddConstraint(
            model_name='projectmembership',
            constraint=models.CheckConstraint(condition=models.Q(('role__in', ['reader', 'uploader', 'reviewer', 'manager', 'security', 'operations'])), name='project_membership_role_known'),
        ),
        migrations.CreateModel(
            name='AccessRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(choices=[('read', '查询'), ('upload', '上传'), ('review', '审核'), ('manage', '管理'), ('manage_acl', '授权管理'), ('operate', '运维')], max_length=16)),
                ('requested_role', models.CharField(choices=[('reader', '查询者'), ('uploader', '上传者'), ('reviewer', '资料审核者'), ('manager', '库管理员'), ('security', '安全管理员'), ('operations', '运维人员')], max_length=16)),
                ('clearance', models.PositiveSmallIntegerField(default=0)),
                ('expires_at', models.DateTimeField(blank=True, null=True)),
                ('status', models.CharField(choices=[('pending', '待审批'), ('approved', '已批准'), ('rejected', '已拒绝'), ('cancelled', '已取消')], default='pending', max_length=16)),
                ('decision_reason', models.CharField(blank=True, max_length=500)),
                ('decided_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('decided_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='decided_access_requests', to=settings.AUTH_USER_MODEL)),
                ('knowledge_base', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.knowledgebase')),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.project')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddConstraint(
            model_name='accessrequest',
            constraint=models.UniqueConstraint(condition=models.Q(('status', 'pending')), fields=('user', 'knowledge_base', 'action', 'status'), name='pending_access_request_unique'),
        ),
        migrations.AddConstraint(
            model_name='accessrequest',
            constraint=models.CheckConstraint(condition=models.Q(('clearance__lte', 3)), name='access_request_clearance_range'),
        ),
        migrations.AddConstraint(
            model_name='accessrequest',
            constraint=models.CheckConstraint(condition=models.Q(('action__in', ['read', 'upload', 'review', 'manage', 'manage_acl', 'operate'])), name='access_request_action_known'),
        ),
        migrations.AddConstraint(
            model_name='accessrequest',
            constraint=models.CheckConstraint(condition=models.Q(('requested_role__in', ['reader', 'uploader', 'reviewer', 'manager', 'security', 'operations'])), name='access_request_role_known'),
        ),
        migrations.AddConstraint(
            model_name='accessrequest',
            constraint=models.CheckConstraint(condition=models.Q(('status__in', ['pending', 'approved', 'rejected', 'cancelled'])), name='access_request_status_known'),
        ),
        migrations.AddField(
            model_name='accesschange', name='action',
            field=models.CharField(default='grant', max_length=32),
        ),
        migrations.AddField(
            model_name='accesschange', name='details',
            field=models.JSONField(default=dict),
        ),
    ]
