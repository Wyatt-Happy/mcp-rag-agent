from django.db import migrations, models
from django.conf import settings
import django.db.models.deletion


def restore_alias_uniqueness(apps, schema_editor):
    """回退只用稳定ID代替已清空的名字，不恢复任何原名字节。"""
    Alias = apps.get_model('knowledge_graph', 'Alias')
    using = schema_editor.connection.alias
    for row in Alias.objects.using(using).filter(content_retired_at__isnull=False).order_by('pk'):
        suffix = 0
        name = f'__retired_alias_{row.pk}__'
        while Alias.objects.using(using).filter(entity_id=row.entity_id, name=name).exclude(pk=row.pk).exists():
            suffix += 1
            name = f'__retired_alias_{row.pk}_{suffix}__'
        Alias.objects.using(using).filter(pk=row.pk).update(name=name)


class Migration(migrations.Migration):
    dependencies = [('knowledge_graph', '0005_graphcandidate_confidence_range'),
                    ('documents', '0012_documentdeletion'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        *[migrations.AddField(model_name=name, name='content_retired_at',
                             field=models.DateTimeField(blank=True, null=True))
          for name in ['entity', 'alias', 'relationevidence', 'entitymerge', 'graphcandidate']],
        migrations.RemoveConstraint(model_name='alias', name='entity_alias_unique'),
        migrations.RunPython(migrations.RunPython.noop, restore_alias_uniqueness),
        migrations.AddConstraint(model_name='alias',
            constraint=models.UniqueConstraint(condition=models.Q(content_retired_at__isnull=True),
                                               fields=('entity', 'name'), name='entity_alias_unique')),
        migrations.CreateModel(name='GraphRetirement', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('asset_fingerprint', models.CharField(max_length=64)),
            ('details', models.JSONField(default=dict)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                         related_name='graph_retirements', to='documents.documentversion')),
            ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                          related_name='graph_retirements', to='documents.documentdeletion')),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                       related_name='graph_retirements', to=settings.AUTH_USER_MODEL)),
        ], options={'constraints': [models.UniqueConstraint(fields=['version', 'asset_fingerprint'],
                                                            name='graph_retirement_asset_unique')]}),
    ]
