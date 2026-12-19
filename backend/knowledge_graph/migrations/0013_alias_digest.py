from importlib import import_module

from django.db import migrations, models

ConcurrentIndex = import_module('.0010_alias_lookup', __package__).AliasIndex


class Migration(migrations.Migration):
    atomic = False
    dependencies = [('knowledge_graph', '0012_backfill_names')]

    operations = [
        ConcurrentIndex(
            model_name='alias',
            index=models.Index(fields=['lookup_digest'], name='graph_alias_digest',
                               condition=models.Q(content_retired_at__isnull=True)),
        ),
    ]
