from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('agents', '0001_initial')]

    operations = [
        migrations.RemoveConstraint(
            model_name='agenttoolcall',
            name='agent_tool_name_known',
        ),
        migrations.AddConstraint(
            model_name='agenttoolcall',
            constraint=models.CheckConstraint(
                condition=models.Q(name__in=[
                    'search', 'entity_lookup', 'pdf_search', 'read_evidence',
                    'read_table', 'preview_region', 'table_calculate',
                ]),
                name='agent_tool_name_known',
            ),
        ),
    ]
