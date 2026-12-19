"""Materialize a new isolated recovery directory; never open business traffic."""
import json
import os
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.db import connection

from .configuration import sealing_key
from .local import _file, _trusted_path
from .sealing import _decrypt, _sync_directory, _write_json, verify_generation
from .transport import BackupUnavailable


def _object_destination(root, reference):
    if (type(reference) is not str or not reference or '\\' in reference or ':' in reference
            or any(ord(char) < 32 for char in reference)
            or any(part in {'', '.', '..'} or part.rstrip(' .') != part for part in reference.split('/'))
            or str(PurePosixPath(reference)) != reference or PurePosixPath(reference).is_absolute()):
        raise BackupUnavailable('restored_object_path_invalid')
    result = root.joinpath(*reference.split('/'))
    result.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _trusted_path(result)
    return result


def restore_sealed_generation(*, backup_id, sealed_root, manifest_sha256, output):
    """The supplied hash must come from the independently retained receipt.

    This validates offline materials only. Restrictions after the snapshot,
    index rebuilding, old-primary fencing and runtime recovery remain gates.
    """
    root = _trusted_path(sealed_root)
    destination = _trusted_path(output)
    if (destination.exists() or not destination.parent.is_dir()
            or destination.is_relative_to(root) or root.is_relative_to(destination)
            or destination.is_relative_to(_trusted_path(settings.MCP_RAG_OBJECT_ROOT))
            or destination.is_relative_to(_trusted_path(connection.settings_dict['NAME']).parent)
            or os.name != 'nt' and destination.parent.stat().st_mode & 0o077):
        raise BackupUnavailable('restore_destination_forbidden')
    descriptor, metadata, private = verify_generation(backup_id, root=root)
    if metadata['sha256'] != manifest_sha256:
        raise BackupUnavailable('sealed_identity_conflict')
    key_id, key = sealing_key()
    destination.mkdir(mode=0o700)
    _write_json(destination / 'RECOVERY_NOT_RELEASED.json', {'backup_id': backup_id,
        'manifest_sha256': manifest_sha256, 'traffic_permitted': False,
        'execution_permitted': False, 'status': 'restoring'})
    originals = destination / 'originals'
    originals.mkdir(mode=0o700)
    assets = destination / 'runtime-assets'
    assets.mkdir(mode=0o700)
    sources = {item['version_id']: item for item in private['capture']['objects']}
    for material in descriptor['materials']:
        label = material['label']
        if label == 'database':
            target = destination / 'database.sqlite3'
        elif label.startswith('object/'):
            target = _object_destination(originals, sources[label.split('/', 1)[1]]['key'])
        elif label.startswith('asset/'):
            index = int(label.split('/', 1)[1])
            if not 0 <= index < len(private['runtime']['assets']):
                raise BackupUnavailable('sealed_manifest_invalid')
            target = assets / str(index)
        else:
            raise BackupUnavailable('sealed_manifest_invalid')
        if target.exists():
            _file(target, size=material['plain']['size'], sha256=material['plain']['sha256'])
        else:
            _decrypt(root / 'blobs' / material['cipher']['sha256'], target, material, key_id, key)
    _write_json(destination / 'recovery-inventory.json', private)
    receipt = {'backup_id': backup_id, 'manifest_sha256': manifest_sha256,
        'status': 'offline_material_verified', 'database_checked': True,
        'object_count': len(sources), 'asset_count': len(private['runtime']['assets']),
        'traffic_permitted': False, 'execution_permitted': False,
        'restore_verified': False, 'remaining': ['current_restriction_replay',
            'runtime_configuration', 'index_recovery', 'old_primary_fencing', 'isolated_runtime_acceptance']}
    _write_json(destination / 'OFFLINE_MATERIAL_RECEIPT.json', receipt)
    _sync_directory(destination)
    return receipt
