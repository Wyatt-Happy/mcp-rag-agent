from importlib import import_module

from django.db import migrations, models

ConcurrentIndex = import_module('.0010_alias_lookup', __package__).AliasIndex


class Migration(migrations.Migration):
    atomic = False
    dependencies = [('knowledge_graph', '0013_alias_digest')]

    operations = [
        ConcurrentIndex(
            model_name='entity',
            index=models.Index(fields=['lookup_digest'], name='graph_entity_digest',
                               condition=models.Q(content_retired_at__isnull=True)),
        ),
    ]
