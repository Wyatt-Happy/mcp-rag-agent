"""Resume fixed ciphertext; only the receiver's complete commit is success."""
from django.conf import settings

from .local import _file, _trusted_path
from .receiver import RECEIVER_PROGRAM
from .transport import BackupUnavailable, exchange


RECEIVER_CODES = {'target_path_forbidden', 'receiver_request_invalid',
    'receiver_file_invalid', 'receiver_file_changed', 'receiver_material_invalid',
    'receiver_size_mismatch', 'receiver_hash_mismatch', 'receiver_manifest_invalid',
    'receiver_commit_invalid', 'receiver_offset_conflict', 'receiver_transfer_incomplete',
    'receiver_parent_invalid', 'receiver_identity_conflict', 'receiver_parent_conflict',
    'receiver_busy', 'receiver_dependency_missing', 'receiver_storage_unavailable',
    'receiver_unavailable'}


def _result(value):
    if type(value.get('ok')) is not bool or type(value.get('code')) is not str:
        raise BackupUnavailable('transport_response_invalid')
    if not value['ok']:
        if set(value) != {'ok', 'code'} or value['code'] not in RECEIVER_CODES:
            raise BackupUnavailable('transport_response_invalid')
        raise BackupUnavailable(value['code'])
    return value


def _send(profile, common, path, expected, checkpoint):
    _trusted_path(path)
    _file(path, size=expected['size'], sha256=expected['sha256'])
    data = {**common, 'sha256': expected['sha256'], 'size': expected['size']}
    verification_budget = min(900, max(25, expected['size'] // (10 * 1024 * 1024) + 30))
    result = _result(exchange(profile, RECEIVER_PROGRAM, {**data, 'action': 'stat'},
                             timeout_seconds=verification_budget))
    def offset(value):
        if (set(value) != {'ok', 'code', 'offset', 'complete'} or value['code'] != 'available'
                or type(value['offset']) is not int or not 0 <= value['offset'] <= expected['size']
                or type(value['complete']) is not bool or value['complete'] != (value['offset'] == expected['size'])):
            raise BackupUnavailable('transport_response_invalid')
        return value['offset']
    position = offset(result)
    with path.open('rb') as reader:
        while position < expected['size']:
            checkpoint('transferring')
            length = min(8 * 1024 * 1024, expected['size'] - position)
            reader.seek(position)
            result = _result(exchange(profile, RECEIVER_PROGRAM, {**data, 'action': 'put',
                'offset': position, 'length': length}, stream=reader, length=length,
                timeout_seconds=max(120, verification_budget)))
            following = offset(result)
            if following != position + length:
                raise BackupUnavailable('transport_response_invalid')
            position = following
    _file(path, size=expected['size'], sha256=expected['sha256'])


def transfer_generation(profile, target_root, descriptor, metadata, checkpoint):
    root = _trusted_path(settings.MCP_RAG_BACKUP_ROOT) / '.sealed'
    common = {'root': target_root, 'allowed_roots': profile['allowed_roots'],
              'source_id': descriptor['source_id']}
    sent = set()
    for item in [descriptor['private_manifest'], *descriptor['materials']]:
        expected = item['cipher']
        if expected['sha256'] not in sent:
            checkpoint('transferring')
            _send(profile, common, root / 'blobs' / expected['sha256'], expected, checkpoint)
            sent.add(expected['sha256'])
    _send(profile, common, root / descriptor['backup_id'] / 'manifest.json', metadata, checkpoint)
    # This checkpoint marks entry to the bounded atomic commit. Disabling now
    # waits for the commit response; no further generation or transfer starts.
    checkpoint('atomic_commit')
    total = sum(item['cipher']['size'] for item in descriptor['materials'])
    commit_budget = min(900, max(25, total // (10 * 1024 * 1024) + 30))
    result = _result(exchange(profile, RECEIVER_PROGRAM, {**common, 'action': 'commit',
        'backup_id': descriptor['backup_id'], 'manifest_sha256': metadata['sha256'],
        'manifest_size': metadata['size']}, timeout_seconds=commit_budget))
    if (set(result) != {'ok', 'code', 'backup_id', 'manifest_sha256', 'source_id',
            'recovery_point_at', 'restore_verified'} or result['code'] != 'remote_committed'
            or result['backup_id'] != descriptor['backup_id'] or result['manifest_sha256'] != metadata['sha256']
            or result['source_id'] != descriptor['source_id']
            or result['recovery_point_at'] != descriptor['recovery_point_at']
            or result['restore_verified'] is not False):
        raise BackupUnavailable('transport_response_invalid')
    return result
