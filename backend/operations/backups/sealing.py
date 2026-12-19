"""Immutable AES-GCM materials; decryption and SQLite checks precede transfer."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.conf import settings
from documents.verification import _file_identity

from operations.disk_space import VolumeWriteBudget
from .configuration import runtime_manifest, sealing_key
from .local import (_database, _file, _objects, _trusted_path, capture_local_backup)
from .transport import BackupUnavailable, canonical, digest


MAGIC = b'MRAG1'


def _sync_directory(path):
    if os.name != 'nt':
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _root():
    root = _trusted_path(settings.MCP_RAG_BACKUP_ROOT) / '.sealed'
    root.mkdir(mode=0o700, exist_ok=True)
    _trusted_path(root)
    (root / 'blobs').mkdir(mode=0o700, exist_ok=True)
    _trusted_path(root / 'blobs')
    return root


def _write_json(path, value):
    raw = canonical(value)
    with path.open('xb') as writer:
        writer.write(raw)
        writer.flush()
        os.fsync(writer.fileno())
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


def _aad(key_id, plain):
    return canonical({'key_id': key_id, 'size': plain['size'], 'sha256': plain['sha256']})


def _encrypt(path, plain, key_id, key, root):
    _trusted_path(path)
    _file(path, size=plain['size'], sha256=plain['sha256'])
    cache = root / 'cache'
    cache.mkdir(mode=0o700, exist_ok=True)
    _trusted_path(cache)
    cache_path = cache / digest({'key_id': key_id,
        'key_sha256': hashlib.sha256(key).hexdigest(), 'plain': plain})
    if cache_path.exists():
        cached, _ = _read_descriptor(cache_path)
        if (type(cached) is not dict or set(cached) != {'size', 'sha256'}
                or type(cached['size']) is not int or cached['size'] != plain['size'] + 33
                or type(cached['sha256']) is not str
                or re.fullmatch('[0-9a-f]{64}', cached['sha256']) is None):
            raise BackupUnavailable('sealed_material_invalid')
        _file(root / 'blobs' / cached['sha256'], size=cached['size'], sha256=cached['sha256'])
        return cached
    temporary = root / 'blobs' / ('.' + str(uuid.uuid4()))
    nonce = os.urandom(12)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(_aad(key_id, plain))
    try:
        with VolumeWriteBudget(root, max(1, plain['size'] + 33)) as budget:
            with path.open('rb') as reader, temporary.open('xb') as writer:
                before = os.fstat(reader.fileno())
                budget.write(writer, MAGIC + nonce)
                for block in iter(lambda: reader.read(65536), b''):
                    budget.write(writer, encryptor.update(block))
                budget.write(writer, encryptor.finalize() + encryptor.tag)
                if _file_identity(before) != _file_identity(os.fstat(reader.fileno())):
                    raise BackupUnavailable('source_changed')
                os.fsync(writer.fileno())
        observed = _file(temporary)
        target = root / 'blobs' / observed['sha256']
        if target.exists():
            _file(target, **observed)
            temporary.unlink()
        else:
            temporary.rename(target)
            target.chmod(0o600)
        _sync_directory(target.parent)
        _write_json(cache_path, observed)
        _sync_directory(cache)
        return {'sha256': observed['sha256'], 'size': observed['size']}
    except BaseException:
        if temporary.exists() and not temporary.is_symlink():
            temporary.unlink()
        raise


def _decrypt(blob, destination, material, key_id, key):
    _trusted_path(blob)
    _file(blob, size=material['cipher']['size'], sha256=material['cipher']['sha256'])
    try:
        with VolumeWriteBudget(destination.parent, max(1, material['plain']['size'])) as budget, \
                blob.open('rb') as reader, destination.open('xb') as writer:
            header = reader.read(17)
            if len(header) != 17 or header[:5] != MAGIC:
                raise BackupUnavailable('sealed_material_invalid')
            reader.seek(-16, os.SEEK_END)
            decryptor = Cipher(algorithms.AES(key), modes.GCM(header[5:], reader.read(16))).decryptor()
            decryptor.authenticate_additional_data(_aad(key_id, material['plain']))
            reader.seek(17)
            remaining = material['cipher']['size'] - 33
            if remaining < 0:
                raise BackupUnavailable('sealed_material_invalid')
            while remaining:
                block = reader.read(min(65536, remaining))
                if not block:
                    raise BackupUnavailable('sealed_material_invalid')
                budget.write(writer, decryptor.update(block))
                remaining -= len(block)
            budget.write(writer, decryptor.finalize())
            writer.flush()
            os.fsync(writer.fileno())
        _file(destination, size=material['plain']['size'], sha256=material['plain']['sha256'])
        destination.chmod(0o600)
    except (ValueError, InvalidTag):
        raise BackupUnavailable('sealed_material_invalid') from None


def _catalog(database):
    result = []
    with _database(database, readonly=True) as wrapper, wrapper.cursor() as cursor:
        # All application state, including derived records and restriction
        # watermarks, lives in this exact DB. Do not invent a PG LSN for SQLite.
        for table in sorted(wrapper.introspection.table_names(cursor)):
            quote = wrapper.ops.quote_name
            # SQLite's Django field introspection probes JSON support through
            # the global connection registry. This standalone read-only wrapper
            # intentionally has no registered alias; inspect its own schema.
            cursor.execute('PRAGMA table_info(' + quote(table) + ')')
            columns = [row[1] for row in cursor.fetchall()]
            cursor.execute('SELECT COUNT(*) FROM ' + quote(table))
            item = {'table': table, 'count': cursor.fetchone()[0], 'watermarks': {}}
            for name in ('id', 'revision', 'generation', 'policy_version'):
                if name in columns:
                    cursor.execute('SELECT MAX(' + quote(name) + ') FROM ' + quote(table))
                    value = cursor.fetchone()[0]
                    item['watermarks'][name] = value if type(value) in {int, str, type(None)} else str(value)
            result.append(item)
    return result


def _read_descriptor(path):
    _trusted_path(path)
    metadata = _file(path)
    if not 1 <= metadata['size'] <= 32 * 1024 * 1024:
        raise BackupUnavailable('sealed_manifest_invalid')
    raw = path.read_bytes()
    data = json.loads(raw)
    if canonical(data) != raw or hashlib.sha256(raw).hexdigest() != metadata['sha256']:
        raise BackupUnavailable('sealed_manifest_invalid')
    return data, metadata


def verify_generation(backup_id, *, root=None, checkpoint=lambda: None):
    """Verify a sealed local generation without touching the live database."""
    root = root or _root()
    if str(uuid.UUID(backup_id)) != backup_id:
        raise BackupUnavailable('sealed_manifest_invalid')
    root = _trusted_path(root)
    generations = root / 'generations' if (root / 'generations').is_dir() else root
    descriptor, metadata = _read_descriptor(generations / backup_id / 'manifest.json')
    key_id, key = sealing_key()
    if (type(descriptor) is not dict or set(descriptor) != {'schema_version', 'backup_id',
            'source_id', 'parent_id', 'configuration_sha256', 'recovery_point_at', 'key_id',
            'private_manifest', 'materials'} or descriptor['schema_version'] != 'mcp-rag-sealed-backup/v1'
            or descriptor['backup_id'] != backup_id or descriptor['key_id'] != key_id
            or type(descriptor['materials']) is not list or not 1 <= len(descriptor['materials']) <= 200001):
        raise BackupUnavailable('sealed_manifest_invalid')
    for record in [descriptor['private_manifest'], *descriptor['materials']]:
        if (type(record) is not dict or set(record) not in ({'plain', 'cipher'}, {'label', 'plain', 'cipher'})
                or type(record['plain']) is not dict or set(record['plain']) != {'size', 'sha256'}
                or type(record['cipher']) is not dict or set(record['cipher']) != {'size', 'sha256'}):
            raise BackupUnavailable('sealed_manifest_invalid')
        for part in ('plain', 'cipher'):
            if (type(record[part]['size']) is not int or record[part]['size'] < 0
                    or type(record[part]['sha256']) is not str
                    or re.fullmatch('[0-9a-f]{64}', record[part]['sha256']) is None):
                raise BackupUnavailable('sealed_manifest_invalid')
        if record['cipher']['size'] != record['plain']['size'] + 33:
            raise BackupUnavailable('sealed_manifest_invalid')
    scratch = root / ('.verify-' + str(uuid.uuid4()))
    scratch.mkdir(mode=0o700)
    owned = scratch.stat()
    try:
        private_record = descriptor['private_manifest']
        _decrypt(root / 'blobs' / private_record['cipher']['sha256'], scratch / 'inventory.json',
                 private_record, key_id, key)
        private, _ = _read_descriptor(scratch / 'inventory.json')
        if (private.get('backup_id') != backup_id or private.get('materials') != descriptor['materials']
                or private.get('source_id') != descriptor['source_id']
                or any(private.get(name) != descriptor[name] for name in (
                    'parent_id', 'configuration_sha256', 'recovery_point_at', 'key_id'))):
            raise BackupUnavailable('sealed_manifest_invalid')
        expected_labels = ['database'] + ['object/' + item['version_id'] for item in private['capture']['objects']]
        expected_labels += ['asset/' + str(index) for index in range(len(private['runtime']['assets']))]
        if [item.get('label') for item in descriptor['materials']] != expected_labels:
            raise BackupUnavailable('sealed_manifest_invalid')
        for index, material in enumerate(descriptor['materials']):
            checkpoint()
            destination = scratch / str(index)
            _decrypt(root / 'blobs' / material['cipher']['sha256'], destination, material, key_id, key)
            if material['label'] == 'database':
                # Full CHECK/FK validation and original-reference enumeration
                # reuse the accepted Django-registered SQLite checker.
                if list(_objects(destination)) != private['capture']['objects']:
                    raise BackupUnavailable('sealed_database_invalid')
            destination.unlink()
        return descriptor, metadata, private
    finally:
        _trusted_path(scratch)
        current = scratch.stat()
        if (owned.st_dev, owned.st_ino) == (current.st_dev, current.st_ino):
            shutil.rmtree(scratch)


def seal_generation(*, backup_id, configuration_sha256, parent_id=None, checkpoint=lambda: None):
    if str(uuid.UUID(backup_id)) != backup_id:
        raise ValueError('Invalid backup ID')
    root = _root()
    generation = root / backup_id
    staging = root / ('.seal-' + backup_id)
    if not generation.exists() and (staging / 'manifest.json').is_file():
        _trusted_path(staging)
        staging.rename(generation)
        _sync_directory(root)
    if generation.exists():
        descriptor, metadata, _ = verify_generation(backup_id, root=root, checkpoint=checkpoint)
        if descriptor['configuration_sha256'] != configuration_sha256:
            raise BackupUnavailable('sealed_identity_conflict')
        return descriptor, metadata
    checkpoint()
    captured = capture_local_backup(backup_id=backup_id)
    if captured['status'] != 'captured_not_ready':
        raise BackupUnavailable('source_capture_unavailable')
    capture_root = _trusted_path(settings.MCP_RAG_BACKUP_ROOT) / backup_id
    capture, _ = _read_descriptor(capture_root / 'manifest.json')
    runtime, _ = runtime_manifest()
    key_id, key = sealing_key()
    previous = {}
    if parent_id:
        header, _ = _read_descriptor(root / parent_id / 'manifest.json')
        if header.get('key_id') == key_id:
            parent, _, _ = verify_generation(parent_id, root=root, checkpoint=checkpoint)
            previous = {(item['plain']['sha256'], item['plain']['size']): item['cipher']
                        for item in parent['materials']}
    inputs = [('database', capture_root / 'database.sqlite3', capture['database'])]
    inputs += [('object/' + item['version_id'], capture_root / item['path'], item)
               for item in capture['objects']]
    inputs += [('asset/' + str(index), Path(asset['path']), asset)
               for index, asset in enumerate(runtime['assets'])]
    materials = []
    for label, path, plain in inputs:
        checkpoint()
        plain = {'size': plain['size'], 'sha256': plain['sha256']}
        _file(path, size=plain['size'], sha256=plain['sha256'])
        reusable = previous.get((plain['sha256'], plain['size']))
        if reusable:
            _file(root / 'blobs' / reusable['sha256'], size=reusable['size'], sha256=reusable['sha256'])
        cipher = reusable or _encrypt(path, plain, key_id, key, root)
        materials.append({'label': label, 'plain': plain, 'cipher': cipher})
    # Each SQLite snapshot and its complete material list form an independent
    # baseline. Reusing existing immutable ciphertext saves transfer bytes; it
    # does not create an ever-growing chain of database delta dependencies.
    private = {'backup_id': backup_id, 'source_id': capture['source_id'], 'capture': capture,
        'parent_id': None, 'configuration_sha256': configuration_sha256,
        'recovery_point_at': capture['snapshot_started_at'], 'key_id': key_id,
        'runtime': runtime, 'database_catalog': _catalog(capture_root / 'database.sqlite3'),
        'materials': materials, 'restore_requirements': ['isolated_database',
            'business_entry_closed', 'old_workers_disabled', 'restriction_replay_before_release']}
    staging.mkdir(mode=0o700, exist_ok=True)
    _trusted_path(staging)
    private_path = staging / '.inventory.json'
    if private_path.exists():
        existing, _ = _read_descriptor(private_path)
        if existing != private:
            raise BackupUnavailable('sealed_identity_conflict')
    else:
        _write_json(private_path, private)
    plain = _file(private_path)
    try:
        private_cipher = _encrypt(private_path, plain, key_id, key, root)
    finally:
        private_path.unlink()
    descriptor = {'schema_version': 'mcp-rag-sealed-backup/v1', 'backup_id': backup_id,
        'source_id': capture['source_id'], 'parent_id': None,
        'configuration_sha256': configuration_sha256,
        'recovery_point_at': capture['snapshot_started_at'], 'key_id': key_id,
        'private_manifest': {'plain': plain, 'cipher': private_cipher}, 'materials': materials}
    manifest_path = staging / 'manifest.json'
    if manifest_path.exists():
        existing, _ = _read_descriptor(manifest_path)
        if existing != descriptor:
            raise BackupUnavailable('sealed_identity_conflict')
    else:
        _write_json(manifest_path, descriptor)
    _sync_directory(staging)
    staging.rename(generation)
    _sync_directory(generation)
    _sync_directory(root)
    verified, metadata, _ = verify_generation(backup_id, root=root, checkpoint=checkpoint)
    # The canonical, independently decrypted sealed material is retained. The
    # unencrypted intermediate is this attempt's own capture, never live data.
    _trusted_path(capture_root)
    capture_before = capture_root.stat()
    if capture_before == capture_root.lstat():
        shutil.rmtree(capture_root)
    return verified, metadata
