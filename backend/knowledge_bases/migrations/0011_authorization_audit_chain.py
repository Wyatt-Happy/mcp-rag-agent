import hashlib
import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import migrations, models


CHAIN_VERSION = 'authorization-audit-v1'


def _digest(*, scope, scope_id, actor_id, subject_id, policy_version, action,
            details, previous_digest, created_at):
    payload = {
        'chain_version': CHAIN_VERSION,
        'scope': scope,
        'scope_id': scope_id,
        'actor_id': actor_id,
        'subject_id': subject_id,
        'policy_version': policy_version,
        'action': action,
        'details': details,
        'previous_digest': previous_digest,
        'created_at': created_at.isoformat(),
    }
    return hashlib.sha256(json.dumps(
        payload, cls=DjangoJSONEncoder, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def populate_chains(apps, schema_editor):
    streams = (
        ('OrganizationAccessChange', 'organization_id', 'organization'),
        ('ProjectAccessChange', 'project_id', 'project'),
        ('AccessChange', 'knowledge_base_id', 'knowledge_base'),
    )
    for model_name, scope_field, scope in streams:
        model = apps.get_model('knowledge_bases', model_name)
        grouped = {}
        for event in model.objects.order_by(scope_field, 'policy_version', 'pk'):
            grouped.setdefault(getattr(event, scope_field), []).append(event)
        for events in grouped.values():
            resource = model._meta.get_field(scope_field.removesuffix('_id')).remote_field.model
            resource.objects.filter(pk=getattr(events[0], scope_field)).update(
                audit_start_version=events[0].policy_version)
            previous = ''
            for event in events:
                event.previous_digest = previous
                event.event_digest = _digest(
                    scope=scope, scope_id=getattr(event, scope_field),
                    actor_id=event.actor_id, subject_id=event.subject_id,
                    policy_version=event.policy_version, action=event.action,
                    details=event.details, previous_digest=previous,
                    created_at=event.created_at,
                )
                previous = event.event_digest
            model.objects.bulk_update(events, ['previous_digest', 'event_digest'])


class Migration(migrations.Migration):
    dependencies = [('knowledge_bases', '0010_recovery_quarantine')]

    operations = [
        migrations.AddField(model_name='organization', name='audit_start_version',
                            field=models.PositiveBigIntegerField(default=0)),
        migrations.AddField(model_name='project', name='audit_start_version',
                            field=models.PositiveBigIntegerField(default=0)),
        migrations.AddField(model_name='knowledgebase', name='audit_start_version',
                            field=models.PositiveBigIntegerField(default=0)),
        migrations.AddField(
            model_name='organizationaccesschange', name='previous_digest',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='organizationaccesschange', name='event_digest',
            field=models.CharField(default='', max_length=64),
        ),
        migrations.AddField(
            model_name='projectaccesschange', name='previous_digest',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='projectaccesschange', name='event_digest',
            field=models.CharField(default='', max_length=64),
        ),
        migrations.AddField(
            model_name='accesschange', name='previous_digest',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='accesschange', name='event_digest',
            field=models.CharField(default='', max_length=64),
        ),
        migrations.RunPython(populate_chains, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='organizationaccesschange', name='event_digest',
            field=models.CharField(max_length=64),
        ),
        migrations.AlterField(
            model_name='projectaccesschange', name='event_digest',
            field=models.CharField(max_length=64),
        ),
        migrations.AlterField(
            model_name='accesschange', name='event_digest',
            field=models.CharField(max_length=64),
        ),
        migrations.AlterField(
            model_name='organizationaccesschange', name='previous_digest',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AlterField(
            model_name='projectaccesschange', name='previous_digest',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AlterField(
            model_name='accesschange', name='previous_digest',
            field=models.CharField(blank=True, max_length=64),
        ),
    ]
