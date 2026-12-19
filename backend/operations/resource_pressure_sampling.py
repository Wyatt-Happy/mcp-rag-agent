"""Local Linux telemetry; deployment configuration supplies identity, never values.

The collector runs in the existing worker or as a controlled one-shot command.
CPU is diagnostic. Only the original disk/memory waterlines affect admission.
"""
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import time
import uuid

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from identity.models import ServiceAccount
from identity.services import authorize_service_account, verify_service_account_audit_chain
from .models import ResourcePressure, ResourcePressureEvent
from .resource_pressure import (
    ResourcePressureError, _configuration, _label, _record_resource_pressure,
)


MEMORY_BASIS = 'linux-effective-available-v1'
QUEUE_SOURCE = 'database-ingestion-work-v1'
COLLECTION_SECONDS = 3


def collector_configuration():
    """Validate/copy the trusted deployment binding without touching sensors."""
    config, fingerprint = _configuration()
    definition = getattr(settings, 'MCP_RAG_RESOURCE_PRESSURE_COLLECTOR', {})
    try:
        if (not isinstance(definition, dict) or set(definition) != {
                'host_id', 'generation', 'machine_id', 'boot_id', 'disks',
                'service_account_id', 'credential_revision', 'state_root'}
                or not _label(definition['host_id'])
                or definition['host_id'] not in config['hosts']
                or not _label(definition['generation'])
                or not isinstance(definition['machine_id'], str)
                or re.fullmatch(r'[0-9a-f]{32}', definition['machine_id']) is None
                or not isinstance(definition['boot_id'], str)
                or re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', definition['boot_id']) is None
                or any(type(definition[key]) is not int or definition[key] < 1
                       for key in ('service_account_id', 'credential_revision'))
                or not isinstance(definition['disks'], dict)
                or not isinstance(definition['state_root'], str)
                or not 1 <= len(definition['state_root']) <= 1024
                or '\x00' in definition['state_root']
                or not PurePosixPath(definition['state_root']).is_absolute()
                or '..' in PurePosixPath(definition['state_root']).parts):
            raise ValueError
        host = config['hosts'][definition['host_id']]
        if (host['generation'] != definition['generation'] or host['memory_basis'] != MEMORY_BASIS
                or set(definition['disks']) != set(host['disks'])
                or len('operations.resource_pressure:' + definition['host_id']) > 128):
            raise ValueError
        for disk in definition['disks'].values():
            if (not isinstance(disk, dict) or set(disk) != {'path', 'device'}
                    or not isinstance(disk['path'], str) or not 1 <= len(disk['path']) <= 1024
                    or '\x00' in disk['path'] or not PurePosixPath(disk['path']).is_absolute()
                    or '..' in PurePosixPath(disk['path']).parts
                    or type(disk['device']) is not int or not 0 <= disk['device'] <= 2**63 - 1):
                raise ValueError
        encoded = json.dumps(definition, sort_keys=True, separators=(',', ':'), allow_nan=False)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        if host.get('collector_sha256') != digest:
            raise ValueError
        return json.loads(encoded), digest, config, fingerprint
    except (ValueError, TypeError, RecursionError):
        raise ResourcePressureError('resource_collector_configuration_invalid') from None


def _machine(definition):
    # One configured account serializes scheduled and controlled CLI collection.
    # Rotation/disable shares this row lock; admission is repeated before commit.
    account = ServiceAccount.objects.select_for_update(nowait=True).filter(
        pk=definition['service_account_id']).first()
    if account is None:
        raise PermissionError('Resource collector identity unavailable')
    authorized = authorize_service_account(account.pk,
        credential_revision=definition['credential_revision'],
        scope='operations.resource_pressure:' + definition['host_id'])
    if not verify_service_account_audit_chain(account.pk):
        raise PermissionError('Resource collector identity unavailable')
    return authorized


def _check_deadline(deadline):
    if time.monotonic() > deadline:
        raise ResourcePressureError('resource_collection_timed_out')


def _read(path, deadline):
    _check_deadline(deadline)
    with Path(path).open('rb') as source:
        raw = source.read(131073)
    if len(raw) > 131072:
        raise ValueError('Resource source exceeded its bound')
    _check_deadline(deadline)
    return raw.decode('ascii').strip()


def _host_identity(definition, deadline):
    machine = _read('/etc/machine-id', deadline)
    boot = _read('/proc/sys/kernel/random/boot_id', deadline)
    if machine != definition['machine_id'] or boot != definition['boot_id']:
        raise ValueError('Resource collector host changed')
    return machine, boot


def _cpu_counters(deadline):
    lines = _read('/proc/stat', deadline).splitlines()
    line = lines[0].split() if lines else []
    # guest/guest_nice are already included in user/nice: use only the first 8.
    if len(line) < 9 or line[0] != 'cpu' or any(not value.isdecimal() for value in line[1:9]):
        raise ValueError('CPU counters unavailable')
    return [int(value) for value in line[1:9]]


def _memory(deadline):
    fields = {}
    for line in _read('/proc/meminfo', deadline).splitlines():
        key, _, raw = line.partition(':')
        if key in {'MemTotal', 'MemAvailable'}:
            value = raw.split()
            if key in fields or len(value) != 2 or value[1] != 'kB' or not value[0].isdecimal():
                raise ValueError('Memory source unavailable')
            fields[key] = int(value[0]) * 1024
    if (set(fields) != {'MemTotal', 'MemAvailable'}
            or not 0 <= fields['MemAvailable'] <= fields['MemTotal'] <= 2**63 - 1
            or fields['MemTotal'] == 0):
        raise ValueError('Memory source unavailable')
    total, available = fields['MemTotal'], fields['MemAvailable']
    entries = [line for line in _read('/proc/self/cgroup', deadline).splitlines() if line.startswith('0::')]
    if len(entries) != 1:
        raise ValueError('Unified memory controller unavailable')
    relative = PurePosixPath(entries[0][3:])
    if not relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Unified memory controller unavailable')
    root = Path('/sys/fs/cgroup').resolve(strict=True)
    _read(root / 'cgroup.controllers', deadline)
    leaf = (root / str(relative).lstrip('/')).resolve(strict=True)
    if not leaf.is_relative_to(root):
        raise ValueError('Unified memory controller unavailable')
    identity = leaf.stat()
    current = leaf
    while True:
        try:
            maximum = _read(current / 'memory.max', deadline)
        except FileNotFoundError:
            # The real v2 root has no memory.max. Missing child sources fail.
            if current != root:
                raise
        else:
            used = _read(current / 'memory.current', deadline)
            if not used.isdecimal():
                raise ValueError('Unified memory usage unavailable')
            if maximum != 'max':
                if not maximum.isdecimal() or not 0 < int(maximum) <= 2**63 - 1:
                    raise ValueError('Unified memory limit unavailable')
                limit = int(maximum)
                total = min(total, limit)
                available = min(available, max(0, limit - int(used)))
        if current == root:
            break
        current = current.parent
    return ({'basis': MEMORY_BASIS, 'total_bytes': total,
             'available_bytes': min(total, available)}, f'{identity.st_dev}:{identity.st_ino}')


def _disk(definition, deadline):
    _check_deadline(deadline)
    descriptor = os.open(definition['path'], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(descriptor).st_dev != definition['device']:
            raise ValueError('Resource disk mount changed')
        volume = os.fstatvfs(descriptor)
    finally:
        os.close(descriptor)
    _check_deadline(deadline)
    if volume.f_frsize <= 0 or not 0 <= volume.f_bavail <= volume.f_blocks or volume.f_blocks == 0:
        raise ValueError('Resource disk source unavailable')
    total, available = volume.f_blocks * volume.f_frsize, volume.f_bavail * volume.f_frsize
    if total > 2**63 - 1:
        raise ValueError('Resource disk capacity unavailable')
    return {'total_bytes': total, 'free_bytes': available}


def _health(config, deadline):
    if not config['health_limits']:
        return {}
    if (set(config['health_limits']) != {'queued_tasks'}
            or config['health_limits']['queued_tasks']['source'] != QUEUE_SOURCE):
        # No standby observation is available here; unknown is never lag=0.
        raise ValueError('Configured health source unavailable')
    from documents.models import DocumentEvent, UploadSession
    from ingestion.models import ParseTask
    # A received event and its routed parse task refer to one version of work.
    # Count that version once, and private unassigned receipts by their own PK.
    versions = DocumentEvent.objects.filter(event_type='document.version.received',
        status__in=['pending', 'processing', 'failed']).values_list('version_id', flat=True).union(
            ParseTask.objects.filter(status__in=['queued', 'processing']).values_list('version_id', flat=True))
    sources = [
        UploadSession.objects.filter(intake_mode='automatic', status='received',
                                     routing_status__in=['pending', 'classifying']),
        versions,
    ]
    previous_timeout = None
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('statement_timeout')")
            previous_timeout = cursor.fetchone()[0]
    queued = 0
    for source in sources:
        _check_deadline(deadline)
        if previous_timeout is not None:
            milliseconds = max(1, min(1000, int((deadline - time.monotonic()) * 1000)))
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('statement_timeout', %s, true)", [f'{milliseconds}ms'])
        queued += source.count()
        _check_deadline(deadline)
    if previous_timeout is not None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous_timeout])
    return {'queued_tasks': {'source': QUEUE_SOURCE, 'observed_at': timezone.now().isoformat(), 'value': queued}}


def _measure(definition, digest, config, deadline):
    if sys.platform != 'linux':
        raise ValueError('Linux resource collector required')
    machine, boot = _host_identity(definition, deadline)
    started = time.monotonic()
    before = _cpu_counters(deadline)
    memory, cgroup_id = _memory(deadline)
    disks = {name: _disk(disk, deadline) for name, disk in definition['disks'].items()}
    time.sleep(max(0, 0.25 - (time.monotonic() - started)))
    after = _cpu_counters(deadline)
    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    delta = [end - start for start, end in zip(before, after)]
    if any(value < 0 for value in delta) or not 0 < sum(delta) <= 2**63 - 1:
        raise ValueError('CPU counters changed')
    health = _health(config, deadline)
    _host_identity(definition, deadline)
    _check_deadline(deadline)
    return {'disks': disks, 'memory': memory, 'health': health,
            'cpu': {'basis': 'linux-proc-stat-delta-v1', 'used_ticks': sum(delta) - delta[3] - delta[4],
                    'total_ticks': sum(delta), 'window_milliseconds': elapsed_ms},
            'collector': {'configuration_sha256': digest, 'machine_id': machine,
                          'boot_id': boot, 'cgroup_id': cgroup_id}}


@contextmanager
def _state_lock(definition):
    if sys.platform != 'linux':
        raise ResourcePressureError('resource_collector_platform_unavailable')
    import fcntl
    root = os.open(definition['state_root'], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    lock = None
    try:
        identity = os.fstat(root)
        if identity.st_uid != os.geteuid() or stat.S_IMODE(identity.st_mode) & 0o077:
            raise PermissionError('Private resource collector directory required')
        lock = os.open('collector.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=root)
        metadata = os.fstat(lock)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                or stat.S_IMODE(metadata.st_mode) & 0o077):
            raise PermissionError('Private resource collector lock required')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root
    finally:
        if lock is not None:
            os.close(lock)
        os.close(root)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate collector state field')
        result[key] = value
    return result


def _load_state(root, definition, digest, pressure):
    try:
        descriptor = os.open('collector-state.json', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root)
    except FileNotFoundError:
        state = None
    else:
        with os.fdopen(descriptor, 'rb') as source:
            metadata = os.fstat(source.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                    or stat.S_IMODE(metadata.st_mode) & 0o077):
                raise PermissionError('Private resource collector state required')
            raw = source.read(131073)
        if len(raw) > 131072:
            raise ValueError('Collector state exceeded its bound')
        state = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)
        if (not isinstance(state, dict) or set(state) != {
                'version', 'host_id', 'generation', 'collector_sha256', 'last_sequence', 'pending'}
                or type(state['version']) is not int or state['version'] != 1
                or state['host_id'] != definition['host_id'] or not _label(state['generation'])
                or not isinstance(state['collector_sha256'], str)
                or re.fullmatch(r'[0-9a-f]{64}', state['collector_sha256']) is None
                or type(state['last_sequence']) is not int or not 0 <= state['last_sequence'] <= 2**63 - 1
                or state['pending'] is not None and (not isinstance(state['pending'], dict)
                    or state['pending'].get('host_id') != state['host_id']
                    or state['pending'].get('generation') != state['generation']
                    or type(state['pending'].get('sequence')) is not int
                    or state['pending'].get('sequence') != state['last_sequence'])):
            raise ValueError('Collector state invalid')
    if state is None or state['generation'] != definition['generation']:
        if pressure and pressure.generation == definition['generation']:
            # Losing this generation's local high-water mark is not a reset.
            raise ResourcePressureError('resource_collector_state_unconfirmed')
        return {'version': 1, 'host_id': definition['host_id'], 'generation': definition['generation'],
                'collector_sha256': digest, 'last_sequence': 0, 'pending': None}
    if state['collector_sha256'] != digest:
        raise ResourcePressureError('resource_collector_generation_change_required')
    return state


def _save_state(root, state):
    encoded = json.dumps(state, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    if len(encoded) > 131072:
        raise ValueError('Collector state exceeded its bound')
    temporary = f'.collector-{uuid.uuid4().hex}.tmp'
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root)
    try:
        with os.fdopen(descriptor, 'wb') as target:
            target.write(encoded)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, 'collector-state.json', src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
    finally:
        try:
            os.unlink(temporary, dir_fd=root)
        except FileNotFoundError:
            pass


def _pending_accepted(pressure, sample, account):
    if not pressure or pressure.generation != sample['generation'] or pressure.sequence < sample['sequence']:
        return False
    event = ResourcePressureEvent.objects.filter(pressure=pressure, action='sample',
        service_account=account, details__sample__generation=sample['generation'],
        details__sample__sequence=sample['sequence']).first()
    if event is None or event.details.get('sample') != sample:
        raise ResourcePressureError('resource_collector_receipt_conflict')
    return True


def collect_resource_pressure():
    """One sample with a durable pending receipt; never resume a hold."""
    if connection.in_atomic_block:
        raise RuntimeError('Resource collection requires its own commit boundary')
    definition, digest, config, fingerprint = collector_configuration()
    with _state_lock(definition) as root:
        # Clear pending only after this transaction commits. A lost DB reply
        # reuses the exact saved bytes and confirms the immutable event first.
        with transaction.atomic(durable=True):
            account = _machine(definition)
            pressure = ResourcePressure.objects.select_for_update(nowait=True).filter(
                host_id=definition['host_id']).first()
            state = _load_state(root, definition, digest, pressure)
            pending = state['pending']
            expired = False
            if pending is not None and not _pending_accepted(pressure, pending, account):
                from .resource_pressure import _moment
                age = (timezone.now() - _moment(pending.get('observed_at'))).total_seconds()
                if age < -5:
                    raise ResourcePressureError('resource_collector_clock_invalid')
                expired = age > config['freshness_seconds']
                if not expired:
                    _machine(definition)
                    current_definition, current_digest, _, current_fingerprint = collector_configuration()
                    if (current_definition != definition or current_digest != digest
                            or current_fingerprint != fingerprint):
                        raise ResourcePressureError('resource_collector_configuration_changed')
                    pressure = _record_resource_pressure(pending, config=config, fingerprint=fingerprint,
                                                         service_account=account)
            if pending is None or expired:
                confirmed = pressure.sequence if pressure and pressure.generation == definition['generation'] else 0
                sequence = max(state['last_sequence'], confirmed) + 1
                if sequence > 2**63 - 1:
                    raise ResourcePressureError('resource_collector_generation_change_required')
                sample = {'host_id': definition['host_id'], 'generation': definition['generation'],
                          'sequence': sequence, 'observed_at': timezone.now().isoformat(), 'error': ''}
                try:
                    if expired:
                        raise ResourcePressureError('resource_pending_sample_expired')
                    # Roll back failed health SQL before persisting its failure receipt.
                    with transaction.atomic():
                        measured = _measure(definition, digest, config, time.monotonic() + COLLECTION_SECONDS)
                except (OSError, ValueError, UnicodeError, DatabaseError, ResourcePressureError):
                    sample['error'] = 'collection_failed'
                    sample['collector'] = {'configuration_sha256': digest}
                    sample['observed_at'] = timezone.now().isoformat()
                else:
                    sample.update(measured)
                current_definition, current_digest, _, current_fingerprint = collector_configuration()
                if current_definition != definition or current_digest != digest or current_fingerprint != fingerprint:
                    raise ResourcePressureError('resource_collector_configuration_changed')
                current_account = _machine(definition)
                if current_account.revision != account.revision:
                    raise PermissionError('Resource collector identity changed')
                state['last_sequence'], state['pending'] = sequence, sample
                _save_state(root, state)
                pressure = _record_resource_pressure(sample, config=config, fingerprint=fingerprint,
                                                     service_account=current_account)
        state['pending'] = None
        _save_state(root, state)
        return pressure
