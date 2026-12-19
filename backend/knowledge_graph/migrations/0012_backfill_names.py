"""Only derive the shortlist from the locked name. Never rewrite a source or a label."""
import hashlib
import unicodedata

from django.db import migrations, transaction


def backfill_names(apps, schema_editor):
    alias = schema_editor.connection.alias
    for table, field in (('Entity', 'canonical_name'), ('Alias', 'name')):
        objects = apps.get_model('knowledge_graph', table).objects.using(alias)
        ceiling = objects.order_by('-pk').values_list('pk', flat=True).first() or 0
        last = 0
        while last < ceiling:
            with transaction.atomic(using=alias):
                rows = list(objects.filter(pk__gt=last, pk__lte=ceiling, content_retired_at__isnull=True,
                                           lookup_digest__isnull=True).order_by('pk').select_for_update()
                            .only('pk', field)[:500])
                if not rows:
                    break
                for row in rows:
                    text = ' '.join(unicodedata.normalize('NFKC', getattr(row, field)).casefold().split())
                    row.lookup_digest = hashlib.sha256(text.encode()).hexdigest() if text else None
                objects.bulk_update(rows, ['lookup_digest'], batch_size=250)
                last = rows[-1].pk


class Migration(migrations.Migration):
    atomic = False
    dependencies = [('knowledge_graph', '0011_name_shortlist')]

    operations = [migrations.RunPython(backfill_names, migrations.RunPython.noop, atomic=False)]
