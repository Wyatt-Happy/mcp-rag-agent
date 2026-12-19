"""A probe performs admission only; it never schedules or captures company data."""
import uuid

from django.db import transaction
from django.utils import timezone

from identity.administration_views import require_workspace_administrator
from knowledge_bases.services import Conflict
from .configuration import (binding, configuration_projection, control_event,
                            expected_revision, locked_configuration)
from .transport import BackupUnavailable, digest, probe_destination


CHECKS = ('source', 'connection', 'authentication', 'host_identity', 'destination',
          'read_write', 'space', 'atomic_commit', 'sealing')


def inspect_configuration(row):
    checks = [{'name': name, 'status': 'blocked', 'code': 'not_checked'} for name in CHECKS]
    checksum = digest({'revision': row.revision, 'profile_id': row.profile_id,
                       'target_root': row.target_root})
    code = 'source_unavailable'
    try:
        source, runtime, profile, checksum = binding(row, verify_assets=True)
        checks[0].update(status='passed', code='available')
        checks[-1].update(status='passed', code='available')
        result = probe_destination(profile, row.target_root, probe_id=uuid.uuid4(),
                                   minimum_bytes=source['baseline_bytes'])
        if not result['ok']:
            raise BackupUnavailable(result['code'])
        for item in checks:
            item.update(status='passed', code='available')
        code = 'available'
    except (BackupUnavailable, ValueError) as error:
        code = getattr(error, 'code', 'target_path_forbidden')
        name = ('host_identity' if 'host_identity' in code else
            'authentication' if 'authentication' in code else
            'space' if 'space' in code else
            'read_write' if 'writ' in code or 'readback' in code or 'cleanup' in code else
            'destination' if code.startswith('target_') else
            'connection' if code.startswith(('connection_', 'ssh_', 'remote_')) else 'source')
        next(item for item in checks if item['name'] == name).update(status='failed', code=code)
    return {'status': 'passed' if code == 'available' else 'failed',
        'checked_at': timezone.now().isoformat(), 'configuration_sha256': checksum,
        'checks': checks, 'code': code}


def run_probe(actor, revision):
    expected_revision(revision)
    with transaction.atomic():
        row = locked_configuration(actor, revision)
    result = inspect_configuration(row)
    with transaction.atomic():
        current = locked_configuration(actor, revision)
        if (current.profile_id, current.target_root) != (row.profile_id, row.target_root):
            raise Conflict('Backup configuration changed')
        if result['status'] == 'passed' and binding(current)[3] != result['configuration_sha256']:
            raise Conflict('Backup configuration changed')
        current.probe = result
        current.probe_configuration_revision = current.revision
        current.save(update_fields=['probe', 'probe_configuration_revision', 'updated_at'])
        control_event(current, actor, 'probe', {'status': result['status'], 'code': result['code']})
        require_workspace_administrator(actor)
    return configuration_projection(current)
