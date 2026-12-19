"""Deployment-only sealing for the three exact native-installation scopes.

There is no HTTP caller, key generation, recovery reset or arbitrary-scope
bootstrap. The application must not mount the private key or signer state.
The independent state directory needs deployment rollback protection; POSIX
permissions and these receipts are not a claim of WORM or site fencing.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta, timezone as datetime_timezone
import hashlib
import json
import os
from pathlib import Path
import stat
from time import monotonic
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PublicFormat, load_pem_private_key, load_pem_public_key,
)
from django.db import connection, connections, transaction
from django.utils import timezone

from knowledge_bases.audit_chain import CHAIN_VERSION, _payload, event_digest
from .authorization_anchor import (
    _MODELS, _inspect_chain_events, _read_envelope, _unique_pairs, _utc,
)


_SCOPES = ('organization', 'project', 'knowledge_base')
_CONFIG_FIELDS = {
    'format_version', 'deployment_id', 'dataset_id', 'chain_generation', 'key_id',
    'initialization_id', 'manifest_sha256', 'administrator_id',
    'organization_id', 'project_id', 'knowledge_base_id',
    'public_key_file', 'private_key_file', 'state_directory', 'publication_directory',
}
_CANDIDATE_FIELDS = {
    'format_version', 'configuration_sha256', 'initialization_id', 'manifest_sha256',
    'manifest', 'initial_events', 'payloads', 'source_database',
}
_FLOOR_FIELDS = {
    'format_version', 'configuration_sha256', 'reserved_sequence', 'trusted_sequence',
    'trusted_package_sha256', 'published_sequence', 'previous_floor_sha256',
}
_PACKAGE_FIELDS = {
    'format_version', 'configuration_sha256', 'sequence', 'previous_package_sha256', 'anchors', 'source_database',
}


class AnchorSealingError(ValueError):
    """A deployment input or incomplete trust transition was rejected."""


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _hex(value):
    return (isinstance(value, str) and len(value) == 64
            and all(character in '0123456789abcdef' for character in value))


def _positive(value):
    return type(value) is int and 1 <= value < 2**63


def _reject_constant(value):
    raise AnchorSealingError('anchor_sealing_json_invalid')


def _json(raw, fields, *, optional_fields=()):
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs,
                           parse_constant=_reject_constant)
        if (not isinstance(value, dict) or not fields <= set(value)
                or set(value) - fields - set(optional_fields)):
            raise ValueError
        return value
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise AnchorSealingError('anchor_sealing_json_invalid') from None


def _path(value, *, directory=False, private=False):
    try:
        path = Path(value)
        if (not isinstance(value, str) or not path.is_absolute()
                or path.resolve(strict=True) != path.absolute()):
            raise ValueError
        status = path.lstat()
        if (stat.S_ISDIR(status.st_mode) if directory else stat.S_ISREG(status.st_mode)) is not True:
            raise ValueError
        if os.name == 'posix' and status.st_mode & (0o077 if private else 0o022):
            raise ValueError
        return path
    except (OSError, TypeError, ValueError):
        raise AnchorSealingError('anchor_sealing_path_unavailable') from None


def _read(path, limit, *, private=False):
    path = _path(str(path), private=private)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(descriptor, 'rb') as source:
        opened, current = os.fstat(source.fileno()), path.lstat()
        if ((opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                or not stat.S_ISREG(opened.st_mode)):
            raise AnchorSealingError('anchor_sealing_path_changed')
        raw = source.read(limit + 1)
    if not raw or len(raw) > limit:
        raise AnchorSealingError('anchor_sealing_input_limit')
    return raw


def read_anchor_sealing_configuration(path):
    """Read an operator-owned pin, never infer expected identities from the DB."""
    config = _json(_read(path, 32768), _CONFIG_FIELDS, optional_fields=('sqlite_trial_database_file',))
    if type(config['format_version']) is not int or config['format_version'] != 1:
        raise AnchorSealingError('anchor_sealing_configuration_invalid')
    for name in ('deployment_id', 'dataset_id', 'chain_generation', 'key_id'):
        value = config[name]
        if (not isinstance(value, str) or not value.strip() or len(value) > 128
                or any(ord(character) < 32 or ord(character) == 127 for character in value)):
            raise AnchorSealingError('anchor_sealing_configuration_invalid')
    if (not _hex(config['manifest_sha256']) or any(not _positive(config[name]) for name in (
            'administrator_id', 'organization_id', 'project_id', 'knowledge_base_id'))):
        raise AnchorSealingError('anchor_sealing_configuration_invalid')
    try:
        if str(UUID(config['initialization_id'])) != config['initialization_id']:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise AnchorSealingError('anchor_sealing_configuration_invalid') from None
    for name in ('public_key_file', 'private_key_file', 'state_directory', 'publication_directory'):
        if not isinstance(config[name], str) or not Path(config[name]).is_absolute():
            raise AnchorSealingError('anchor_sealing_configuration_invalid')
    if 'sqlite_trial_database_file' in config and (
            not isinstance(config['sqlite_trial_database_file'], str)
            or not Path(config['sqlite_trial_database_file']).is_absolute()):
        raise AnchorSealingError('anchor_sealing_configuration_invalid')
    state, published = Path(config['state_directory']), Path(config['publication_directory'])
    if (state == published or state in published.parents or published in state.parents
            or published in Path(config['private_key_file']).parents
            or Path(config['private_key_file']) == Path(config['public_key_file'])):
        raise AnchorSealingError('anchor_sealing_private_material_overlap')
    return config


def _identity(config, scope):
    return {name: config[name] for name in ('deployment_id', 'dataset_id', 'chain_generation', 'key_id')} | {
        'scope': scope, 'scope_id': config[scope + '_id']}


def _manifest_matches(config, manifest):
    return (isinstance(manifest, dict) and _sha(_canonical(manifest)) == config['manifest_sha256']
            and manifest.get('scope_key') == 'native-workspace-v1'
            and manifest.get('initialization_id') == config['initialization_id']
            and manifest.get('administrator_id') == config['administrator_id']
            and manifest.get('database_alias') == 'default'
            and all(manifest.get(scope + '_id') == config[scope + '_id'] for scope in _SCOPES))


def _initial_event(config, manifest, scope, record):
    if (not isinstance(record, dict) or set(record) != {'event_id', 'event_digest', 'payload'}
            or not _positive(record['event_id']) or not _hex(record['event_digest'])):
        raise AnchorSealingError('anchor_sealing_initial_audit_invalid')
    payload = record['payload']
    if (not isinstance(payload, dict) or set(payload) != {
            'chain_version', 'scope', 'scope_id', 'actor_id', 'subject_id', 'policy_version',
            'action', 'details', 'previous_digest', 'created_at'}
            or any(not _positive(payload[field]) for field in (
                'scope_id', 'actor_id', 'subject_id', 'policy_version'))
            or payload != _payload(scope=scope, scope_id=config[scope + '_id'],
                actor_id=config['administrator_id'], subject_id=config['administrator_id'],
                policy_version=1, action='workspace_installation', previous_digest='',
                details={'scope_key': 'native-workspace-v1', 'manifest': manifest,
                         'manifest_sha256': config['manifest_sha256']},
                created_at=_utc(payload.get('created_at')))
            or record['event_digest'] != event_digest(**payload)):
        raise AnchorSealingError('anchor_sealing_initial_audit_invalid')
    return record


def _new_payload(config, scope, sequence, first, last, inspection, cutoff):
    count, tail, start_version, policy_version, sequence_digest = inspection
    return _identity(config, scope) | {
        'format_version': 1, 'chain_version': CHAIN_VERSION, 'seal_sequence': sequence,
        'first_event_id': first['event_id'], 'last_event_id': last.pk,
        'event_count': count, 'tail_digest': tail, 'sequence_digest': sequence_digest,
        'scope_policy_version': policy_version, 'first_policy_version': start_version,
        'last_policy_version': last.policy_version,
        'verified_through_at': cutoff.isoformat(), 'issued_at': cutoff.isoformat(),
    }


def _bounds(max_events, budget_seconds):
    if (type(max_events) is not int or not 1 <= max_events <= 10000
            or type(budget_seconds) is not int or not 1 <= budget_seconds <= 30):
        raise AnchorSealingError('anchor_sealing_bounds_invalid')


def _require_snapshot_source(config):
    if (connection.in_atomic_block or not connection.settings_dict.get('AUTOCOMMIT', True)
            or connection.connection is not None and not connection.get_autocommit()):
        raise AnchorSealingError('anchor_sealing_top_level_transaction_required')
    if 'sqlite_trial_database_file' not in config and connection.vendor != 'postgresql':
        raise AnchorSealingError('anchor_sealing_database_source_required')


def _sqlite_source_file(value):
    """The active DB is writable by its application, never made writable here."""
    try:
        path = Path(value)
        if (not path.is_absolute() or path.resolve(strict=True) != path.absolute()
                or not stat.S_ISREG(path.lstat().st_mode)):
            raise ValueError
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(descriptor, 'rb') as source:
            opened, current = os.fstat(source.fileno()), path.lstat()
            if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
                raise ValueError
            header = source.read(100)
        return path, (opened.st_dev, opened.st_ino), header
    except (OSError, ValueError, TypeError):
        raise AnchorSealingError('anchor_sealing_sqlite_source_unavailable') from None


def _sqlite_wal_files(path):
    files = {}
    for suffix in ('-wal', '-shm'):
        sidecar = Path(str(path) + suffix)
        _, identity, _ = _sqlite_source_file(str(sidecar))
        files[str(sidecar)] = identity
    return files


def _source_visibility(database, deadline, *, models):
    if monotonic() >= deadline:
        raise AnchorSealingError('anchor_sealing_snapshot_incomplete')
    if database.vendor == 'postgresql':
        from .recovery_index_inventory import _Incomplete, _inventory_visibility
        try:
            return _inventory_visibility(deadline, models=models)
        except _Incomplete:
            raise AnchorSealingError('anchor_sealing_visibility_unverified') from None
    names = [model._meta.db_table for model in models]
    placeholders = ','.join(['%s'] * len(names))
    with database.cursor() as cursor:
        cursor.execute('SELECT name, type, tbl_name, rootpage, sql FROM main.sqlite_master '
                       f'WHERE name IN ({placeholders}) ORDER BY name', names)
        rows = cursor.fetchall()
        cursor.execute(f'SELECT name FROM sqlite_temp_master WHERE lower(name) IN ({placeholders})',
                       [name.lower() for name in names])
        shadowed = cursor.fetchone() is not None
    if (len(rows) != len(names) or {row[0] for row in rows} != set(names) or shadowed
            or any(row[1] != 'table' or row[2] != row[0] or row[3] < 1
                or not isinstance(row[4], str) or not row[4].lstrip().upper().startswith('CREATE TABLE')
                for row in rows)):
        raise AnchorSealingError('anchor_sealing_visibility_unverified')
    if monotonic() >= deadline:
        raise AnchorSealingError('anchor_sealing_snapshot_incomplete')
    return rows


@contextmanager
def _sqlite_snapshot(config, deadline, budget_seconds):
    """A dedicated URI mode=ro wrapper; never substitute the default connection."""
    from django.db.backends.sqlite3.base import DatabaseWrapper

    path, identity, header = _sqlite_source_file(config['sqlite_trial_database_file'])
    if len(header) != 100 or header[:16] != b'SQLite format 3\x00':
        raise AnchorSealingError('anchor_sealing_sqlite_source_unavailable')
    wal_files = _sqlite_wal_files(path) if 2 in header[18:20] else {}
    alias = 'mra_anchor_read_' + uuid4().hex
    settings_dict = deepcopy(connection.settings_dict)
    settings_dict.update(ENGINE='django.db.backends.sqlite3', NAME=path.as_uri() + '?mode=ro&cache=private',
        OPTIONS={'uri': True, 'timeout': min(budget_seconds, 1)}, AUTOCOMMIT=True,
        ATOMIC_REQUESTS=False, CONN_MAX_AGE=0, CONN_HEALTH_CHECKS=False)
    database = DatabaseWrapper(settings_dict, alias=alias)
    connections[alias] = database
    raw = None
    try:
        database.ensure_connection()
        raw = database.connection
        raw.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
        with database.cursor() as cursor:
            cursor.execute('PRAGMA query_only=ON')
            cursor.execute('PRAGMA read_uncommitted=OFF')
        with transaction.atomic(using=alias):
            # BEGIN DEFERRED itself has no data snapshot. This real schema
            # read establishes it; the cutoff is deliberately captured first.
            cutoff = timezone.now()
            with database.cursor() as cursor:
                cursor.execute('SELECT name FROM main.sqlite_master ORDER BY name LIMIT 1')
                cursor.fetchone()
                cursor.execute('SELECT sqlite_version()')
                version = cursor.fetchone()[0]
                cursor.execute('PRAGMA journal_mode')
                journal = cursor.fetchone()[0]
                cursor.execute('PRAGMA query_only')
                query_only = cursor.fetchone()[0]
                cursor.execute('PRAGMA read_uncommitted')
                read_uncommitted = cursor.fetchone()[0]
            if (query_only != 1 or read_uncommitted != 0 or not raw.in_transaction
                    or journal not in {'delete', 'truncate', 'persist', 'wal'}):
                raise AnchorSealingError('anchor_sealing_sqlite_snapshot_unavailable')
            if journal == 'wal' and not wal_files:
                # A mode change between the header read and connect is not
                # repaired by creating sidecars or ignoring active WAL.
                raise AnchorSealingError('anchor_sealing_sqlite_wal_unavailable')
            source = {'engine': 'sqlite', 'isolated_trial': True, 'connection_mode': 'ro',
                'query_only': True, 'sqlite_version': version, 'journal_mode': journal}
            yield database, alias, cutoff, source
            if database.connection is not raw or connections[alias] is not database or not raw.in_transaction:
                raise AnchorSealingError('anchor_sealing_snapshot_changed')
            with database.cursor() as cursor:
                cursor.execute('PRAGMA query_only')
                if cursor.fetchone()[0] != 1:
                    raise AnchorSealingError('anchor_sealing_snapshot_changed')
                cursor.execute('PRAGMA read_uncommitted')
                if cursor.fetchone()[0] != 0:
                    raise AnchorSealingError('anchor_sealing_snapshot_changed')
                cursor.execute('PRAGMA journal_mode')
                if cursor.fetchone()[0] != journal:
                    raise AnchorSealingError('anchor_sealing_snapshot_changed')
                cursor.execute('PRAGMA database_list')
                attached = cursor.fetchall()
            main = [row for row in attached if row[1] == 'main']
            if (len(main) != 1 or Path(main[0][2]).resolve(strict=True) != path
                    or any(row[1] not in {'main', 'temp'} for row in attached)
                    or _sqlite_source_file(str(path))[1] != identity
                    or any(_sqlite_source_file(name)[1] != file_identity
                           for name, file_identity in wal_files.items())
                    or monotonic() >= deadline):
                raise AnchorSealingError('anchor_sealing_snapshot_changed')
    finally:
        if raw is not None:
            raw.set_progress_handler(None, 0)
        database.close()
        del connections[alias]


@contextmanager
def _signing_snapshot(config, deadline, budget_seconds):
    _require_snapshot_source(config)
    if 'sqlite_trial_database_file' in config:
        with _sqlite_snapshot(config, deadline, budget_seconds) as snapshot:
            yield snapshot
        return
    with transaction.atomic():
        # This precedes every data query. Its first SELECT establishes the
        # actual MVCC snapshot; statement time does not postdate that snapshot.
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute("""SELECT statement_timestamp(), pg_current_snapshot()::text,
                current_setting('transaction_isolation'), current_setting('transaction_read_only'),
                set_config('statement_timeout', %s, true)""", [str(budget_seconds * 1000)])
            captured_at, snapshot_id, isolation, read_only, _ = cursor.fetchone()
        if (isolation != 'repeatable read' or read_only != 'on'
                or not isinstance(snapshot_id, str) or not snapshot_id):
            raise AnchorSealingError('anchor_sealing_snapshot_unavailable')
        yield connection, 'default', captured_at.astimezone(datetime_timezone.utc), {
            'engine': 'postgresql', 'isolation': 'repeatable read', 'read_only': True}
        with connection.cursor() as cursor:
            cursor.execute("""SELECT pg_current_snapshot()::text,
                current_setting('transaction_isolation'), current_setting('transaction_read_only')""")
            if cursor.fetchone() != (snapshot_id, 'repeatable read', 'on') or monotonic() >= deadline:
                raise AnchorSealingError('anchor_sealing_snapshot_changed')


def _source_administrator(actor, using):
    from django.contrib.auth import get_user_model
    from identity.mfa import guard_managed_identity
    # Reuse the ordinary managed-lifecycle/break-glass predicates, compiled as
    # subqueries on this explicit source connection rather than default.
    subjects = get_user_model().objects.using(using).filter(pk=actor.pk, is_active=True,
        administrator_binding__pk=1, identitystate__revision__gte=1)
    return guard_managed_identity(subjects, actor).exists()


def _validate_source_database(config, source):
    if 'sqlite_trial_database_file' not in config:
        expected = {'engine': 'postgresql', 'isolation': 'repeatable read', 'read_only': True}
        valid = (isinstance(source, dict) and source == expected
                 and type(source.get('read_only')) is bool)
    else:
        valid = (isinstance(source, dict) and set(source) == {
            'engine', 'isolated_trial', 'connection_mode', 'query_only', 'sqlite_version', 'journal_mode'}
            and source['engine'] == 'sqlite' and source['isolated_trial'] is True
            and source['connection_mode'] == 'ro' and source['query_only'] is True
            and isinstance(source['sqlite_version'], str)
            and 1 <= len(source['sqlite_version']) <= 64
            and all(part.isascii() and part.isdecimal() for part in source['sqlite_version'].split('.'))
            and isinstance(source['journal_mode'], str)
            and source['journal_mode'] in {'delete', 'truncate', 'persist', 'wal'})
    if not valid:
        raise AnchorSealingError('anchor_sealing_database_source_invalid')
    return source


def _snapshot(config, previous, sequence, *, max_events, budget_seconds):
    """Inspect all three scopes through one explicit, read-only source snapshot."""
    from django.contrib.auth import get_user_model
    from identity.models import (AdministratorBinding, BreakGlassAccount, BreakGlassEvent,
                                 IdentityState, ManagedLocalIdentity, UserDeletion)
    from knowledge_bases.models import (AccessGrant, ActionGrant, InstallationWorkspace, KnowledgeBase,
                                        Organization, OrganizationMembership, Project, ProjectActionGrant,
                                        ProjectMembership, ScopeProvisionCandidate)
    from .models import QuotaBucket

    _bounds(max_events, budget_seconds)
    _require_snapshot_source(config)
    deadline = monotonic() + budget_seconds
    models = (InstallationWorkspace, Organization, Project, KnowledgeBase, *_MODELS.values(),
              get_user_model(), AdministratorBinding, IdentityState, ManagedLocalIdentity,
              BreakGlassAccount, BreakGlassEvent, UserDeletion, AccessGrant, ActionGrant,
              OrganizationMembership, ProjectMembership, ProjectActionGrant, ScopeProvisionCandidate, QuotaBucket)
    with _signing_snapshot(config, deadline, budget_seconds) as (database, using, cutoff, source):
        _validate_source_database(config, source)
        visibility = _source_visibility(database, deadline, models=models)
        receipt = InstallationWorkspace.objects.using(using).filter(pk=1).first()
        if (receipt is None or str(receipt.initialization_id) != config['initialization_id']
                or receipt.created_by_id != config['administrator_id']
                or receipt.manifest_sha256 != config['manifest_sha256']
                or not _manifest_matches(config, receipt.manifest)
                or any(getattr(receipt, scope + '_id') != config[scope + '_id'] for scope in _SCOPES)):
            raise AnchorSealingError('anchor_sealing_installation_mismatch')
        resources = {}
        for scope, model in zip(_SCOPES, (Organization, Project, KnowledgeBase)):
            resource = model.objects.using(using).filter(pk=config[scope + '_id']).first()
            if resource is None or resource.audit_start_version != 1:
                raise AnchorSealingError('anchor_sealing_scope_unavailable')
            resources[scope] = resource
        if (resources['project'].organization_id != resources['organization'].pk
                or resources['knowledge_base'].project_id != resources['project'].pk
                or resources['project'].default_intake_knowledge_base_id != resources['knowledge_base'].pk):
            raise AnchorSealingError('anchor_sealing_parent_mismatch')
        receipt_snapshot = (str(receipt.initialization_id), receipt.created_by_id,
            receipt.organization_id, receipt.project_id, receipt.knowledge_base_id, receipt.manifest_sha256)
        parents = (resources['project'].organization_id, resources['knowledge_base'].project_id,
                   resources['project'].default_intake_knowledge_base_id)
        if previous is None:
            actor = get_user_model().objects.using(using).filter(
                pk=config['administrator_id'], is_active=True).first()
            binding = AdministratorBinding.objects.using(using).filter(pk=1).first()
            identity = IdentityState.objects.using(using).filter(user=actor).first()
            managed = ManagedLocalIdentity.objects.using(using).filter(user=actor).first()
            if (actor is None or not _source_administrator(actor, using) or binding is None
                    or binding.user_id != actor.pk or identity is None or managed is None
                    or binding.revision != receipt.manifest.get('binding_revision')
                    or identity.revision != receipt.manifest.get('identity_revision')
                    or managed.revision != receipt.manifest.get('managed_revision')
                    or UserDeletion.objects.using(using).filter(user_id=actor.pk).exists()
                    or any(model.objects.using(using).count() != 1 for model in (
                        InstallationWorkspace, Organization, Project, KnowledgeBase,
                        AdministratorBinding, *_MODELS.values()))):
                raise AnchorSealingError('anchor_sealing_first_baseline_required')
            grants = list(AccessGrant.objects.using(using).order_by('pk').values(
                'user_id', 'knowledge_base_id', 'role', 'clearance', 'denied', 'scoped_actions', 'expires_at')[:2])
            actions = list(ActionGrant.objects.using(using).order_by('action').values(
                'user_id', 'knowledge_base_id', 'action', 'clearance', 'expires_at')[:6])
            if (grants != [{'user_id': actor.pk, 'knowledge_base_id': config['knowledge_base_id'],
                            'role': 'manager', 'clearance': 0, 'denied': False,
                            'scoped_actions': True, 'expires_at': None}]
                    or actions != [{'user_id': actor.pk, 'knowledge_base_id': config['knowledge_base_id'],
                        'action': action, 'clearance': 0, 'expires_at': None}
                        for action in sorted(('read', 'upload', 'review', 'manage', 'manage_acl'))]
                    or any(model.objects.using(using).exists() for model in (
                        OrganizationMembership, ProjectMembership, ProjectActionGrant, ScopeProvisionCandidate))
                    or resources['project'].security_level != 0
                    or resources['project'].allow_access_requests
                    or resources['knowledge_base'].security_level != 0
                    or resources['knowledge_base'].published is not True
                    or resources['knowledge_base'].access_scope != 'project'
                    or any(resources[scope].name != receipt.manifest.get(scope + '_name') for scope in _SCOPES)
                    or resources['knowledge_base'].recovery_authorization_pending
                    or resources['knowledge_base'].recovery_content_pending):
                raise AnchorSealingError('anchor_sealing_first_baseline_required')
            plan = receipt.manifest.get('resources')
            if (not isinstance(plan, list) or not 1 <= len(plan) <= 16
                    or QuotaBucket.objects.using(using).count() != len(plan)):
                raise AnchorSealingError('anchor_sealing_initial_resources_invalid')
            for row in plan:
                if (not isinstance(row, dict) or set(row) != {
                        'scope_kind', 'scope_key', 'metric', 'window_key', 'limit'}
                        or not _positive(row['limit'])
                        or not QuotaBucket.objects.using(using).filter(**row, enabled=True).exists()):
                    raise AnchorSealingError('anchor_sealing_initial_resources_invalid')
        initial, payloads, inspections = {}, {}, {}
        for scope in _SCOPES:
            model, resource = _MODELS[scope], resources[scope]
            rows = model.objects.using(using).filter(**{scope + '_id': resource.pk})
            first = rows.order_by('policy_version', 'pk').first()
            if first is None:
                raise AnchorSealingError('anchor_sealing_initial_audit_invalid')
            initial[scope] = _initial_event(config, receipt.manifest, scope, {
                'event_id': first.pk, 'event_digest': first.event_digest,
                'payload': _payload(scope=scope, scope_id=resource.pk, actor_id=first.actor_id,
                    subject_id=first.subject_id, policy_version=first.policy_version,
                    action=first.action, details=first.details, previous_digest=first.previous_digest,
                    created_at=first.created_at),
            })
            if previous is None:
                prefix = _identity(config, scope) | {
                    'scope_policy_version': 1, 'event_count': 1, 'first_event_id': first.pk,
                    'last_event_id': first.pk, 'first_policy_version': 1, 'last_policy_version': 1,
                    'tail_digest': first.event_digest,
                    'sequence_digest': _sha(f'{first.pk}:{first.event_digest};'.encode('ascii')),
                }
                prefix_cutoff = cutoff
            else:
                prefix = previous[scope]
                prefix_cutoff = _utc(prefix['verified_through_at'])
            inspections[scope] = _inspect_chain_events(
                rows.order_by('policy_version', 'pk').iterator(chunk_size=100), resource, prefix,
                max_events=max_events, deadline=deadline, cutoff=prefix_cutoff, verification_cutoff=cutoff)
            last = rows.order_by('-policy_version', '-pk').first()
            payloads[scope] = _new_payload(config, scope, sequence, initial[scope], last,
                                          inspections[scope], cutoff)
        # Every ORM read, including refreshes and lifecycle subqueries, uses
        # this source connection. No default-connection read is a substitute.
        receipt.refresh_from_db(using=using)
        if ((str(receipt.initialization_id), receipt.created_by_id, receipt.organization_id,
                receipt.project_id, receipt.knowledge_base_id, receipt.manifest_sha256) != receipt_snapshot
                or not _manifest_matches(config, receipt.manifest)):
            raise AnchorSealingError('anchor_sealing_snapshot_changed')
        for scope in _SCOPES:
            resources[scope].refresh_from_db(using=using)
            rows = _MODELS[scope].objects.using(using).filter(**{scope + '_id': resources[scope].pk})
            inspected = _inspect_chain_events(rows.order_by('policy_version', 'pk').iterator(chunk_size=100),
                resources[scope], payloads[scope], max_events=max_events, deadline=deadline, cutoff=cutoff,
                verification_cutoff=cutoff)
            if inspected != inspections[scope]:
                raise AnchorSealingError('anchor_sealing_snapshot_changed')
        if (resources['project'].organization_id, resources['knowledge_base'].project_id,
                resources['project'].default_intake_knowledge_base_id) != parents:
            raise AnchorSealingError('anchor_sealing_snapshot_changed')
        if _source_visibility(database, deadline, models=models) != visibility:
            raise AnchorSealingError('anchor_sealing_snapshot_changed')
        if monotonic() >= deadline:
            raise AnchorSealingError('anchor_sealing_snapshot_incomplete')
        return {
            'format_version': 1, 'configuration_sha256': _sha(_canonical(config)),
            'initialization_id': config['initialization_id'], 'manifest_sha256': config['manifest_sha256'],
            'manifest': receipt.manifest, 'initial_events': initial, 'payloads': payloads,
            'source_database': source,
        }


def export_installation_anchor_candidate(config, *, max_events=10000, budget_seconds=10):
    """A first-baseline proposal, without loading the signer key or creating trust."""
    candidate = _snapshot(config, None, 1, max_events=max_events, budget_seconds=budget_seconds)
    raw = _canonical(candidate)
    if len(raw) > 262144:
        raise AnchorSealingError('anchor_sealing_input_limit')
    return raw


def write_installation_anchor_candidate(path, raw):
    """Write an explicitly named private proposal without overwriting any file."""
    if os.name != 'posix':
        raise AnchorSealingError('anchor_sealing_posix_required')
    target = Path(path)
    if not target.is_absolute():
        raise AnchorSealingError('anchor_sealing_path_unavailable')
    _path(str(target.parent), directory=True, private=True)
    _write_once(target, raw, mode=0o600)


def _validate_first_candidate(config, raw, expected_sha256):
    if not _hex(expected_sha256) or _sha(raw) != expected_sha256 or len(raw) > 262144:
        raise AnchorSealingError('anchor_sealing_candidate_digest_mismatch')
    candidate = _json(raw, _CANDIDATE_FIELDS)
    _validate_source_database(config, candidate['source_database'])
    if (type(candidate['format_version']) is not int or candidate['format_version'] != 1
            or candidate['configuration_sha256'] != _sha(_canonical(config))
            or candidate['initialization_id'] != config['initialization_id']
            or candidate['manifest_sha256'] != config['manifest_sha256']
            or not _manifest_matches(config, candidate['manifest'])
            or not isinstance(candidate['initial_events'], dict)
            or not isinstance(candidate['payloads'], dict)
            or set(candidate['initial_events']) != set(_SCOPES)
            or set(candidate['payloads']) != set(_SCOPES)):
        raise AnchorSealingError('anchor_sealing_candidate_mismatch')
    for scope in _SCOPES:
        first = _initial_event(config, candidate['manifest'], scope, candidate['initial_events'][scope])
        payload = candidate['payloads'][scope]
        if not isinstance(payload, dict):
            raise AnchorSealingError('anchor_sealing_candidate_mismatch')
        cutoff, issued = _utc(payload.get('verified_through_at')), _utc(payload.get('issued_at'))
        age = (timezone.now() - cutoff).total_seconds()
        expected = _identity(config, scope) | {
            'format_version': 1, 'chain_version': CHAIN_VERSION, 'seal_sequence': 1,
            'first_event_id': first['event_id'], 'last_event_id': first['event_id'],
            'event_count': 1, 'tail_digest': first['event_digest'],
            'sequence_digest': _sha(f"{first['event_id']}:{first['event_digest']};".encode('ascii')),
            'scope_policy_version': 1, 'first_policy_version': 1, 'last_policy_version': 1,
            'verified_through_at': cutoff.isoformat(), 'issued_at': issued.isoformat(),
        }
        if (payload != expected or any(type(payload[field]) is not type(value) for field, value in expected.items())
                or cutoff > issued or not -5 <= age <= 300
                or issued > timezone.now() + timedelta(seconds=5)
                or _utc(first['payload']['created_at']) > cutoff + timedelta(seconds=5)):
            raise AnchorSealingError('anchor_sealing_candidate_not_fresh')
    return candidate


def _keys(config):
    public_raw = _read(config['public_key_file'], 8192)
    private_raw = _read(config['private_key_file'], 8192, private=True)
    try:
        public = load_pem_public_key(public_raw)
        private = load_pem_private_key(private_raw, password=None)
        if (not isinstance(public, Ed25519PublicKey) or not isinstance(private, Ed25519PrivateKey)
                or private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
                != public.public_bytes(Encoding.Raw, PublicFormat.Raw)):
            raise ValueError
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise AnchorSealingError('anchor_sealing_key_invalid') from None
    return public_raw, public, private


def _signed(payload, private):
    return _canonical({'payload': payload,
        'signature': base64.b64encode(private.sign(_canonical(payload))).decode('ascii')})


def _authenticated(raw, public, fields):
    envelope = _json(raw, {'payload', 'signature'})
    payload = envelope['payload']
    try:
        if not isinstance(payload, dict) or set(payload) != fields:
            raise ValueError
        public.verify(base64.b64decode(envelope['signature'], validate=True), _canonical(payload))
    except (ValueError, TypeError, InvalidSignature):
        raise AnchorSealingError('anchor_sealing_state_authentication_failed') from None
    return payload


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _store(path, raw, mode, *, replace):
    temporary = path.parent / ('.anchor-' + uuid4().hex)
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(raw)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            # link is an atomic no-overwrite publication of a complete file.
            os.link(temporary, path, follow_symlinks=False)
            temporary.unlink()
        _sync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_once(path, raw, *, mode=0o444):
    _store(path, raw, mode, replace=False)


@contextmanager
def _signer_lock(config):
    if os.name != 'posix':
        raise AnchorSealingError('anchor_sealing_posix_required')
    import fcntl
    root = _path(config['state_directory'], directory=True, private=True)
    _path(config['publication_directory'], directory=True)
    lock_path = root / 'signer.lock'
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        opened, current = os.fstat(descriptor), lock_path.lstat()
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
            raise AnchorSealingError('anchor_sealing_lock_changed')
        yield
        current = lock_path.lstat()
        if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            raise AnchorSealingError('anchor_sealing_lock_changed')
    finally:
        os.close(descriptor)


def _package_path(config, sequence):
    return Path(config['state_directory']) / f'seal-{sequence:020d}.json'


def _load_floor(config, public, *, first=False):
    path = Path(config['state_directory']) / 'floor.json'
    if not path.exists():
        if (not first or any(item.name != 'signer.lock' and not item.name.startswith('.anchor-')
                            for item in path.parent.iterdir())
                or any(Path(config['publication_directory']).iterdir())):
            raise AnchorSealingError('anchor_sealing_floor_unavailable')
        return {
            'format_version': 1, 'configuration_sha256': _sha(_canonical(config)),
            'reserved_sequence': 0, 'trusted_sequence': 0, 'trusted_package_sha256': '',
            'published_sequence': 0, 'previous_floor_sha256': '',
        }, ''
    raw = _read(path, 16384, private=True)
    floor = _authenticated(raw, public, _FLOOR_FIELDS)
    if (type(floor['format_version']) is not int or floor['format_version'] != 1
            or floor['configuration_sha256'] != _sha(_canonical(config))
            or any(type(floor[field]) is not int for field in (
                'reserved_sequence', 'trusted_sequence', 'published_sequence'))
            or not 0 <= floor['published_sequence'] <= floor['trusted_sequence'] <= floor['reserved_sequence'] < 2**63
            or (not _hex(floor['trusted_package_sha256']) if floor['trusted_sequence']
                else floor['trusted_package_sha256'] != '')
            or floor['previous_floor_sha256'] != '' and not _hex(floor['previous_floor_sha256'])):
        raise AnchorSealingError('anchor_sealing_floor_invalid')
    return floor, _sha(raw)


def _save_floor(config, floor, previous_sha256, private):
    floor = dict(floor, previous_floor_sha256=previous_sha256)
    raw = _signed(floor, private)
    _store(Path(config['state_directory']) / 'floor.json', raw, 0o600, replace=True)
    return floor, _sha(raw)


def _load_package(config, sequence, expected_sha256, public, public_raw):
    raw = _read(_package_path(config, sequence), 262144, private=True)
    if expected_sha256 is not None and _sha(raw) != expected_sha256:
        raise AnchorSealingError('anchor_sealing_package_mismatch')
    package = _authenticated(raw, public, _PACKAGE_FIELDS)
    _validate_source_database(config, package['source_database'])
    if (type(package['format_version']) is not int or package['format_version'] != 1
            or package['configuration_sha256'] != _sha(_canonical(config))
            or type(package['sequence']) is not int or package['sequence'] != sequence
            or package['previous_package_sha256'] != '' and not _hex(package['previous_package_sha256'])
            or not isinstance(package['anchors'], dict) or set(package['anchors']) != set(_SCOPES)):
        raise AnchorSealingError('anchor_sealing_package_mismatch')
    for scope in _SCOPES:
        payload, _ = _read_envelope(_canonical(package['anchors'][scope]), public_raw,
                                  _identity(config, scope), sequence)
        if (payload['seal_sequence'] != sequence or payload['event_count'] < 1
                or payload['first_policy_version'] != 1
                or _utc(payload['verified_through_at']) > _utc(payload['issued_at'])
                or _utc(payload['issued_at']) > timezone.now() + timedelta(seconds=5)):
            raise AnchorSealingError('anchor_sealing_package_mismatch')
    return package


def _publication(config, package, public_raw):
    root = Path(config['publication_directory'])
    generation = root / f"generation-{package['sequence']:020d}"
    files = {'public.pem': public_raw}
    entries = []
    for scope in _SCOPES:
        filename = scope + '.json'
        files[filename] = _canonical(package['anchors'][scope])
        entries.append({'expected': _identity(config, scope), 'minimum_sequence': package['sequence'],
            'anchor_file': str(generation / filename), 'public_key_file': str(generation / 'public.pem')})
    trust = _canonical({'format_version': 1, 'scopes': entries})
    files['trust.json'] = trust
    return generation, files, trust


def _check_publication(config, package, public_raw):
    generation, files, trust = _publication(config, package, public_raw)
    _path(str(generation), directory=True)
    if (_read(Path(config['publication_directory']) / 'trust.json', 65536) != trust
            or any(_read(generation / name, 65536) != raw for name, raw in files.items())):
        raise AnchorSealingError('anchor_sealing_publication_rollback_or_tamper')


def _finish_publication(config, floor, floor_sha256, public, public_raw, private):
    if not floor['trusted_sequence']:
        return floor, floor_sha256, None
    package = _load_package(config, floor['trusted_sequence'], floor['trusted_package_sha256'], public, public_raw)
    if floor['published_sequence'] == floor['trusted_sequence']:
        _check_publication(config, package, public_raw)
        return floor, floor_sha256, package
    generation, files, trust = _publication(config, package, public_raw)
    current_path = Path(config['publication_directory']) / 'trust.json'
    current = _read(current_path, 65536) if os.path.lexists(current_path) else None
    if current != trust:
        if floor['published_sequence']:
            previous = _load_package(config, floor['published_sequence'], None, public, public_raw)
            _check_publication(config, previous, public_raw)
        elif current is not None:
            raise AnchorSealingError('anchor_sealing_publication_rollback_or_tamper')
    try:
        generation.mkdir(mode=0o755)
        os.chmod(generation, 0o755)
        _sync_directory(generation.parent)
    except FileExistsError:
        _path(str(generation), directory=True)
    for name, raw in files.items():
        path = generation / name
        if os.path.lexists(path):
            if _read(path, 65536) != raw:
                raise AnchorSealingError('anchor_sealing_publication_rollback_or_tamper')
        else:
            _write_once(path, raw)
    _store(current_path, trust, 0o444, replace=True)
    _check_publication(config, package, public_raw)
    floor, floor_sha256 = _save_floor(config, dict(floor, published_sequence=floor['trusted_sequence']),
                                    floor_sha256, private)
    return floor, floor_sha256, package


def _seal(config, candidate, floor, floor_sha256, public, public_raw, private):
    sequence = floor['reserved_sequence'] + 1
    if sequence >= 2**63:
        raise AnchorSealingError('anchor_sealing_sequence_exhausted')
    if (os.path.lexists(_package_path(config, sequence))
            or os.path.lexists(Path(config['publication_directory']) / f'generation-{sequence:020d}')):
        raise AnchorSealingError('anchor_sealing_sequence_already_used')
    # This durable reservation precedes every anchor signature. A crash burns
    # the sequence even if no complete package is subsequently available.
    floor, floor_sha256 = _save_floor(config, dict(floor, reserved_sequence=sequence), floor_sha256, private)
    anchors = {}
    for scope in _SCOPES:
        payload = dict(candidate['payloads'][scope], seal_sequence=sequence, issued_at=timezone.now().isoformat())
        raw = _signed(payload, private)
        _read_envelope(raw, public_raw, _identity(config, scope), sequence)
        anchors[scope] = json.loads(raw)
    package = {'format_version': 1, 'configuration_sha256': _sha(_canonical(config)),
        'sequence': sequence, 'previous_package_sha256': floor['trusted_package_sha256'],
        'anchors': anchors, 'source_database': candidate['source_database']}
    raw = _signed(package, private)
    _write_once(_package_path(config, sequence), raw, mode=0o600)
    _load_package(config, sequence, _sha(raw), public, public_raw)
    floor, floor_sha256 = _save_floor(config, dict(floor, trusted_sequence=sequence,
        trusted_package_sha256=_sha(raw)), floor_sha256, private)
    floor, _, package = _finish_publication(config, floor, floor_sha256, public, public_raw, private)
    return {'status': 'published', 'seal_sequence': sequence,
        'configuration_sha256': _sha(_canonical(config)),
        'verified_through_at': {scope: package['anchors'][scope]['payload']['verified_through_at'] for scope in _SCOPES},
        'source_database': package['source_database'],
        'trust_file': str(Path(config['publication_directory']) / 'trust.json'),
        'traffic_permitted': False, 'deployment_isolation_verified': False}


def sign_installation_anchor_candidate(config, raw, *, expected_sha256):
    """Independently recheck and sign only the separately approved first baseline."""
    _require_snapshot_source(config)
    candidate = _validate_first_candidate(config, raw, expected_sha256)
    public_raw, public, private = _keys(config)
    with _signer_lock(config):
        floor, floor_sha256 = _load_floor(config, public, first=True)
        floor, floor_sha256, _ = _finish_publication(config, floor, floor_sha256, public, public_raw, private)
        if floor['trusted_sequence']:
            raise AnchorSealingError('anchor_sealing_already_initialized')
        current = _snapshot(config, None, 1, max_events=10000, budget_seconds=10)
        if (current['manifest'] != candidate['manifest'] or current['initial_events'] != candidate['initial_events']
                or current['source_database'] != candidate['source_database']
                or any({key: value for key, value in current['payloads'][scope].items()
                        if key not in {'verified_through_at', 'issued_at'}}
                       != {key: value for key, value in candidate['payloads'][scope].items()
                           if key not in {'verified_through_at', 'issued_at'}} for scope in _SCOPES)):
            raise AnchorSealingError('anchor_sealing_candidate_changed')
        return _seal(config, current, floor, floor_sha256, public, public_raw, private)


def refresh_installation_anchors(config, *, max_events=10000, budget_seconds=10):
    """One timer invocation: verify the last trusted prefix before extending it."""
    _bounds(max_events, budget_seconds)
    _require_snapshot_source(config)
    public_raw, public, private = _keys(config)
    with _signer_lock(config):
        floor, floor_sha256 = _load_floor(config, public)
        floor, floor_sha256, previous = _finish_publication(config, floor, floor_sha256, public, public_raw, private)
        if previous is None:
            raise AnchorSealingError('anchor_sealing_first_baseline_required')
        candidate = _snapshot(config, {scope: previous['anchors'][scope]['payload'] for scope in _SCOPES},
            floor['reserved_sequence'] + 1, max_events=max_events, budget_seconds=budget_seconds)
        return _seal(config, candidate, floor, floor_sha256, public, public_raw, private)
