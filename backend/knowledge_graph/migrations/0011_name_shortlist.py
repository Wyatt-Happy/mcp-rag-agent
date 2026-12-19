"""Nullable keys keep the old writer and old rows compatible."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge_graph', '0010_alias_lookup')]

    operations = [
        migrations.AddField(model_name=table, name='lookup_digest',
                            field=models.CharField(editable=False, max_length=64, null=True))
        for table in ('alias', 'entity')
    ]
