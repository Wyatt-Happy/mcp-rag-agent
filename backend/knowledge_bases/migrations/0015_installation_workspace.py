import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge_bases', '0014_project_default_intake_knowledge_base'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [migrations.CreateModel(
        name='InstallationWorkspace',
        fields=[
            ('id', models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
            ('initialization_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
            ('manifest', models.JSONField()),
            ('manifest_sha256', models.CharField(max_length=64)),
            ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
            ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('organization', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.organization')),
            ('project', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.project')),
            ('knowledge_base', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.knowledgebase')),
        ],
        options={'constraints': [models.CheckConstraint(condition=models.Q(pk=1), name='installation_workspace_singleton')]},
    )]
