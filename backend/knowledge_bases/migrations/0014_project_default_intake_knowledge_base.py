from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('knowledge_bases', '0013_audit_insert_timestamp')]
    operations = [
        migrations.AddField(
            model_name='project', name='default_intake_knowledge_base',
            field=models.ForeignKey(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT, related_name='+',
                to='knowledge_bases.knowledgebase')),
    ]
