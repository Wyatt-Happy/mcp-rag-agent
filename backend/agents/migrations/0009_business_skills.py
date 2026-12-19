from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def initialize_comparison_draft(apps, schema_editor):
    Skill = apps.get_model('agents', 'BusinessSkill')
    Skill.objects.using(schema_editor.connection.alias).get_or_create(
        initialization_key='basic-comparison-v1',
        defaults={
            'name': '基础资料比较', 'task_kind': 'compare',
            'draft_text': '先核对资料版本及适用条件，再逐项对照受权证据。保留原有数值、单位和引文；列出差异、资料缺口以及需要人工确认的事项。证据不足时明确说明，不推断未提供的事实。',
            'enabled': False, 'revision': 1, 'published_version': None,
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ('agents', '0008_agentrun_quota_reconciliation_pending'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='BusinessSkill',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100)),
                ('task_kind', models.CharField(choices=[('qa', '问答'), ('compare', '资料比较')], max_length=16)),
                ('draft_text', models.TextField()),
                ('enabled', models.BooleanField(default=False)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('published_version', models.PositiveBigIntegerField(blank=True, null=True)),
                ('initialization_key', models.CharField(blank=True, max_length=64, null=True, unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                    related_name='created_business_skills', to=settings.AUTH_USER_MODEL)),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(revision__gte=1), name='business_skill_revision_positive'),
                models.CheckConstraint(condition=models.Q(task_kind__in=['qa', 'compare']), name='business_skill_task_kind_known'),
                models.CheckConstraint(condition=models.Q(published_version__isnull=True) | models.Q(published_version__gte=1),
                                       name='business_skill_published_positive'),
                models.CheckConstraint(condition=models.Q(enabled=False) | models.Q(published_version__isnull=False),
                                       name='business_skill_enabled_published'),
            ]},
        ),
        migrations.CreateModel(
            name='BusinessSkillVersion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('version', models.PositiveBigIntegerField()),
                ('name', models.CharField(max_length=100)),
                ('task_kind', models.CharField(choices=[('qa', '问答'), ('compare', '资料比较')], max_length=16)),
                ('text', models.TextField()),
                ('sha256', models.CharField(max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('published_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name='published_business_skill_versions', to=settings.AUTH_USER_MODEL)),
                ('skill', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name='versions', to='agents.businessskill')),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['skill', 'version'], name='business_skill_version_unique'),
                models.CheckConstraint(condition=models.Q(version__gte=1), name='business_skill_version_positive'),
                models.CheckConstraint(condition=models.Q(task_kind__in=['qa', 'compare']), name='business_skill_version_kind_known'),
            ]},
        ),
        migrations.RunPython(initialize_comparison_draft, migrations.RunPython.noop),
    ]
