"""Optional backup control. Trusted deployment references never come from HTTP."""
import json
import hashlib
import os
import re
from time import monotonic
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Sum
from django.db.models.functions import Length
from django.utils import timezone

from documents.models import DocumentVersion
from documents.verification import _file_identity, _private_path
from identity.administration_views import require_workspace_administrator
from knowledge_bases.services import Conflict
from operations.models import BackupAttempt, BackupConfiguration, BackupControlEvent
from .local import _file, _trusted_path
from .transport import (BackupUnavailable, allowed_destination, canonical, digest,
                        profiles, target_profile)


INTERVAL_SECONDS = 18000
ASSET_KINDS = {'program', 'configuration', 'model', 'embedding', 'tokenizer',
               'dependencies', 'recovery_instructions', 'index'}


def _identifier(value, maximum=128):
    return (type(value) is str and re.fullmatch(
        rf'[A-Za-z0-9][A-Za-z0-9_.:-]{{0,{maximum - 1}}}', value) is not None)


def runtime_manifest():
    """Read the actual immutable recovery inventory, not an arbitrary source dir."""
    value = getattr(settings, 'MCP_RAG_BACKUP_RUNTIME_MANIFEST', '')
    if type(value) is not str or not value:
        raise BackupUnavailable('runtime_manifest_missing')
    try:
        path = _trusted_path(value)
        metadata = _file(path)
        if not 1 <= metadata['size'] <= 8 * 1024 * 1024:
            raise ValueError()
        raw = path.read_bytes()
        data = json.loads(raw)
        if digest(data) != metadata['sha256'] or canonical(data) != raw:
            raise ValueError()
        if (type(data) is not dict or set(data) != {'schema_version',
                'application_source_sha256', 'configuration_revision', 'assets',
                'recovery_material_refs', 'index_recovery', 'immutable_originals_retained'}
                or data['schema_version'] != 'mcp-rag-backup-runtime/v1'
                or type(data['application_source_sha256']) is not str
                or re.fullmatch('[0-9a-f]{64}', data['application_source_sha256']) is None
                or type(data['configuration_revision']) is not int
                or data['configuration_revision'] < 1
                or data['immutable_originals_retained'] is not True
                or data['index_recovery'] not in {'database', 'sealed_assets', 'rebuild_isolated'}
                or type(data['assets']) is not list or not 1 <= len(data['assets']) <= 100000
                or type(data['recovery_material_refs']) is not list
                or not 1 <= len(data['recovery_material_refs']) <= 100
                or any(not _identifier(ref) for ref in data['recovery_material_refs'])):
            raise ValueError()
        seen, kinds = set(), set()
        for asset in data['assets']:
            if (type(asset) is not dict or set(asset) != {'kind', 'path', 'size', 'sha256'}
                    or asset['kind'] not in ASSET_KINDS or type(asset['path']) is not str
                    or asset['path'] in seen or type(asset['size']) is not int or asset['size'] < 0
                    or type(asset['sha256']) is not str
                    or re.fullmatch('[0-9a-f]{64}', asset['sha256']) is None):
                raise ValueError()
            _trusted_path(asset['path'])
            seen.add(asset['path'])
            kinds.add(asset['kind'])
        if not ASSET_KINDS - {'index'} <= kinds or (
                data['index_recovery'] == 'sealed_assets' and 'index' not in kinds):
            raise BackupUnavailable('recovery_assets_incomplete')
        return data, metadata['sha256']
    except BackupUnavailable:
        raise
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise BackupUnavailable('runtime_manifest_invalid') from None


def sealing_key():
    reference = getattr(settings, 'MCP_RAG_BACKUP_SEALING_KEY_ID', '')
    path_value = getattr(settings, 'MCP_RAG_BACKUP_SEALING_KEY_FILE', '')
    if not _identifier(reference) or type(path_value) is not str or not path_value:
        raise BackupUnavailable('sealing_key_unavailable')
    try:
        path = _trusted_path(path_value)
        before = path.stat()
        if os.name != 'nt' and before.st_mode & 0o077:
            raise ValueError()
        _file(path, size=32)
        key = path.read_bytes()
        if len(key) != 32 or _file_identity(path.stat()) != _file_identity(before):
            raise ValueError()
        return reference, key
    except (OSError, ValueError, TypeError):
        raise BackupUnavailable('sealing_key_unavailable') from None


def source_inventory(*, verify_assets=False):
    source_id = getattr(settings, 'MCP_RAG_BACKUP_SOURCE_ID', '')
    result = {'source_id': source_id if _identifier(source_id) else None,
        'database_engine': connection.vendor, 'paths': [], 'baseline_bytes': 0,
        'ready': False, 'code': 'source_not_configured'}
    try:
        if result['source_id'] is None:
            raise BackupUnavailable('source_not_configured')
        if connection.vendor != 'sqlite':
            # PostgreSQL uses the established recovery pipeline; never relabel
            # a SQLite capture or pg_dump as a physical/WAL recovery chain.
            raise BackupUnavailable('database_backup_not_assembled')
        for kind, value in [('database', connection.settings_dict['NAME']),
                            ('originals', settings.MCP_RAG_OBJECT_ROOT),
                            ('local_backup', getattr(settings, 'MCP_RAG_BACKUP_ROOT', ''))]:
            if not value:
                raise BackupUnavailable('source_path_missing')
            path = _trusted_path(value)
            expected = path.is_file() if kind == 'database' else path.is_dir()
            result['paths'].append({'kind': kind, 'path': str(path),
                                    'status': 'available' if expected else 'missing'})
            if not expected or not os.access(path, os.R_OK):
                raise BackupUnavailable('source_path_missing')
        database, originals, backup = [Path(row['path']) for row in result['paths']]
        if (backup.is_relative_to(database.parent) or database.is_relative_to(backup)
                or backup.is_relative_to(originals) or originals.is_relative_to(backup)
                or os.name != 'nt' and backup.stat().st_mode & 0o077):
            raise BackupUnavailable('source_path_forbidden')
        data, manifest_sha = runtime_manifest()
        result['paths'].append({'kind': 'runtime_manifest',
            'path': getattr(settings, 'MCP_RAG_BACKUP_RUNTIME_MANIFEST'), 'status': 'available'})
        reference, _ = sealing_key()
        if reference not in data['recovery_material_refs']:
            raise BackupUnavailable('recovery_materials_incomplete')
        total = database.stat().st_size
        observations = []
        for asset in data['assets']:
            path = _trusted_path(asset['path'])
            # Never put backup encryption material in a package advertised as
            # recoverable without separately held decryption material.
            if path == _trusted_path(settings.MCP_RAG_BACKUP_SEALING_KEY_FILE):
                raise BackupUnavailable('recovery_materials_not_independent')
            available = path.is_file() and os.access(path, os.R_OK)
            result['paths'].append({'kind': 'asset', 'path': str(path),
                                    'status': 'available' if available else 'missing'})
            if not available:
                raise BackupUnavailable('recovery_assets_incomplete')
            info = path.stat()
            if info.st_size != asset['size']:
                raise BackupUnavailable('recovery_assets_incomplete')
            observations.append([info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns])
            if verify_assets:
                _file(path, size=asset['size'], sha256=asset['sha256'])
            total += asset['size']
        total += len(data['assets']) * 4096
        count = DocumentVersion.objects.count()
        if count > 100000:
            raise BackupUnavailable('source_inventory_limit')
        key_characters = DocumentVersion.objects.aggregate(total=Sum(Length('object_key')))['total'] or 0
        metadata_bound = (6 * key_characters + count * 1024 + len(canonical(data))
                          + len(data['assets']) * 1024 + 1024 * 1024)
        if metadata_bound > 24 * 1024 * 1024:
            raise BackupUnavailable('source_inventory_limit')
        total += DocumentVersion.objects.aggregate(total=Sum('size'))['total'] or 0
        if verify_assets:
            deadline = monotonic() + 180
            for version in DocumentVersion.objects.only('object_key', 'size', 'sha256').iterator(chunk_size=200):
                if monotonic() >= deadline:
                    raise BackupUnavailable('source_probe_budget_exceeded')
                _file(_private_path(version.object_key), size=version.size,
                      sha256=version.sha256, source_key=version.object_key)
        result.update(baseline_bytes=max(1, total + count * 4096 + 1024 * 1024),
                      ready=True, code='available')
        return result, {'runtime': data, 'runtime_sha256': manifest_sha, 'key_id': reference,
                        'asset_observation_sha256': digest(observations)}
    except BackupUnavailable as error:
        result['code'] = error.code
    except (OSError, ValueError, TypeError, KeyError):
        result['code'] = 'source_unavailable'
    return result, None


def binding(configuration, *, verify_assets=False):
    source, runtime = source_inventory(verify_assets=verify_assets)
    if not source['ready']:
        raise BackupUnavailable(source['code'])
    profile = target_profile(configuration.profile_id)
    root = allowed_destination(profile, configuration.target_root)
    checksum = digest({'source_id': source['source_id'], 'paths': source['paths'],
        'runtime_sha256': runtime['runtime_sha256'], 'key_id': runtime['key_id'],
        'asset_observation_sha256': runtime['asset_observation_sha256'],
        'key_sha256': hashlib.sha256(sealing_key()[1]).hexdigest(),
        'profile_sha256': profile['fingerprint'], 'target_root': root})
    return source, runtime, profile, checksum


def configuration_projection(configuration=None):
    configuration = configuration or BackupConfiguration.objects.filter(pk=1).first()
    source, runtime = source_inventory()
    current = configuration.current_attempt_id if configuration else None
    attempt = BackupAttempt.objects.filter(pk=current).first() if current else None
    enabled = configuration.enabled if configuration else False
    failure = configuration.last_failure_code if configuration else ''
    probe = configuration.probe if (configuration and configuration.probe
        and configuration.probe_configuration_revision == configuration.revision) else None
    try:
        targets = [{'id': item['id'], 'label': item['label']} for item in profiles()]
    except BackupUnavailable:
        targets = []
    ready = source['ready']
    code = source['code']
    if ready and (not configuration or not configuration.profile_id or not configuration.target_root):
        ready, code = False, 'target_not_configured'
    if ready:
        try:
            _, _, _, checksum = binding(configuration)
            if not probe or probe['configuration_sha256'] != checksum or probe['status'] != 'passed':
                ready, code = False, 'probe_required'
        except (BackupUnavailable, ValueError) as error:
            ready, code = False, getattr(error, 'code', 'target_path_forbidden')
    state = ('stopping' if attempt and attempt.status == 'stopping' else
        'disabled' if not enabled else 'not_ready' if not ready else
        'running' if attempt and attempt.status == 'running' else
        'failed' if failure else 'scheduled' if attempt and attempt.status in {'queued', 'local_verified'} else
        'succeeded' if configuration.last_remote_at else 'scheduled')
    point = configuration.last_remote_recovery_point_at if configuration else None
    stamp = lambda value: value.isoformat() if value else None
    return {'revision': configuration.revision if configuration else 1,
        'enabled': enabled, 'state': state,
        'configuration': {'profile_id': configuration.profile_id if configuration else '',
                          'target_root': configuration.target_root if configuration else ''},
        'profiles': targets, 'source': source, 'probe': probe,
        'schedule': {'interval_seconds': INTERVAL_SECONDS,
            'next_due_at': stamp(configuration.next_due_at) if configuration else None,
            'current_attempt_id': str(current) if current else None,
            'last_local_at': stamp(configuration.last_local_at) if configuration else None,
            'last_remote_at': stamp(configuration.last_remote_at) if configuration else None,
            'last_remote_recovery_point_at': stamp(point),
            'recovery_point_age_seconds': max(0, int((timezone.now() - point).total_seconds())) if point else None,
            'last_failure_code': failure},
        'readiness': {'ready': ready, 'code': code,
            'limitations': ['restore_not_verified'] + ([] if ready else [code])}}


def expected_revision(value):
    if type(value) is not int or value < 1:
        raise ValueError('Positive backup revision required')
    return value


def reason_value(value):
    if (type(value) is not str or not 1 <= len(value.strip()) <= 500
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError('Explicit backup control reason required')
    return value.strip()


def locked_configuration(actor, revision):
    require_workspace_administrator(actor)
    row, _ = BackupConfiguration.objects.select_for_update().get_or_create(pk=1)
    if row.revision != expected_revision(revision):
        raise Conflict('Backup configuration changed')
    return row


def control_event(row, actor, action, details):
    BackupControlEvent.objects.create(configuration=row, actor=actor,
        revision=row.revision, action=action, details=details)


def save_configuration(actor, payload):
    reason = reason_value(payload['reason'])
    profile = target_profile(payload['profile_id'])
    root = allowed_destination(profile, payload['target_root'])
    with transaction.atomic():
        row = locked_configuration(actor, payload['expected_revision'])
        if row.profile_id != profile['id'] or row.target_root != root or row.enabled:
            from .scheduling import fence_attempts
            before = row.enabled
            row.profile_id, row.target_root, row.enabled = profile['id'], root, False
            row.revision += 1
            row.probe = {}
            row.probe_configuration_revision = None
            row.last_failure_code = ''
            fence_attempts(row)
            row.save()
            control_event(row, actor, 'configure', {'enabled_before': before,
                'enabled_after': False, 'profile_id': profile['id'], 'reason': reason})
        require_workspace_administrator(actor)
    return configuration_projection(row)
