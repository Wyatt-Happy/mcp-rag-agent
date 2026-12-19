from django.db import migrations, models
import re


def recover_pending(apps, schema_editor):
    Run = apps.get_model('agents', 'AgentRun')
    Reservation = apps.get_model('operations', 'QuotaReservation')
    alias = schema_editor.connection.alias
    for key in Reservation.objects.using(alias).filter(state='reserved',
            idempotency_key__startswith='agent:run:').values_list('idempotency_key', flat=True).iterator():
        match = re.fullmatch(r'agent:run:([1-9][0-9]*):generation:1:model_tokens', key)
        if match:
            Run.objects.using(alias).filter(pk=int(match[1]), status__in=['cancelled', 'failed']).update(
                quota_reconciliation_pending=True)


def protect_pending(apps, schema_editor):
    recover_pending(apps, schema_editor)
    Run = apps.get_model('agents', 'AgentRun')
    if Run.objects.using(schema_editor.connection.alias).filter(quota_reconciliation_pending=True).exists():
        raise RuntimeError('Reconcile pending Agent budgets before reversing migration 0008')


class Migration(migrations.Migration):
    dependencies = [('agents', '0007_agentrun_execution_manifest'),
                    ('operations', '0003_quotabucket_quotareservation')]
    operations = [migrations.AddField(
        model_name='agentrun', name='quota_reconciliation_pending',
        field=models.BooleanField(default=False)),
        migrations.RunPython(recover_pending, protect_pending)]
