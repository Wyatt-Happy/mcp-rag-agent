"""Capture SQLite and retained originals locally; this is not a ready backup."""
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from django.conf import settings
from django.db import connection
from django.db.backends.sqlite3.base import DatabaseWrapper

from documents.models import DocumentVersion
from documents.verification import _file_identity, _open_private, _private_path
from operations.disk_space import VolumeWriteBudget, require_disk_space


def _trusted_path(value):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('backup_invalid_path')
    for member in (path, *path.parents):
        if member.is_symlink() or member.is_junction():
            raise ValueError('backup_links_forbidden')
    return path


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _file(path, *, size=None, sha256=None, source_key=None, writer=None, budget=None):
    """Read real bounded bytes, checking the opened file and its surviving name."""
    options = {'opener': lambda _path, _flags: _open_private(path, source_key)} if source_key else {}
    digest, observed = hashlib.sha256(), 0
    with open(path, 'rb', **options) as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError('backup_invalid_file')
        if size is not None and before.st_size != size:
            raise ValueError('backup_size_mismatch')
        for block in iter(lambda: source.read(65536), b''):
            observed += len(block)
            if observed > before.st_size:
                raise ValueError('backup_source_changed')
            digest.update(block)
            if writer is not None:
                budget.write(writer, block)
        after = os.fstat(source.fileno())
    current = path.lstat()
    if (_file_identity(before) != _file_identity(after)
            or _file_identity(after) != _file_identity(current) or observed != before.st_size):
        raise ValueError('backup_source_changed')
    actual = {'size': observed, 'sha256': digest.hexdigest()}
    if sha256 is not None and actual['sha256'] != sha256:
        raise ValueError('backup_hash_mismatch')
    return actual


@contextmanager
def _database(path, *, readonly):
    # A distinct Django wrapper registers the functions needed by real schema
    # CHECK constraints; plain sqlite3 integrity_check cannot substitute for it.
    values = dict(connection.settings_dict)
    values.update(NAME=path.as_uri() + '?mode=ro' if readonly else str(path),
                  OPTIONS={'uri': True} if readonly else {})
    database = DatabaseWrapper(values, alias='local-backup-snapshot')
    try:
        database.ensure_connection()
        if readonly:
            with database.cursor() as cursor:
                cursor.execute('PRAGMA query_only=ON')
        yield database
    finally:
        database.close()


def _snapshot(path):
    with connection.cursor() as cursor:
        cursor.execute('PRAGMA page_count')
        pages = cursor.fetchone()[0]
        cursor.execute('PRAGMA page_size')
        page_size = cursor.fetchone()[0]
    deadline = monotonic() + 60
    with VolumeWriteBudget(path.parent, max(1, pages * page_size)) as budget:
        with _database(path, readonly=False) as target:
            def progress(_status, remaining, total):
                if monotonic() >= deadline:
                    raise RuntimeError('backup_snapshot_timeout')
                budget.check(observed=(total - remaining) * page_size)
            connection.connection.backup(target.connection, pages=128, progress=progress)
        budget.check(observed=path.stat().st_size)
    path.chmod(0o600)
    with path.open('r+b') as database_file:
        os.fsync(database_file.fileno())


def _objects(database_path):
    with _database(database_path, readonly=True) as snapshot, snapshot.cursor() as cursor:
        cursor.execute('PRAGMA integrity_check')
        if cursor.fetchall() != [('ok',)]:
            raise ValueError('backup_database_invalid')
        cursor.execute('PRAGMA foreign_key_check')
        if cursor.fetchone() is not None:
            raise ValueError('backup_database_invalid')
        quote = snapshot.ops.quote_name
        fields = [DocumentVersion._meta.get_field(name).column
                  for name in ('id', 'object_key', 'size', 'sha256')]
        cursor.execute('SELECT {} FROM {} ORDER BY {}'.format(
            ','.join(quote(field) for field in fields),
            quote(DocumentVersion._meta.db_table), quote(fields[0])))
        while rows := cursor.fetchmany(200):
            for version_id, key, size, sha256 in rows:
                if (type(version_id) is not int or version_id < 1 or not isinstance(key, str)
                        or type(size) is not int or size < 0 or not isinstance(sha256, str)
                        or re.fullmatch('[0-9a-f]{64}', sha256) is None):
                    raise ValueError('backup_version_invalid')
                yield {'key': key, 'version_id': str(version_id), 'path': f'objects/{version_id}',
                       'size': size, 'sha256': sha256}


def _projection(manifest, raw):
    return {name: manifest[name] for name in ('status', 'backup_id', 'source_id')} | {
        'manifest_sha256': hashlib.sha256(raw).hexdigest()}


def _existing(sealed, backup_id, source_id):
    _trusted_path(sealed)
    raw = (sealed / 'manifest.json').read_bytes()
    manifest = json.loads(raw)
    keys = {'schema_version', 'backup_id', 'source_id', 'status', 'snapshot_started_at',
            'snapshot_finished_at', 'database', 'objects', 'runtime', 'limitations'}
    if (not isinstance(manifest, dict) or set(manifest) != keys or _canonical(manifest) != raw
            or manifest['schema_version'] != 'mcp-rag-local-backup/v1'
            or manifest['backup_id'] != backup_id or manifest['source_id'] != source_id
            or manifest['status'] != 'captured_not_ready'
            or manifest['runtime'] != {'application_source_sha256': None,
                'configuration_revision': None, 'asset_manifest_refs': []}
            or manifest['limitations'] != ['unencrypted', 'assets_not_sealed', 'not_restored', 'not_transferred']):
        raise ValueError('backup_manifest_conflict')
    started, finished = [datetime.fromisoformat(manifest[key])
                         for key in ('snapshot_started_at', 'snapshot_finished_at')]
    if any(value.utcoffset() != timezone.utc.utcoffset(value) for value in (started, finished)) or started > finished:
        raise ValueError('backup_manifest_time_invalid')
    expected = {'manifest.json', 'database.sqlite3'}
    for item in sealed.rglob('*'):
        _trusted_path(item)
        if item.is_dir() and item.relative_to(sealed).as_posix() != 'objects':
            raise ValueError('backup_unexpected_material')
    database = _file(sealed / 'database.sqlite3')
    if (not isinstance(manifest['database'], dict)
            or type(manifest['database'].get('size')) is not int
            or manifest['database'] != {'engine': 'sqlite', 'path': 'database.sqlite3', **database}):
        raise ValueError('backup_database_conflict')
    objects = list(_objects(sealed / 'database.sqlite3'))
    if manifest['objects'] != objects or any(type(item.get('size')) is not int for item in manifest['objects']):
        raise ValueError('backup_objects_conflict')
    for item in objects:
        _file(sealed / item['path'], size=item['size'], sha256=item['sha256'])
        expected.add(item['path'])
    if {item.relative_to(sealed).as_posix() for item in sealed.rglob('*') if item.is_file()} != expected:
        raise ValueError('backup_unexpected_material')
    return _projection(manifest, raw)


def capture_local_backup(*, backup_id):
    """Seal one immutable local capture without scheduling or opening recovery."""
    root_value = getattr(settings, 'MCP_RAG_BACKUP_ROOT', '')
    source_id = getattr(settings, 'MCP_RAG_BACKUP_SOURCE_ID', '')
    if not root_value and not source_id:
        return {'status': 'disabled'}
    if (not isinstance(source_id, str) or re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', source_id) is None
            or not isinstance(backup_id, str) or str(uuid.UUID(backup_id)) != backup_id):
        raise ValueError('backup_invalid_identity')
    if connection.vendor != 'sqlite' or connection.in_atomic_block or not connection.get_autocommit():
        raise RuntimeError('backup_database_unavailable')
    connection.ensure_connection()
    if connection.connection.in_transaction:
        raise RuntimeError('backup_database_transaction_active')
    root = _trusted_path(root_value)
    database = _trusted_path(connection.settings_dict['NAME'])
    originals = _trusted_path(settings.MCP_RAG_OBJECT_ROOT)
    if (not database.is_file() or not originals.is_dir()
            or root.is_relative_to(database.parent) or database.is_relative_to(root)
            or root.is_relative_to(originals) or originals.is_relative_to(root)):
        raise ValueError('backup_invalid_root')
    root.mkdir(mode=0o700, exist_ok=True)
    if not root.is_dir() or os.name != 'nt' and root.stat().st_mode & 0o077:
        raise ValueError('backup_root_not_private')
    sealed, staging = root / backup_id, root / f'.{backup_id}.staging'
    if staging.exists() or staging.is_symlink() or staging.is_junction():
        raise ValueError('backup_staging_conflict')
    if sealed.exists() or sealed.is_symlink() or sealed.is_junction():
        return _existing(sealed, backup_id, source_id)
    require_disk_space(root)
    staging.mkdir(mode=0o700)
    owned = staging.stat()
    try:
        started = datetime.now(timezone.utc).isoformat()
        snapshot = staging / 'database.sqlite3'
        _snapshot(snapshot)
        objects = []
        (staging / 'objects').mkdir(mode=0o700)
        for item in _objects(snapshot):
            source = _private_path(item['key'])
            with VolumeWriteBudget(staging, max(1, item['size'])) as budget:
                with (staging / item['path']).open('xb') as writer:
                    _file(source, size=item['size'], sha256=item['sha256'], source_key=item['key'],
                          writer=writer, budget=budget)
                    os.fsync(writer.fileno())
            (staging / item['path']).chmod(0o600)
            objects.append(item)
        # This is a point-in-time check, not a GC retention lock. Deployment
        # must still confirm the documented absence of an original-file GC.
        for item in objects:
            _file(_private_path(item['key']), size=item['size'], sha256=item['sha256'], source_key=item['key'])
            _file(staging / item['path'], size=item['size'], sha256=item['sha256'])
        manifest = {'schema_version': 'mcp-rag-local-backup/v1', 'backup_id': backup_id,
            'source_id': source_id, 'status': 'captured_not_ready', 'snapshot_started_at': started,
            'snapshot_finished_at': datetime.now(timezone.utc).isoformat(),
            'database': {'engine': 'sqlite', 'path': 'database.sqlite3', **_file(snapshot)},
            'objects': objects, 'runtime': {'application_source_sha256': None,
                'configuration_revision': None, 'asset_manifest_refs': []},
            'limitations': ['unencrypted', 'assets_not_sealed', 'not_restored', 'not_transferred']}
        raw = _canonical(manifest)
        with VolumeWriteBudget(staging, max(1, len(raw))) as budget:
            with (staging / 'manifest.json').open('xb') as writer:
                budget.write(writer, raw)
                os.fsync(writer.fileno())
        (staging / 'manifest.json').chmod(0o600)
        require_disk_space(root)
        if sealed.exists() or sealed.is_symlink() or sealed.is_junction():
            raise ValueError('backup_id_conflict')
        staging.rename(sealed)
        return _projection(manifest, raw)
    except BaseException:
        try:
            _trusted_path(staging)
            current = staging.lstat()
            if (current.st_dev, current.st_ino) == (owned.st_dev, owned.st_ino):
                shutil.rmtree(staging)
        except OSError:
            logging.getLogger(__name__).error('backup_staging_cleanup_failed')
        raise
