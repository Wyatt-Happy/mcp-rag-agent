"""Passive W1 schema; no backfill, approval or authorization activation."""
from django.conf import settings
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [('documents', '0020_deletion_worker_models'),
                    ('identity', '0005_administratorbinding'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='WorkspaceGroup',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=200)),
                ('creator', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='created_workspace_groups')),
                ('is_system', models.BooleanField(default=False)),
                ('active', models.BooleanField(default=True)),
                ('sharing_clearance', models.PositiveSmallIntegerField(default=0)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('created_at', models.DateTimeField(default=timezone.now)),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(is_system=True, creator__isnull=True) | models.Q(is_system=False, creator__isnull=False), name='workspace_group_creator_consistent'),
                models.UniqueConstraint(fields=['is_system'], condition=models.Q(is_system=True), name='workspace_system_group_unique'),
                models.CheckConstraint(condition=models.Q(sharing_clearance__lte=3, revision__gte=1), name='workspace_group_bounds'),
            ]},
        ),
        migrations.CreateModel(
            name='GroupMembership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group', models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)),
                ('user', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('active', models.BooleanField(default=True)),
                ('clearance', models.PositiveSmallIntegerField(default=0)),
                ('expires_at', models.DateTimeField(null=True, blank=True)),
                ('revision', models.PositiveBigIntegerField(default=1)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['group', 'user'], name='workspace_group_member_unique'),
                models.CheckConstraint(condition=models.Q(clearance__lte=3, revision__gte=1), name='workspace_membership_bounds'),
            ]},
        ),
        migrations.CreateModel(
            name='GroupFile',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group', models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)),
                ('version', models.ForeignKey('documents.DocumentVersion', on_delete=models.PROTECT)),
                ('added_by', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('origin', models.CharField(max_length=24, default='owner_share', choices=[('owner_share', 'Original uploader'), ('admin_assignment', 'Administrator assignment')])),
                ('active', models.BooleanField(default=True)),
                ('hidden', models.BooleanField(default=False)),
                ('expires_at', models.DateTimeField(null=True, blank=True)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('reason', models.CharField(max_length=500, blank=True, default='')),
                ('created_at', models.DateTimeField(default=timezone.now)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['group', 'version'], name='workspace_group_version_unique'),
                models.CheckConstraint(condition=models.Q(revision__gte=1), name='workspace_group_file_revision'),
                models.CheckConstraint(condition=models.Q(origin__in=['owner_share', 'admin_assignment']), name='workspace_group_file_origin'),
            ]},
        ),
        migrations.CreateModel(
            name='GroupDocumentControl',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group', models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)),
                ('document', models.ForeignKey('documents.Document', on_delete=models.PROTECT)),
                ('admin_disabled', models.BooleanField(default=False)),
                ('changed_by', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('reason', models.CharField(max_length=500)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['group', 'document'], name='workspace_group_control_unique'),
                models.CheckConstraint(condition=models.Q(revision__gte=1), name='workspace_group_control_revision'),
            ]},
        ),
        migrations.CreateModel(
            name='FileAssignment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('version', models.ForeignKey('documents.DocumentVersion', on_delete=models.PROTECT)),
                ('user', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('assigned_by', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='workspace_assignments_made')),
                ('active', models.BooleanField(default=True)),
                ('clearance', models.PositiveSmallIntegerField(default=0)),
                ('expires_at', models.DateTimeField(null=True, blank=True)),
                ('revision', models.PositiveBigIntegerField(default=1)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['version', 'user'], name='workspace_file_assignment_unique'),
                models.CheckConstraint(condition=models.Q(clearance__lte=3, revision__gte=1), name='workspace_assignment_bounds'),
            ]},
        ),
        migrations.CreateModel(
            name='QuestionExclusion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('user', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('document', models.ForeignKey('documents.Document', on_delete=models.PROTECT)),
                ('excluded', models.BooleanField(default=True)),
                ('revision', models.PositiveBigIntegerField(default=1)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['user', 'document'], name='workspace_question_exclusion_unique'),
                models.CheckConstraint(condition=models.Q(revision__gte=1), name='workspace_exclusion_revision'),
            ]},
        ),
        migrations.CreateModel(
            name='WorkspaceEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('actor', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('group', models.ForeignKey('documents.WorkspaceGroup', null=True, blank=True, on_delete=models.PROTECT)),
                ('version', models.ForeignKey('documents.DocumentVersion', null=True, blank=True, on_delete=models.PROTECT)),
                ('action', models.CharField(max_length=40)),
                ('target_type', models.CharField(max_length=32, blank=True, default='')),
                ('target_id', models.PositiveBigIntegerField(null=True, blank=True)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('result', models.CharField(max_length=16, default='allowed')),
                ('details', models.JSONField(default=dict)),
                ('created_at', models.DateTimeField(default=timezone.now)),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(revision__gte=1), name='workspace_event_revision'),
            ]},
        ),
        migrations.AddField(
            model_name='document', name='sharing_allowed',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='document', name='globally_blocked',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='document', name='workspace_revision',
            field=models.PositiveBigIntegerField(default=1),
        ),
        migrations.AddConstraint(
            model_name='document',
            constraint=models.CheckConstraint(condition=models.Q(workspace_revision__gte=1), name='document_workspace_revision'),
        ),
        migrations.AddField(
            model_name='documentversion', name='source_upload',
            field=models.OneToOneField('documents.uploadsession', null=True, blank=True, on_delete=models.PROTECT, related_name='original_version'),
        ),
        migrations.AddField(
            model_name='documentversion', name='source_clearance',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddConstraint(
            model_name='documentversion',
            constraint=models.CheckConstraint(condition=models.Q(source_clearance__lte=3), name='document_source_clearance_range'),
        ),
    ]
